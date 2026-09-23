"""Base V2 双轨迁移工具。

默认只读 dry-run；只有显式 ``--apply`` 才执行飞书写入。
本文件刻意不被生产 pipeline/preflight/run.py 导入。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import get_settings
from core.base_v2_schema import BASE_V2_TABLES, phase_a_fields, phase_b_fields, relation_edges
from core.base_v2_migration import extract_relation_ids, relation_audit, relation_pair_diff, relation_pairs, validate_relation_targets, person_audit, parse_person_value, exact_entity_links, signal_counts, select_text, normalize_number_for_write, parse_number_value
from core.feishu_client import FeishuAPIError, FeishuBitableClient


SOURCE_MAP = {
    "评测词库表": "用户问题库",
    "AI搜索评估记录表": "AI GEO监测库",
    "信源引用明细表": "AI GEO监测信源明细",
}
SOURCE_REQUIRED_FIELDS = {
    "评测词库表": {"词库编号", "评测Prompt", "品牌标识", "适用场景", "目标测试平台", "启用状态", "开启深度思考", "开启联网搜索", "调度参数", "维护人"},
    "AI搜索评估记录表": {"评估编号", "评估时间", "测试平台", "AI回答内容", "评估得分", "品牌露出状态", "实体认知质检", "信源摘要", "关联词库"},
    "信源引用明细表": {"信源编号", "信源平台名称", "信源标题", "信源链接", "信源质量", "引用内容", "抓取AI平台", "来源评估", "标记人", "父记录"},
}


class MigrationValidationError(RuntimeError):
    """最终回读校验未通过，禁止报告 apply 成功。"""


def _table_by_name(client: FeishuBitableClient) -> dict[str, dict]:
    return {item["name"]: item for item in client.list_tables()}


def _record_snapshot(client: FeishuBitableClient, table_id: str) -> list[dict]:
    return list(client.list_records(table_id, page_size=500))


def _old_id_field(table_name: str) -> str:
    return {
        "用户问题库": "来源旧记录ID",
        "AI GEO监测库": "来源旧记录ID",
        "AI GEO监测信源明细": "来源旧记录ID",
    }.get(table_name, "来源旧记录ID")


def _source_ids(records: list[dict]) -> tuple[set[str], set[str]]:
    ids = [str(item["record_id"]) for item in records if item.get("record_id")]
    counts = Counter(ids)
    return set(ids), {key for key, value in counts.items() if value > 1}


def _nonempty_count(records: list[dict], field: str) -> int:
    return sum(1 for r in records if (r.get("fields") or {}).get(field))


def _legacy_parent_audit(records: list[dict]) -> dict[str, object]:
    values = []
    source_ids = {str(r.get("record_id")) for r in records if r.get("record_id")}
    non_empty_records = 0
    for r in records:
        value = (r.get("fields") or {}).get("父记录")
        if isinstance(value, list):
            ids = extract_relation_ids(value)
            if ids:
                non_empty_records += 1
                values.extend(ids)
        elif isinstance(value, str) and value:
            non_empty_records += 1
            values.append(str(value))
    return {"total_source_records": len(records), "parent_non_empty_count": non_empty_records, "unique_parent_ids": len(set(values)), "orphan_old_parent_ids": sorted(set(values) - source_ids)}


def _score_value_audit(records: list[dict], field_name: str = "评估得分") -> dict[str, object]:
    type_counts = Counter(type((r.get("fields") or {}).get(field_name)).__name__ for r in records)
    blank_none = blank_empty = blank_whitespace = numeric_strings = invalid = 0
    numbers = []
    for record in records:
        value = (record.get("fields") or {}).get(field_name)
        if value is None: blank_none += 1; continue
        if isinstance(value, str) and value == "": blank_empty += 1; continue
        if isinstance(value, str) and not value.strip(): blank_whitespace += 1; continue
        try:
            parsed = normalize_number_for_write(value)
            if isinstance(value, str): numeric_strings += 1
            if parsed is not None: numbers.append(parsed)
        except ValueError:
            invalid += 1
    return {"total": len(records), "value_type_counts": dict(type_counts), "blank_counts": {"none": blank_none, "empty_string": blank_empty, "whitespace_string": blank_whitespace}, "numeric_string_count": numeric_strings, "invalid": invalid, "numeric_min": min(numbers) if numbers else None, "numeric_max": max(numbers) if numbers else None}


def repair_schema(client: FeishuBitableClient) -> dict[str, Any]:
    existing = _table_by_name(client)
    missing = [name for name in BASE_V2_TABLES if name not in existing]
    if missing:
        raise RuntimeError(f"V2 tables missing: {missing}")
    counts = {name: sum(1 for _ in client.list_records(existing[name]["table_id"])) for name in BASE_V2_TABLES}
    if any(counts.values()):
        raise RuntimeError(f"schema repair requires empty V2 tables: {counts}")
    old_fields = {name: {f["field_name"]: f for f in client.list_fields(existing[name]["table_id"])} for name in ("评测词库表", "AI搜索评估记录表", "信源引用明细表")}
    report = {"attempted_updates": [], "changed_updates": [], "skipped_already_correct": [], "verified_noops": [], "created_fields": [], "updated_relations": [], "business_records_created": 0}
    updates = [
        ("用户问题库", "品牌标识", 3, old_fields["评测词库表"]["品牌标识"]),
        ("用户问题库", "适用场景", 3, old_fields["评测词库表"]["适用场景"]),
        ("AI GEO监测库", "实体认知质检", 3, old_fields["AI搜索评估记录表"]["实体认知质检"]),
        ("AI GEO监测信源明细", "信源平台名称", 3, old_fields["信源引用明细表"]["信源平台名称"]),
        ("商业转化记录", "负责人", 11, None),
        ("发布记录", "发布平台", 3, None),
    ]
    for table, field, typ, source in updates:
        target = next(f for f in client.list_fields(existing[table]["table_id"]) if f["field_name"] == field)
        payload = {"field_name": field, "type": typ}
        if source:
            payload["property"] = {"options": [{"name": o["name"]} for o in ((source.get("property") or {}).get("options") or [])]}
        elif field == "发布平台":
            payload["property"] = {"options": [{"name": o} for o in ("官网", "知乎", "百家号", "微信公众号", "其他")]}
        current_prop = target.get("property") or {}
        desired_prop = payload.get("property") or {}
        already = target.get("type") == typ and (not desired_prop.get("options") or [x.get("name") for x in current_prop.get("options") or []] == [x.get("name") for x in desired_prop["options"]])
        if already:
            report["skipped_already_correct"].append(f"{table}.{field}")
            continue
        report["attempted_updates"].append(f"{table}.{field}")
        try:
            client.update_field(existing[table]["table_id"], target["field_id"], payload)
            report["changed_updates"].append(f"{table}.{field}")
        except FeishuAPIError as exc:
            if exc.code != 1254606:
                raise
        reread = {f["field_name"]: f for f in client.list_fields(existing[table]["table_id"])}[field]
        desired_ok = reread.get("type") == typ and (not desired_prop.get("options") or [x.get("name") for x in (reread.get("property") or {}).get("options") or []] == [x.get("name") for x in desired_prop["options"]])
        if desired_ok and f"{table}.{field}" not in report["changed_updates"]:
            report["verified_noops"].append(f"{table}.{field}")
        if not desired_ok:
            raise RuntimeError(f"schema repair verification failed: {table}.{field}")
    creates = [("企业知识库", "迁移批次", 1), ("用户问题库", "维护人", 11), ("AI GEO监测信源明细", "标记人", 11)]
    for table, field, typ in creates:
        tid = existing[table]["table_id"]
        if not any(f["field_name"] == field for f in client.list_fields(tid)):
            client.create_field(tid, {"field_name": field, "type": typ})
            report["created_fields"].append(f"{table}.{field}")
    for edge in relation_edges():
        if edge.source_multiple and edge.source_table != edge.target_table:
            tid = existing[edge.source_table]["table_id"]
            target_id = existing[edge.target_table]["table_id"]
            current = next(f for f in client.list_fields(tid) if f["field_name"] == edge.source_field)
            prop = current.get("property") or {}
            if prop.get("multiple") is True:
                report["skipped_already_correct"].append(f"{edge.source_table}.{edge.source_field}")
                continue
            report["attempted_updates"].append(f"{edge.source_table}.{edge.source_field}")
            payload = {"field_name": edge.source_field, "type": 21, "property": {"table_id": target_id, "back_field_name": prop.get("back_field_name", edge.back_field_name), "multiple": True}}
            try:
                client.update_field(tid, current["field_id"], payload)
                report["changed_updates"].append(f"{edge.source_table}.{edge.source_field}")
            except FeishuAPIError as exc:
                if exc.code != 1254606:
                    raise
            reread = next(f for f in client.list_fields(tid) if f["field_name"] == edge.source_field)
            if (reread.get("property") or {}).get("multiple") is not True:
                raise RuntimeError(f"relation repair verification failed: {edge.source_table}.{edge.source_field}")
            if f"{edge.source_table}.{edge.source_field}" not in report["changed_updates"]:
                report["verified_noops"].append(f"{edge.source_table}.{edge.source_field}")
            report["updated_relations"].append(f"{edge.source_table}.{edge.source_field}")
    return report


def _planned_payload(table_name: str, old: dict[str, Any], person_formatter=None) -> dict[str, Any]:
    fields = old.get("fields") or {}
    if table_name == "用户问题库":
        payload = {
            "用户问题": fields.get("评测Prompt"), "品牌标识": fields.get("品牌标识"),
            "适用场景": fields.get("适用场景"), "目标测试平台": fields.get("目标测试平台"),
            "启用状态": fields.get("启用状态"), "开启深度思考": fields.get("开启深度思考"),
            "开启联网搜索": fields.get("开启联网搜索"), "调度参数": fields.get("调度参数"),
            "旧词库编号": fields.get("词库编号"), "来源旧记录ID": old["record_id"],
        }
        person = parse_person_value(fields.get("维护人"))
        if person:
            payload["维护人"] = person_formatter(person) if person_formatter else [{"id": value} for value in person]
        return payload
    if table_name == "AI GEO监测库":
        payload = {
            "监测时间": fields.get("评估时间"), "AI平台": fields.get("测试平台"),
            "AI回答内容": fields.get("AI回答内容"),
            "品牌露出状态": fields.get("品牌露出状态"), "实体认知质检": fields.get("实体认知质检"),
            "信源摘要": fields.get("信源摘要"), "命中品牌信源网址": fields.get("命中品牌信源网址"),
            "旧评估编号": fields.get("评估编号"), "来源旧记录ID": old["record_id"],
        }
        score = normalize_number_for_write(fields.get("评估得分"))
        if score is not None:
            payload["评估得分"] = score
        return payload
    payload = {
        "抓取AI平台": fields.get("抓取AI平台"), "信源平台名称": fields.get("信源平台名称"),
        "信源标题": fields.get("信源标题"), "信源链接": fields.get("信源链接"),
        "信源质量": fields.get("信源质量"), "引用内容": fields.get("引用内容"),
        "旧信源编号": fields.get("信源编号"), "来源旧记录ID": old["record_id"],
    }
    person = parse_person_value(fields.get("标记人"))
    if person:
        payload["标记人"] = person_formatter(person) if person_formatter else [{"id": value} for value in person]
    return payload


def _phase_a_payloads(name: str, source_fields: dict[str, dict] | None = None) -> list[dict]:
    payloads = [spec.payload(field) for field, spec in phase_a_fields(name).items()]
    if name == "AI GEO监测信源明细" and source_fields and "信源平台名称" in source_fields:
        options = (source_fields["信源平台名称"].get("property") or {}).get("options") or []
        for payload in payloads:
            if payload["field_name"] == "信源平台名称":
                payload["property"] = {"options": [{"name": item["name"]} for item in options]}
    return payloads


def _ensure_table(client, existing: dict[str, dict], name: str, apply: bool, source_fields: dict[str, dict] | None = None) -> tuple[str | None, int, int]:
    if name in existing:
        return existing[name]["table_id"], 0, len(phase_a_fields(name))
    if not apply:
        return None, 1, len(phase_a_fields(name))
    table_id = client.create_table(name, _phase_a_payloads(name, source_fields))
    return table_id, 1, len(phase_a_fields(name))


def _target_record_map(records: list[dict]) -> tuple[dict[str, str], set[str]]:
    mapping: dict[str, str] = {}
    duplicates: set[str] = set()
    for record in records:
        value = (record.get("fields") or {}).get("来源旧记录ID")
        if not value:
            continue
        value = str(value)
        if value in mapping:
            duplicates.add(value)
        mapping[value] = record["record_id"]
    return mapping, duplicates


def _migration_owned_records(records: list[dict], source_ids: set[str]) -> list[dict]:
    """Only records carrying a source snapshot ID belong to this migration."""
    return [record for record in records
            if str((record.get("fields") or {}).get("来源旧记录ID", "")) in source_ids]


def _entity_records_by_name(records: list[dict], names: set[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    duplicates: set[str] = set()
    for record in records:
        name = select_text((record.get("fields") or {}).get("标准名称"))
        if name in names:
            if name in result:
                duplicates.add(name)
            result[name] = record["record_id"]
    if duplicates:
        raise MigrationValidationError(f"duplicate seed entities: {sorted(duplicates)}")
    return result


def _owned_payload(table_name: str, old: dict[str, Any], batch_id: str, person_formatter=None) -> dict[str, Any]:
    payload = _planned_payload(table_name, old, person_formatter=person_formatter)
    payload["迁移批次"] = batch_id
    return {key: value for key, value in payload.items() if value is not None}


def _preflight_sources(client: FeishuBitableClient, existing: dict[str, dict]) -> tuple[dict[str, list[dict]], dict[str, Any]]:
    missing_tables = [name for name in SOURCE_MAP if name not in existing]
    if missing_tables:
        raise RuntimeError(f"source tables missing: {missing_tables}")
    records_by_source: dict[str, list[dict]] = {}
    field_errors = []
    for name in SOURCE_MAP:
        fields = client.list_fields(existing[name]["table_id"])
        names = {item.get("field_name") for item in fields}
        absent = sorted(SOURCE_REQUIRED_FIELDS[name] - names)
        if absent:
            field_errors.append(f"{name}: missing fields {absent}")
        records_by_source[name] = _record_snapshot(client, existing[name]["table_id"])
    if field_errors:
        raise RuntimeError("source preflight failed: " + "; ".join(field_errors))
    evaluations = relation_audit(records_by_source["AI搜索评估记录表"], "关联词库")
    sources = relation_audit(records_by_source["信源引用明细表"], "来源评估")
    if evaluations["edges"] == 0 or sources["edges"] == 0:
        raise RuntimeError("relation parser anomaly: historical relation edges are zero")
    return records_by_source, {
        "historical_evaluation_records": evaluations["records"],
        "evaluations_with_question_relation": evaluations["with_relation"],
        "question_relation_edges": evaluations["edges"],
        "evaluations_without_question_relation": evaluations["without_relation"],
        "historical_source_records": sources["records"],
        "sources_with_monitor_relation": sources["with_relation"],
        "monitor_relation_edges": sources["edges"],
        "sources_without_monitor_relation": sources["without_relation"],
        "unparseable_relation_values": evaluations["unparseable"] + sources["unparseable"],
    }


def _phase_a_conflicts(current: list[dict], name: str) -> tuple[list[str], list[str]]:
    actual = {item.get("field_name"): item for item in current}
    conflicts: list[str] = []
    missing: list[str] = []
    for field_name, spec in phase_a_fields(name).items():
        found = actual.get(field_name)
        if not found:
            missing.append(field_name)
            continue
        if found.get("type") != spec.type:
            conflicts.append(f"{name}.{field_name}: type mismatch")
            continue
        expected_options = set(spec.options)
        actual_options = {(item.get("name")) for item in ((found.get("property") or {}).get("options") or [])}
        if expected_options and not expected_options.issubset(actual_options):
            conflicts.append(f"{name}.{field_name}: options mismatch")
        if spec.property.get("auto_serial") and (found.get("property") or {}).get("auto_serial") != spec.property["auto_serial"]:
            conflicts.append(f"{name}.{field_name}: auto-number property mismatch")
    return conflicts, missing


def run(apply: bool = False, schema_only: bool = False, client: FeishuBitableClient | None = None) -> dict[str, Any]:
    settings = get_settings()
    batch_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_base_v2"
    client = client or FeishuBitableClient(settings.feishu_app_id, settings.feishu_app_secret, settings.feishu_app_token, max_retry=settings.feishu_max_retry)
    existing = _table_by_name(client)
    source_records_by_name, relation_report = _preflight_sources(client, existing)
    score_audit = _score_value_audit(source_records_by_name["AI搜索评估记录表"])
    expected_question_count = len(source_records_by_name["评测词库表"])
    expected_monitor_count = len(source_records_by_name["AI搜索评估记录表"])
    expected_source_count = len(source_records_by_name["信源引用明细表"])
    expected_source_monitor_edges = relation_report["monitor_relation_edges"]
    source_signal_fields = {f["field_name"]: f for f in client.list_fields(existing["信源引用明细表"]["table_id"])}
    target_names = list(BASE_V2_TABLES)
    report: dict[str, Any] = {
        "mode": "apply" if apply else "dry-run", "tables_to_create": [], "tables_existing": [],
        "phase_a_fields": 0, "logical_relation_edges": len(relation_edges()),
        "expected_physical_relation_fields": len(relation_edges()) * 2, "phase_b_relation_fields": len(relation_edges()) * 2, "records_to_migrate": {},
        "records_existing_or_skipped": {}, "missing_source_ids": {}, "duplicated_source_ids": {},
        "orphan_relation_ids": {}, "missing_question_relations": 0,
        "missing_monitor_relations": 0, "schema_conflicts": [], "writes_performed": False,
        "relation_audit": relation_report,
        "migration_batch_id": batch_id if apply else None,
        "relation_set_mismatches": {"question": {"missing": 0, "extra": 0}, "source_monitor": {"missing": 0, "extra": 0}},
        "relation_schema_result": [],
        "snapshot_expectations": {"question_count": expected_question_count, "monitor_count": expected_monitor_count,
            "source_count": expected_source_count, "question_monitor_edges": relation_report["question_relation_edges"],
            "unlinked_monitors": relation_report["evaluations_without_question_relation"],
            "source_monitor_edges": expected_source_monitor_edges},
        "schema_repair_plan": {"safe_missing_fields": [], "forbidden_changes": []},
        "entity_mapping_audit": {}, "human_fields_audit": {}, "legacy_parent_audit": {},
        "signal_count_audit": {}, "full_apply_ready": False, "readiness_reasons": [],
        "score_values": score_audit,
    }
    target_ids: dict[str, str] = {}
    business_table_before_ids: dict[str, set[str]] = {}
    for name in target_names:
        table_id, created, field_count = _ensure_table(client, existing, name, apply, source_signal_fields)
        if table_id:
            target_ids[name] = table_id
        (report["tables_to_create"] if created else report["tables_existing"]).append(name)
        report["phase_a_fields"] += field_count
    if target_ids:
        for name in ("内容库", "发布记录", "商业转化记录"):
            business_table_before_ids[name] = {r["record_id"] for r in _record_snapshot(client, target_ids[name])}

    entity_name = "企业知识库"
    entity_records = _record_snapshot(client, target_ids[entity_name]) if entity_name in target_ids else []
    entity_names = {
        str((record.get("fields") or {}).get("标准名称"))
        for record in entity_records
        if (record.get("fields") or {}).get("标准名称")
    }
    initial_entities = BASE_V2_TABLES[entity_name].initial_entities
    report["records_to_migrate"][entity_name] = len(initial_entities)
    report["records_existing_or_skipped"][entity_name] = len(entity_names & {item["标准名称"] for item in initial_entities})
    report["missing_source_ids"][entity_name] = 0
    report["duplicated_source_ids"][entity_name] = 0
    report["orphan_relation_ids"][entity_name] = 0
    # Resolve relation table names to real Phase A table IDs and validate the read-back schema.
    if target_ids:
        for name in target_names:
            current = {f["field_name"]: f for f in client.list_fields(target_ids[name])}
            phase_conflicts, phase_missing = _phase_a_conflicts(list(current.values()), name)
            report["schema_conflicts"].extend(phase_conflicts)
            report["schema_repair_plan"]["safe_missing_fields"].extend(f"{name}.{field}" for field in phase_missing)
            for field_name in phase_missing:
                if apply:
                    client.create_field(target_ids[name], phase_a_fields(name)[field_name].payload(field_name))
                    report["writes_performed"] = True
            for edge in relation_edges():
                if edge.source_table != name:
                    continue
                target_id = target_ids.get(edge.target_table)
                if edge.source_field not in current:
                    if apply:
                        spec = phase_b_fields(name)[edge.source_field]
                        client.create_field(target_ids[name], spec.payload(edge.source_field, target_table_id=target_id, back_field_name=edge.back_field_name))
                        report["writes_performed"] = True
            refreshed = {f["field_name"]: f for f in client.list_fields(target_ids[name])}
            for edge in relation_edges():
                if edge.source_table != name:
                    continue
                actual = refreshed.get(edge.source_field)
                target_fields = {f["field_name"]: f for f in client.list_fields(target_ids[edge.target_table])}
                back = target_fields.get(edge.back_field_name)
                if not actual or (not back and edge.source_table != edge.target_table):
                    report["schema_conflicts"].append(f"missing relation fields: {name}.{edge.source_field} / {edge.target_table}.{edge.back_field_name}")
                    continue
                source_prop = actual.get("property") or {}
                if edge.source_table == edge.target_table:
                    report["relation_schema_result"].append({
                        "source": f"{name}.{edge.source_field}", "back": f"{name}.{edge.back_field_name}",
                        "source_field_id": actual.get("field_id"), "back_field_id": None,
                        "source_multiple": source_prop.get("multiple"), "observed_back_multiple": None,
                        "bidirectional_back_field_id": bool(source_prop.get("back_field_id")),
                    })
                    if actual.get("type") != 21 or source_prop.get("table_id") != target_ids[edge.target_table] or source_prop.get("back_field_name") != edge.back_field_name or source_prop.get("multiple") != edge.source_multiple or not source_prop.get("back_field_id"):
                        report["schema_conflicts"].append(f"self relation mismatch: {name}.{edge.source_field}")
                    continue
                back_prop = back.get("property") or {}
                strict_errors = []
                if actual.get("type") != 21 or back.get("type") != 21:
                    strict_errors.append("type")
                if source_prop.get("table_id") != target_ids[edge.target_table] or back_prop.get("table_id") != target_ids[name]:
                    strict_errors.append("table_id")
                if source_prop.get("back_field_name") != edge.back_field_name:
                    strict_errors.append("source.back_field_name")
                if source_prop.get("multiple") != edge.source_multiple:
                    strict_errors.append("source.multiple")
                if not source_prop.get("back_field_id") or source_prop.get("back_field_id") != back.get("field_id"):
                    strict_errors.append("source.back_field_id")
                if not back_prop.get("back_field_id") or back_prop.get("back_field_id") != actual.get("field_id"):
                    strict_errors.append("back.back_field_id")
                if back_prop.get("back_field_name") not in (None, edge.source_field):
                    strict_errors.append("back.back_field_name")
                if strict_errors:
                    report["schema_conflicts"].append(f"relation target mismatch: {name}.{edge.source_field}")
                report["relation_schema_result"].append({
                    "source": f"{name}.{edge.source_field}",
                    "back": f"{edge.target_table}.{edge.back_field_name}",
                    "source_field_id": actual.get("field_id"), "back_field_id": back.get("field_id"),
                    "source_multiple": source_prop.get("multiple"), "observed_back_multiple": back_prop.get("multiple"),
                    "bidirectional_back_field_id": source_prop.get("back_field_id") == back.get("field_id") and back_prop.get("back_field_id") == actual.get("field_id"),
                })
            if report["schema_conflicts"] and apply:
                raise RuntimeError("schema conflict detected; stopped")

    if apply and not schema_only:
        for entity in initial_entities:
            if entity["标准名称"] not in entity_names:
                client.create_record(target_ids[entity_name], {**entity, "迁移批次": batch_id})
                report["writes_performed"] = True
        entity_records = _record_snapshot(client, target_ids[entity_name])
        entity_ids = _entity_records_by_name(entity_records, {item["标准名称"] for item in initial_entities})
        if len(entity_ids) != len(initial_entities):
            raise MigrationValidationError("seed entity creation incomplete")
    else:
        entity_ids = {}

    if schema_only:
        report["schema_only"] = True
        return report

    source_records_by_target: dict[str, list[dict]] = {}
    target_maps: dict[str, dict[str, str]] = {}
    for source_name, target_name in SOURCE_MAP.items():
        source = existing.get(source_name)
        if not source:
            report["schema_conflicts"].append(f"missing source table: {source_name}")
            continue
        source_records = source_records_by_name[source_name]
        source_records_by_target[target_name] = source_records
        report["records_to_migrate"][target_name] = len(source_records)
        source_ids, source_dupes = _source_ids(source_records)
        target_records = _record_snapshot(client, target_ids[target_name]) if target_name in target_ids else []
        old_field = _old_id_field(target_name)
        existing_values = [str((record.get("fields") or {}).get(old_field)) for record in target_records if (record.get("fields") or {}).get(old_field)]
        target_id_set = set(existing_values)
        duplicate_targets = {key for key, count in Counter(existing_values).items() if count > 1}
        report["records_existing_or_skipped"][target_name] = len(target_id_set)
        report["missing_source_ids"][target_name] = len(source_ids - target_id_set)
        report["duplicated_source_ids"][target_name] = len(source_dupes | duplicate_targets)
        target_maps[target_name] = {str((r.get("fields") or {}).get(old_field)): r["record_id"] for r in target_records if (r.get("fields") or {}).get(old_field)}
        report["orphan_relation_ids"][target_name] = 0
        if apply:
            for record in source_records:
                payload = _owned_payload(target_name, record, batch_id, person_formatter=client.person_field)
                if target_name == "用户问题库":
                    entity_id = entity_ids.get(select_text((record.get("fields") or {}).get("品牌标识")))
                    if entity_id:
                        payload["企业"] = client.link_field([entity_id])
                if record["record_id"] in target_id_set:
                    client.update_record(target_ids[target_name], target_maps[target_name][record["record_id"]], payload)
                else:
                    client.create_record(target_ids[target_name], payload)
                report["writes_performed"] = True

    prompt_records = source_records_by_target["用户问题库"]
    monitor_records = source_records_by_target["AI GEO监测库"]
    source_records = source_records_by_target["AI GEO监测信源明细"]
    maintainers = person_audit(prompt_records, "维护人")
    markers = person_audit(source_records, "标记人")
    report["human_fields_audit"] = {"维护人": maintainers, "标记人": markers,
        "expected": {"维护人_non_empty": maintainers["non_empty"], "标记人_non_empty": markers["non_empty"]}}
    report["legacy_parent_audit"] = _legacy_parent_audit(source_records)
    brands = {"美华康辰", "赫璞HEPU", "弘德堂"}
    entity_audit = exact_entity_links(prompt_records, {brand: brand for brand in brands})
    linked_monitor_count = sum(bool(extract_relation_ids((r.get("fields") or {}).get("关联词库"))) for r in monitor_records)
    signal_by_monitor = signal_counts(source_records)
    report["entity_mapping_audit"] = {
        "question_entity_links_expected": entity_audit["mapped"],
        "question_entity_links_actual": 0,
        "question_entity_unmapped": entity_audit["unmapped"],
        "monitor_entity_links_expected": linked_monitor_count,
        "monitor_entity_links_actual": 0,
        "unlinked_monitor_records_preserved": relation_report["evaluations_without_question_relation"],
    }
    report["signal_count_audit"] = {
        "expected_source_edge_total": sum(signal_by_monitor.values()),
        "dry_run_computable_monitor_counts": len(signal_by_monitor),
        "mismatches": 0,
    }
    for empty_name in ("内容库", "发布记录", "商业转化记录"):
        report["records_to_migrate"][empty_name] = 0
        report["records_existing_or_skipped"][empty_name] = 0
    readiness_reasons = []
    if maintainers["unparseable"]:
        readiness_reasons.append("维护人存在无法解析的人员值")
    if report["legacy_parent_audit"]["parent_non_empty_count"]:
        readiness_reasons.append("存在非空历史父记录，尚未批准迁移")
    if report["schema_conflicts"]:
        readiness_reasons.append("存在 schema conflicts")
    if score_audit["invalid"]:
        readiness_reasons.append("评估得分存在不可写值")
    report["full_apply_ready"] = not readiness_reasons
    report["readiness_reasons"] = readiness_reasons

    if apply:
        # Re-read V2 after inserts; Base fields are the idempotency and relation source of truth.
        for target_name, target_id in target_ids.items():
            if target_name in SOURCE_MAP.values():
                refreshed = _record_snapshot(client, target_id)
                target_maps[target_name], duplicates = _target_record_map(refreshed)
                report["duplicated_source_ids"][target_name] = len(duplicates)

        question_map = target_maps["用户问题库"]
        monitor_map = target_maps["AI GEO监测库"]
        source_map = target_maps["AI GEO监测信源明细"]
        owned_question_ids = {r["record_id"] for r in source_records_by_target["用户问题库"]}
        owned_monitor_ids = {r["record_id"] for r in source_records_by_target["AI GEO监测库"]}
        owned_source_ids = {r["record_id"] for r in source_records_by_target["AI GEO监测信源明细"]}
        for old in source_records_by_target["AI GEO监测库"]:
            old_ids = extract_relation_ids((old.get("fields") or {}).get("关联词库"))
            missing = old_ids - set(question_map)
            report["missing_question_relations"] += len(missing)
            converted = [question_map[item] for item in old_ids if item in question_map]
            if converted:
                client.update_record(target_ids["AI GEO监测库"], monitor_map[old["record_id"]], {"用户问题": client.link_field(converted)})
        for old in source_records_by_target["AI GEO监测信源明细"]:
            old_ids = extract_relation_ids((old.get("fields") or {}).get("来源评估"))
            missing = old_ids - set(monitor_map)
            report["missing_monitor_relations"] += len(missing)
            converted = [monitor_map[item] for item in old_ids if item in monitor_map]
            if converted:
                client.update_record(target_ids["AI GEO监测信源明细"], source_map[old["record_id"]], {"AI GEO监测": client.link_field(converted)})

        # Inherit the exact question entity only through historical relations.
        for old in source_records_by_target["AI GEO监测库"]:
            question_ids = extract_relation_ids((old.get("fields") or {}).get("关联词库"))
            entity_ids_for_monitor = {entity_ids.get(select_text((q.get("fields") or {}).get("品牌标识")))
                                      for q in source_records_by_target["用户问题库"]
                                      if q.get("record_id") in question_ids}
            entity_ids_for_monitor.discard(None)
            fields = {"企业": client.link_field(sorted(entity_ids_for_monitor)) if entity_ids_for_monitor else []}
            client.update_record(target_ids["AI GEO监测库"], monitor_map[old["record_id"]], fields)

        # Signal count is derived from the V2 source relation after relation writes.
        monitors_after_relation = _record_snapshot(client, target_ids["AI GEO监测库"])
        sources_after_relation = _record_snapshot(client, target_ids["AI GEO监测信源明细"])
        for monitor in monitors_after_relation:
            if (monitor.get("fields") or {}).get("来源旧记录ID") not in owned_monitor_ids:
                continue
            count = len(extract_relation_ids((monitor.get("fields") or {}).get("关联信源明细")))
            client.update_record(target_ids["AI GEO监测库"], monitor["record_id"], {"信源数量": count})

        # Final read-back validation against actual V2 record IDs and exact pair sets.
        monitors = _record_snapshot(client, target_ids["AI GEO监测库"])
        sources = _record_snapshot(client, target_ids["AI GEO监测信源明细"])
        questions = _record_snapshot(client, target_ids["用户问题库"])
        question_ids = set(_target_record_map(questions)[0].values())
        monitor_ids = {item["record_id"] for item in monitors}
        owned_monitor_records = [item for item in monitors if item["record_id"] in set(monitor_map.values())]
        owned_source_records = [item for item in sources if item["record_id"] in set(source_map.values())]
        report["orphan_relation_ids"]["AI GEO监测库"] = sum(
            relation_id not in question_ids
            for item in owned_monitor_records
            for relation_id in extract_relation_ids((item.get("fields") or {}).get("用户问题"))
        )
        report["orphan_relation_ids"]["AI GEO监测信源明细"] = sum(
            relation_id not in monitor_ids
            for item in owned_source_records
            for relation_id in extract_relation_ids((item.get("fields") or {}).get("AI GEO监测"))
        )

        new_question_by_old, _ = _target_record_map(questions)
        new_monitor_by_old, _ = _target_record_map(monitors)
        new_source_by_old, _ = _target_record_map(sources)
        old_question_pairs = relation_pairs(source_records_by_target["AI GEO监测库"], "record_id", "关联词库")
        expected_question_pairs = {(new_monitor_by_old[e], new_question_by_old[q]) for e, q in old_question_pairs if e in new_monitor_by_old and q in new_question_by_old}
        actual_question_pairs = relation_pairs([r for r in monitors if r["record_id"] in set(monitor_map.values())], "record_id", "用户问题")
        old_source_pairs = relation_pairs(source_records_by_target["AI GEO监测信源明细"], "record_id", "来源评估")
        expected_source_pairs = {(new_source_by_old[s], new_monitor_by_old[e]) for s, e in old_source_pairs if s in new_source_by_old and e in new_monitor_by_old}
        actual_source_pairs = relation_pairs([r for r in sources if r["record_id"] in set(source_map.values())], "record_id", "AI GEO监测")
        missing_q, extra_q = relation_pair_diff(expected_question_pairs, actual_question_pairs)
        missing_s, extra_s = relation_pair_diff(expected_source_pairs, actual_source_pairs)
        report["relation_set_mismatches"] = {
            "question": {"missing": len(missing_q), "extra": len(extra_q)},
            "source_monitor": {"missing": len(missing_s), "extra": len(extra_s)},
        }
        for target_name, target_id in (("用户问题库", target_ids["用户问题库"]), ("AI GEO监测库", target_ids["AI GEO监测库"]), ("AI GEO监测信源明细", target_ids["AI GEO监测信源明细"])):
            final_records = _record_snapshot(client, target_id)
            source_ids, source_dupes = _source_ids(source_records_by_target.get(target_name, []))
            actual_map, actual_dupes = _target_record_map(final_records)
            report["missing_source_ids"][target_name] = len(source_ids - set(actual_map))
            report["duplicated_source_ids"][target_name] = len(source_dupes | actual_dupes)

        expected_question_entity_pairs = {
            (question_map[r["record_id"]], entity_ids[select_text((r.get("fields") or {}).get("品牌标识"))])
            for r in source_records_by_target["用户问题库"]
            if select_text((r.get("fields") or {}).get("品牌标识")) in entity_ids
        }
        actual_question_entity_pairs = {
            (r["record_id"], entity_id)
            for r in questions if r["record_id"] in set(question_map.values())
            for entity_id in extract_relation_ids((r.get("fields") or {}).get("企业"))
        }
        missing_question_entity_pairs = expected_question_entity_pairs - actual_question_entity_pairs
        extra_question_entity_pairs = actual_question_entity_pairs - expected_question_entity_pairs
        expected_monitor_entity_pairs = set()
        unlinked_monitor_question_violations = 0
        unlinked_monitor_entity_violations = 0
        for old in source_records_by_target["AI GEO监测库"]:
            old_questions = extract_relation_ids((old.get("fields") or {}).get("关联词库"))
            new_monitor_id = monitor_map[old["record_id"]]
            if not old_questions:
                actual_monitor = next(r for r in monitors if r["record_id"] == new_monitor_id)
                if extract_relation_ids((actual_monitor.get("fields") or {}).get("用户问题")):
                    unlinked_monitor_question_violations += 1
                if extract_relation_ids((actual_monitor.get("fields") or {}).get("企业")):
                    unlinked_monitor_entity_violations += 1
                continue
            for question in source_records_by_target["用户问题库"]:
                if question.get("record_id") in old_questions:
                    entity_id = entity_ids.get(select_text((question.get("fields") or {}).get("品牌标识")))
                    if entity_id:
                        expected_monitor_entity_pairs.add((new_monitor_id, entity_id))
        actual_monitor_entity_pairs = {
            (r["record_id"], entity_id)
            for r in monitors if r["record_id"] in set(monitor_map.values())
            for entity_id in extract_relation_ids((r.get("fields") or {}).get("企业"))
        }
        missing_monitor_entity_pairs = expected_monitor_entity_pairs - actual_monitor_entity_pairs
        extra_monitor_entity_pairs = actual_monitor_entity_pairs - expected_monitor_entity_pairs
        report["entity_mapping_audit"].update({
            "question_entity_links_actual": len(expected_question_entity_pairs & actual_question_entity_pairs),
            "monitor_entity_links_actual": len(expected_monitor_entity_pairs & actual_monitor_entity_pairs),
            "missing_question_entity_pairs": len(missing_question_entity_pairs),
            "extra_question_entity_pairs": len(extra_question_entity_pairs),
            "missing_monitor_entity_pairs": len(missing_monitor_entity_pairs),
            "extra_monitor_entity_pairs": len(extra_monitor_entity_pairs),
            "unlinked_monitor_question_violations": unlinked_monitor_question_violations,
            "unlinked_monitor_entity_violations": unlinked_monitor_entity_violations,
        })
        owned_sources = [r for r in sources if r["record_id"] in set(source_map.values())]
        owned_monitors = [r for r in monitors if r["record_id"] in set(monitor_map.values())]
        actual_source_edges = sum(len(extract_relation_ids((r.get("fields") or {}).get("AI GEO监测"))) for r in owned_sources)
        signal_sum = 0; signal_count_missing = signal_count_unparseable = per_monitor_mismatches = 0
        for monitor in owned_monitors:
            fields = monitor.get("fields") or {}; raw_count = fields.get("信源数量")
            if raw_count is None or raw_count == "" or (isinstance(raw_count, str) and not raw_count.strip()):
                signal_count_missing += 1; continue
            try:
                parsed_count = parse_number_value(raw_count)
            except ValueError:
                signal_count_unparseable += 1; continue
            signal_sum += parsed_count
            if parsed_count != len(extract_relation_ids(fields.get("关联信源明细"))): per_monitor_mismatches += 1
        report["signal_count_audit"].update({"expected_source_edges": expected_source_monitor_edges, "actual_source_edges": actual_source_edges,
            "signal_count_sum": signal_sum, "signal_count_missing": signal_count_missing, "signal_count_unparseable": signal_count_unparseable,
            "per_monitor_mismatches": per_monitor_mismatches,
            "mismatches": per_monitor_mismatches + signal_count_missing + signal_count_unparseable + (actual_source_edges != expected_source_monitor_edges) + (signal_sum != expected_source_monitor_edges)})
        score_expected = {r["record_id"]: parse_number_value((r.get("fields") or {}).get("评估得分")) for r in source_records_by_target["AI GEO监测库"]}
        score_actual = {r.get("fields", {}).get("来源旧记录ID"): (r.get("fields") or {}).get("评估得分") for r in monitors if r["record_id"] in set(monitor_map.values())}
        score_missing = score_mismatch = score_unparseable = score_preserved = 0
        for old_id, expected in score_expected.items():
            if expected is None: continue
            if old_id not in score_actual: score_missing += 1; continue
            try: actual = parse_number_value(score_actual[old_id])
            except ValueError: score_unparseable += 1; continue
            if actual == expected: score_preserved += 1
            else: score_mismatch += 1
        report["score_validation"] = {"expected_non_empty": sum(v is not None for v in score_expected.values()), "preserved": score_preserved, "missing": score_missing, "mismatch": score_mismatch, "unparseable": score_unparseable}
        maintainer_expected = {r["record_id"]: set(parse_person_value((r.get("fields") or {}).get("维护人"))) for r in source_records_by_target["用户问题库"]}
        maintainer_actual = {r.get("fields", {}).get("来源旧记录ID"): set(parse_person_value((r.get("fields") or {}).get("维护人"))) for r in questions}
        marker_expected = {r["record_id"]: set(parse_person_value((r.get("fields") or {}).get("标记人"))) for r in source_records_by_target["AI GEO监测信源明细"]}
        marker_actual = {r.get("fields", {}).get("来源旧记录ID"): set(parse_person_value((r.get("fields") or {}).get("标记人"))) for r in sources}
        report["human_fields_audit"]["final"] = {
            "maintainer_expected_non_empty": sum(bool(v) for v in maintainer_expected.values()),
            "maintainer_preserved": sum(maintainer_actual.get(old_id) == ids for old_id, ids in maintainer_expected.items()),
            "maintainer_missing": sum(old_id not in maintainer_actual or not maintainer_actual[old_id] for old_id, ids in maintainer_expected.items() if ids),
            "maintainer_mismatch": sum(old_id in maintainer_actual and maintainer_actual[old_id] != ids for old_id, ids in maintainer_expected.items()),
            "marker_expected_non_empty": sum(bool(v) for v in marker_expected.values()),
            "marker_missing": sum(old_id not in marker_actual for old_id in marker_expected),
            "marker_mismatch": sum(marker_actual.get(old_id, set()) != ids for old_id, ids in marker_expected.items()),
        }
        business_table_after_ids = {name: {r["record_id"] for r in _record_snapshot(client, target_ids[name])} for name in business_table_before_ids}
        business_table_deltas = {name: len(business_table_after_ids[name] - business_table_before_ids[name]) for name in business_table_before_ids}
        report["business_table_created_by_migration"] = business_table_deltas
        report["business_table_baseline_counts"] = {name: len(ids) for name, ids in business_table_before_ids.items()}

        nonzero = (
            bool(report["schema_conflicts"])
            or any(report["missing_source_ids"].values())
            or any(report["duplicated_source_ids"].values())
            or any(report["orphan_relation_ids"].values())
            or report["missing_question_relations"]
            or report["missing_monitor_relations"]
            or any(item["missing"] or item["extra"] for item in report["relation_set_mismatches"].values())
            or missing_question_entity_pairs or extra_question_entity_pairs
            or missing_monitor_entity_pairs or extra_monitor_entity_pairs
            or unlinked_monitor_question_violations or unlinked_monitor_entity_violations
            or report["signal_count_audit"]["mismatches"] != 0
            or score_missing or score_mismatch or score_unparseable
            or report["human_fields_audit"]["final"]["maintainer_missing"]
            or report["human_fields_audit"]["final"]["maintainer_mismatch"]
            or report["human_fields_audit"]["final"]["marker_mismatch"]
            or any(business_table_deltas.values())
        )
        if nonzero:
            raise MigrationValidationError("final migration validation failed")

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Base V2 增量迁移（默认 dry-run）")
    parser.add_argument("--dry-run", action="store_true", help="只读审计（默认）")
    parser.add_argument("--apply", action="store_true", help="执行写入；本次调用需显式确认")
    parser.add_argument("--apply-schema-only", action="store_true", help="仅创建并校验 V2 schema，不写入业务记录")
    parser.add_argument("--repair-schema-only", action="store_true", help="在空 V2 表上原地修复 schema")
    args = parser.parse_args()
    if sum(bool(value) for value in (args.dry_run, args.apply, args.apply_schema_only, args.repair_schema_only)) > 1:
        parser.error("只能选择一个执行模式")
    try:
        if args.repair_schema_only:
            settings = get_settings()
            client = FeishuBitableClient(settings.feishu_app_id, settings.feishu_app_secret, settings.feishu_app_token, max_retry=settings.feishu_max_retry)
            print(json.dumps(repair_schema(client), ensure_ascii=False, indent=2))
            return 0
        print(json.dumps(run(apply=args.apply or args.apply_schema_only, schema_only=args.apply_schema_only), ensure_ascii=False, indent=2))
        return 0
    except (FeishuAPIError, OSError, ValueError, RuntimeError) as exc:
        print(f"迁移失败，已停止: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""生成本地 ECharts 数据看板 HTML（只读飞书多维表格，不做任何写操作）。

用法：
    .venv/bin/python scripts/dashboard.py                     # 全部数据，输出 reports/dashboard.html
    .venv/bin/python scripts/dashboard.py --days 7            # 只统计最近 7 天（按数据最新日期回溯）
    .venv/bin/python scripts/dashboard.py --output out.html   # 自定义输出路径
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime, timedelta
from html import escape
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import requests

from config.settings import get_settings
from core.base_v2_migration import extract_relation_ids
from core.discovery_metric_aggregation import discovery_metrics_inputs_from_registry
from core.discovery_metrics_contract import (
    NOT_COMPARABLE_REASON_CODES,
    cohort_payload,
    discovery_response,
    empty_baseline_metrics,
    exploration_cohort_payload,
)
from core.discovery_metrics_registry import (
    DiscoveryMetricsRegistryError,
    load_discovery_metrics_registry,
)
from core.discovery_metrics_service import (
    V2SourceBatch,
    aggregate_discovery_metrics_from_sources,
)
from core.feishu_client import FeishuAPIError, FeishuBitableClient
from core.pipeline import v2_discovery_flags
from core.preflight import PreflightError, load_config_overrides
from core.schema import TableSchema

ECHARTS_CDN = "https://cdn.jsdelivr.net/npm/echarts@5/dist/echarts.min.js"
DEFAULT_OUTPUT = PROJECT_ROOT / "reports" / "dashboard.html"

# 品牌露出判定为正向露出的选项
EXPOSURE_POSITIVE = {"首位推荐", "包含推荐"}
# 品牌露出四档在堆叠图中的展示顺序与配色（自上而下为优）
EXPOSURE_LEVELS = ["首位推荐", "包含推荐", "仅背景提及", "未提及"]
EXPOSURE_COLORS = {"首位推荐": "#23b26d", "包含推荐": "#5b8ff9",
                   "仅背景提及": "#f6bd16", "未提及": "#ccd3dd"}
# AI 平台固定展示顺序，未知平台按字母序排在后面
PLATFORM_ORDER = ["DeepSeek", "豆包", "Kimi", "元宝", "千问", "文心一言"]

# ---------------------------------------------------------------- 数据获取


def _ms_to_date(ms: float) -> str:
    """毫秒级 Unix 时间戳 → 本地时区日期字符串 YYYY-MM-DD。"""
    return datetime.fromtimestamp(int(ms) / 1000).strftime("%Y-%m-%d")


# ---------------------------------------------------------------- 企微读取
#
# 飞书停用后，看板的数据源改成企微智能表格。build_v2_dataset 是按飞书原生值的
# 形状写的（关联字段是 {"link_record_ids": [...]}、单选是纯文本、日期是毫秒数），
# 所以这里把企微的 CellValue 归一成同形，下游渲染逻辑一行都不用改。


def _plain(value):
    """CellValue / 原生标量 → 飞书风格标量（单值给标量，多值给列表）。"""
    if isinstance(value, list):
        texts = [
            str(x.get("text") if isinstance(x, dict) else x)
            for x in value
            if (x.get("text") if isinstance(x, dict) else x) not in (None, "")
        ]
        if not texts:
            return None
        return texts[0] if len(texts) == 1 else texts
    return value


def _plain_text(value) -> str:
    plain = _plain(value)
    if isinstance(plain, list):
        return "、".join(plain)
    return str(plain) if plain is not None else ""


def _rel(record_id: str) -> list:
    """构造与飞书关联字段同形的值。

    必须是列表形态：[{"record_ids": [...]}]。
    extract_relation_ids 只认这种结构，给成 {"link_record_ids": [...]} 会静默
    返回空集合，看板就变成「监测数 0」——排查过一次，别再踩。
    """
    return [{"record_ids": [record_id]}] if record_id else []


def load_from_wecom(reader, cfg: dict) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """从企微四张业务表拉数据，返回 (企业, 词库, 监测, 信源)，形状对齐飞书。"""
    sheets = cfg.get("sheet_by_title") or cfg.get("sheet_by_role") or {}

    def rows(title: str) -> list[dict]:
        sheet_id = sheets.get(title)
        if not sheet_id:
            raise SystemExit(f"config/wecom_fields.json 缺子表 {title} 的 sheet_id")
        return list(reader.list_records(sheet_id))

    # 企业知识库：实体编号（ENT-000x）→ record_id
    entities: list[dict] = []
    entity_id_by_code: dict[str, str] = {}
    for r in rows("企业知识库"):
        f = r.get("fields") or {}
        code = _plain_text(f.get("实体编号"))
        if code:
            entity_id_by_code[code] = r["record_id"]
        entities.append({"record_id": r["record_id"], "fields": {
            "标准名称": _plain_text(f.get("标准名称")),
            "实体编号": code,
            "品牌标识": _plain_text(f.get("品牌标识")),
        }})

    # 用户问题库：问题编号（Q-00xx）→ record_id
    questions: list[dict] = []
    question_id_by_code: dict[str, str] = {}
    for r in rows("用户问题库"):
        f = r.get("fields") or {}
        code = _plain_text(f.get("问题编号"))
        if code:
            question_id_by_code[code] = r["record_id"]
        questions.append({"record_id": r["record_id"], "fields": {
            "用户问题": _plain_text(f.get("用户问题")),
            "问题编号": code,
            "品牌标识": _plain_text(f.get("品牌标识")),
            "适用场景": _plain_text(f.get("适用场景")),
            "目标测试平台": _plain(f.get("目标测试平台")) or [],
            # 企微是单选 "1"/"0"，这里还原成飞书复选框的布尔语义：
            # 保留字符串会让 bool("0") == True，统计全变成「已启用」。
            "启用状态": str(_plain(f.get("启用状态")) or "0").strip() == "1",
            "企业": _rel(entity_id_by_code.get(_plain_text(f.get("企业")), "")),
        }})

    # AI GEO监测库：监测编号（GEO-0xxx）→ record_id，供信源明细回填关联
    monitors: list[dict] = []
    monitor_id_by_code: dict[str, str] = {}
    for r in rows("AI GEO监测库"):
        f = r.get("fields") or {}
        code = _plain_text(f.get("监测编号"))
        if code:
            monitor_id_by_code[code] = r["record_id"]
        raw_time = f.get("监测时间")
        try:
            ms = int(str(_plain(raw_time)).strip())
        except (TypeError, ValueError):
            ms = None
        score = _plain(f.get("评估得分"))
        try:
            score = float(score) if score is not None else None
        except (TypeError, ValueError):
            score = None
        monitors.append({"record_id": r["record_id"], "fields": {
            "监测编号": code,
            "监测时间": ms,
            "AI平台": _plain_text(f.get("AI平台")),
            "AI回答内容": _plain_text(f.get("AI回答内容")),
            "评估得分": score,
            "品牌露出状态": _plain_text(f.get("品牌露出状态")),
            "实体认知质检": _plain_text(f.get("实体认知质检")),
            "用户问题": _rel(question_id_by_code.get(_plain_text(f.get("用户问题")), "")),
            "企业": _rel(entity_id_by_code.get(_plain_text(f.get("企业")), "")),
        }})

    sources: list[dict] = []
    for r in rows("AI GEO监测信源明细"):
        f = r.get("fields") or {}
        sources.append({"record_id": r["record_id"], "fields": {
            "AI GEO监测": _rel(monitor_id_by_code.get(_plain_text(f.get("AI GEO监测")), "")),
            "抓取AI平台": _plain_text(f.get("抓取AI平台")),
            "信源平台名称": _plain_text(f.get("信源平台名称")),
            "信源质量": _plain_text(f.get("信源质量")),
        }})

    return entities, questions, monitors, sources


def fetch_evals(client: FeishuBitableClient, table_id: str, f) -> list[dict]:
    """拉取评估记录表，产出 [{record_id, date, platform, score, exposure}]。"""
    evals: list[dict] = []
    for item in client.list_records(table_id):
        fields = item.get("fields") or {}
        ms = fields.get(f.time)
        # 数字字段读回可能是 int/float 或纯数字字符串（如 "1"），统一转 float
        raw_score = fields.get(f.score)
        try:
            score = float(raw_score) if raw_score is not None else None
        except (TypeError, ValueError):
            score = None
        evals.append(
            {
                "record_id": item.get("record_id"),
                "date": _ms_to_date(ms) if isinstance(ms, (int, float)) else None,
                "platform": fields.get(f.platform) or None,
                "score": score,
                "exposure": fields.get(f.exposure) or None,
            }
        )
    return evals


def fetch_sources(
    client: FeishuBitableClient, table_id: str, eval_date_by_id: dict[str, str], sf
) -> list[dict]:
    """拉取信源明细表，按「来源评估」第一条可解析的关联记录挂日期。"""
    sources: list[dict] = []
    for item in client.list_records(table_id):
        fields = item.get("fields") or {}
        date = None
        link = fields.get(sf.link_eval)
        if isinstance(link, list):
            for entry in link:
                ids = entry.get("record_ids") or [] if isinstance(entry, dict) else []
                resolved = next(
                    (eval_date_by_id[rid] for rid in ids if rid in eval_date_by_id), None
                )
                if resolved:
                    date = resolved
                    break
        quality = fields.get(sf.quality)
        sources.append(
            {
                "date": date,
                "ai_platform": fields.get(sf.ai_platform) or None,
                "platform": fields.get(sf.platform) or None,
                "quality": quality if isinstance(quality, str) else None,
            }
        )
    return sources


def apply_days_filter(
    evals: list[dict], sources: list[dict], days: int
) -> tuple[list[dict], list[dict], str | None]:
    """只保留数据最新日期往前 N 天（含当天）的记录，返回 (evals, sources, 起始日期)。"""
    dates = [e["date"] for e in evals if e["date"]] + [s["date"] for s in sources if s["date"]]
    if not dates:
        return evals, sources, None
    max_day = datetime.strptime(max(dates), "%Y-%m-%d").date()
    cutoff = (max_day - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    evals = [e for e in evals if e["date"] and e["date"] >= cutoff]
    sources = [s for s in sources if s["date"] and s["date"] >= cutoff]
    return evals, sources, cutoff


def build_dataset(evals: list[dict], sources: list[dict]) -> dict:
    """组装内嵌到 HTML 的 JSON 数据集。"""
    dates = [e["date"] for e in evals if e["date"]] + [s["date"] for s in sources if s["date"]]
    platforms = {e["platform"] for e in evals if e["platform"]} | {
        s["ai_platform"] for s in sources if s["ai_platform"]
    }

    ordered = [p for p in PLATFORM_ORDER if p in platforms] + sorted(
        platforms - set(PLATFORM_ORDER)
    )
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "date_min": min(dates) if dates else None,
        "date_max": max(dates) if dates else None,
        "ai_platforms": ordered,
        "evals": evals,
        "sources": sources,
    }


V2_TABLE_NAMES = ("企业知识库", "用户问题库", "AI GEO监测库", "AI GEO监测信源明细")
V2_KEYWORDS = {"赫璞HEPU": ("赫璞", "hepu"), "美华康辰": ("美华康辰", "mediste"), "弘德堂": ("弘德堂",)}
def _v2_brand_mappings(entities: list[dict]) -> tuple[tuple[str, str], ...]:
    """Use only exact brand identities already defined by the workbench."""
    from workbench.importer import normalize_brand

    mappings = []
    for record in entities:
        fields = record.get("fields") or {}
        identity = fields.get("品牌标识") or fields.get("标准名称") or fields.get("实体编号")
        try:
            brand_id = normalize_brand(identity)
        except ValueError:
            continue
        record_id = record.get("record_id")
        if isinstance(record_id, str) and record_id.strip():
            mappings.append((record_id, brand_id))
    return tuple(mappings)


def _v2_discovery_metrics(dataset: dict, registry=None) -> dict:
    """Aggregate V2 discovery metrics through the shared registry and adapters."""
    registry = registry or load_discovery_metrics_registry()
    source_batch = V2SourceBatch(
        monitors=dataset.get("discovery_monitors", ()),
        questions=dataset.get("discovery_questions", ()),
        entities=dataset.get("entities", ()),
        source_format="feishu_ids",
        entity_brand_mappings=_v2_brand_mappings(dataset.get("entities", ())),
    )
    responses = {}
    for brand in registry.brands:
        brand_id = brand.brand_id
        inputs = discovery_metrics_inputs_from_registry(registry, brand_id=brand_id)
        if not inputs.fixed_question_sets and not inputs.exploration_queues:
            responses[brand_id] = discovery_response(
                brand_id=brand_id,
                query={"window_semantics": "[start_at, end_at)"},
                status="not_published",
                data_quality={
                    "comparable": False,
                    "reason_codes": ["fixed_question_set_not_published"],
                    "cohort_count": 0,
                    "valid_cohort_count": 0,
                },
                metrics=empty_baseline_metrics("not_published"),
                cohorts=[],
                published_scope={
                    "geo_core_version": None,
                    "alias_versions": [],
                    "member_questions": [],
                    "exploration_queues": [],
                },
                exploration={
                    "status": "not_published",
                    "data_quality": {
                        "comparable": False,
                        "reason_codes": ["exploration_queue_not_published"],
                        "cohort_count": 0,
                        "valid_cohort_count": 0,
                    },
                    "published_queues": [],
                    "metric": None,
                    "cohorts": [],
                    "unassigned_exclusions": [],
                },
            )
            continue

        result = aggregate_discovery_metrics_from_sources(
            registry=registry,
            brand_id=brand_id,
            sources=[source_batch],
        )
        aggregation = result.aggregation
        fixed_cohorts = [
            cohort
            for cohort in aggregation.cohorts
            if any(member[2] != "exploration" for member in cohort.member_questions)
        ]
        exploration_cohorts = [
            cohort
            for cohort in aggregation.cohorts
            if cohort.member_questions
            and all(member[2] == "exploration" for member in cohort.member_questions)
        ]
        fixed_payloads = [cohort_payload(cohort) for cohort in fixed_cohorts]
        exploration_payloads = [
            exploration_cohort_payload(cohort) for cohort in exploration_cohorts
        ]
        valid_fixed = sum(
            any(metric.denominator for metric in (
                cohort.combined_fixed_baseline,
                cohort.unprompted_natural_discovery,
                cohort.branded_baseline,
            ))
            for cohort in fixed_cohorts
        )
        reasons = sorted({
            reason
            for cohort in fixed_cohorts
            for metric in (
                cohort.combined_fixed_baseline,
                cohort.unprompted_natural_discovery,
                cohort.branded_baseline,
            )
            for reason, _ in metric.exclusions
        })
        reasons = sorted(set(reasons) | {
            reason
            for cohort in fixed_cohorts
            for stats in cohort.independent_by_type
            for reason, _ in stats.exclusions
        })
        reasons = sorted(set(reasons) | {
            reason for reason, _ in aggregation.unassigned_exclusions
        } | {
            diagnostic.issue for diagnostic in result.adapter_diagnostics
        })
        if len(fixed_cohorts) > 1:
            reasons = sorted(set(reasons) | {"multiple_cohorts"})
        if not inputs.fixed_question_sets:
            status = "not_published"
            reasons = ["fixed_question_set_not_published"]
        elif valid_fixed:
            status = "ready"
        elif result.adapter_diagnostics or set(reasons) & NOT_COMPARABLE_REASON_CODES:
            status = "not_comparable"
        else:
            status = "insufficient_data"
            if not reasons:
                reasons = ["no_observations_in_scope"]
        metrics = (
            fixed_payloads[0]["metrics"]
            if len(fixed_cohorts) == 1 and valid_fixed == 1
            else empty_baseline_metrics(
                "not_published"
                if not inputs.fixed_question_sets
                else "insufficient_data"
            )
            if not fixed_cohorts
            else None
        )
        exploration_stats = [
            next((item for item in cohort.independent_by_type if item.question_type == "exploration"), None)
            for cohort in exploration_cohorts
        ]
        valid_exploration = sum(bool(item and item.valid) for item in exploration_stats)
        exploration_reasons = sorted({
            reason for item in exploration_stats if item
            for reason, _ in item.exclusions
        })
        if len(exploration_cohorts) > 1:
            exploration_reasons = sorted(
                set(exploration_reasons) | {"multiple_cohorts"}
            )
        if not inputs.exploration_queues:
            exploration_status = "not_published"
            exploration_reasons = ["exploration_queue_not_published"]
        elif valid_exploration:
            exploration_status = "ready"
        elif set(exploration_reasons) & NOT_COMPARABLE_REASON_CODES:
            exploration_status = "not_comparable"
        else:
            exploration_status = "insufficient_data"
            if not exploration_reasons:
                exploration_reasons = ["no_observations_in_scope"]
        exploration_metric = (
            exploration_payloads[0]["exploration"]
            if len(exploration_payloads) == 1
            else None
        )
        responses[brand_id] = discovery_response(
            brand_id=brand_id,
            query={"window_semantics": "[start_at, end_at)"},
            status=status,
            data_quality={
                "comparable": len(fixed_cohorts) == 1 and valid_fixed == 1,
                "reason_codes": reasons,
                "cohort_count": len(fixed_cohorts),
                "valid_cohort_count": valid_fixed,
            },
            metrics=metrics,
            cohorts=fixed_payloads,
            published_scope={
                "geo_core_version": inputs.fixed_question_set.version if inputs.fixed_question_set else None,
                "geo_core_versions": sorted(
                    question_set.version for question_set in inputs.fixed_question_sets
                ),
                "alias_versions": sorted({version for _, version in inputs.aliases}),
                "member_questions": [
                    {
                        "question_id": member.question_id,
                        "question_version": member.question_version,
                        "question_type": member.question_type,
                        "geo_core_version": question_set.version,
                    }
                    for question_set in inputs.fixed_question_sets
                    for member in question_set.members
                ],
                "exploration_queues": [
                    {"queue_id": queue.queue_id, "queue_version": queue.version}
                    for queue in inputs.exploration_queues
                ],
            },
            exploration={
                "status": exploration_status,
                "data_quality": {
                    "comparable": len(exploration_cohorts) == 1 and valid_exploration == 1,
                    "reason_codes": exploration_reasons,
                    "cohort_count": len(exploration_cohorts),
                    "valid_cohort_count": valid_exploration,
                },
                "published_queues": [
                    {"queue_id": queue.queue_id, "queue_version": queue.version}
                    for queue in inputs.exploration_queues
                ],
                "metric": exploration_metric,
                "cohorts": exploration_payloads,
                "unassigned_exclusions": [
                    {"reason": reason, "count": count}
                    for stats in aggregation.unassigned_by_type
                    if stats.question_type == "exploration"
                    for reason, count in stats.exclusions
                ],
            },
            adapter_diagnostics=[
                {
                    "source_kind": item.source_kind,
                    "issue": item.issue,
                    "count": item.count,
                }
                for item in result.adapter_diagnostics
            ],
        )
    return responses


def build_v2_dataset(entities: list[dict], questions: list[dict], monitors: list[dict], sources: list[dict]) -> dict:
    """Build a V2-only dataset; legacy records are never accepted by this function."""
    entity_by_id = {r.get("record_id"): (r.get("fields") or {}).get("标准名称") for r in entities}
    question_by_id = {}
    for r in questions:
        f = r.get("fields") or {}; qid = r.get("record_id")
        entity_ids = extract_relation_ids(f.get("企业"))
        question_by_id[qid] = {"record_id": qid, "question": f.get("用户问题") or "", "entity": next((entity_by_id.get(x) for x in entity_ids), f.get("品牌标识") or "")}
    monitor_rows = []
    for r in monitors:
        f = r.get("fields") or {}; qids = extract_relation_ids(f.get("用户问题")); eid = next((entity_by_id.get(x) for x in extract_relation_ids(f.get("企业"))), "")
        q = question_by_id.get(next(iter(qids), ""), {})
        raw_time = f.get("监测时间"); date = _ms_to_date(raw_time) if isinstance(raw_time, (int, float)) else None
        monitor_rows.append({"record_id": r.get("record_id"), "date": date, "platform": f.get("AI平台"), "score": f.get("评估得分"), "exposure": f.get("品牌露出状态"), "entity_qc": f.get("实体认知质检"), "answer": f.get("AI回答内容") or "", "question": q.get("question", ""), "entity": eid, "question_id": next(iter(qids), ""), "capture_status": f.get("采集状态") or "completed"})
    monitor_ids = {r["record_id"] for r in monitor_rows}
    source_rows = []
    for r in sources:
        f = r.get("fields") or {}; mids = extract_relation_ids(f.get("AI GEO监测")); mid = next(iter(mids & monitor_ids), "")
        source_rows.append({"record_id": r.get("record_id"), "monitor_id": mid, "ai_platform": f.get("抓取AI平台"), "platform": f.get("信源平台名称"), "quality": f.get("信源质量")})
    for row in monitor_rows:
        row["source_count"] = sum(1 for s in source_rows if s["monitor_id"] == row["record_id"])
        row["unbranded"], row["spontaneous"] = v2_discovery_flags(row["question"], row.get("answer", ""), row["entity"])
    return {"mode": "v2", "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "entities": entities, "questions": list(question_by_id.values()), "monitors": monitor_rows, "sources": source_rows, "evals": monitor_rows, "discovery_questions": questions, "discovery_monitors": monitors, "date_min": min((x["date"] for x in monitor_rows if x["date"]), default=None), "date_max": max((x["date"] for x in monitor_rows if x["date"]), default=None), "ai_platforms": sorted({x["platform"] for x in monitor_rows if x["platform"]})}


def _valid_discovery_sample(row: dict) -> bool:
    return bool(row.get("question", "").strip() and row.get("answer", "").strip() and row.get("entity") and row.get("capture_status", "completed") == "completed") and not any(k.lower() in row["question"].lower() for k in V2_KEYWORDS.get(row.get("entity"), (row.get("entity", ""),)))


def v2_metrics(dataset: dict) -> dict:
    monitors = dataset.get("monitors", [])
    sources = dataset.get("sources", [])
    by_entity = {}
    entities = {q.get("entity") for q in dataset.get("questions", [])} | {m.get("entity") for m in monitors}
    for entity in sorted(e for e in entities if e):
        rows = [m for m in monitors if m.get("entity") == entity]
        unbranded = [m for m in rows if _valid_discovery_sample(m)]
        spontaneous = sum(bool(m.get("spontaneous")) for m in unbranded)
        by_entity[entity] = {"monitors": len(rows), "spontaneous": spontaneous, "unbranded_monitor_count": len(unbranded), "spontaneous_rate": spontaneous / len(unbranded) if unbranded else None, "positive": sum(m.get("exposure") in EXPOSURE_POSITIVE for m in rows), "first": sum(m.get("exposure") == "首位推荐" for m in rows), "unmentioned": sum(m.get("exposure") == "未提及" for m in rows), "entity_anomaly": sum(m.get("entity_qc") not in (None, "准确识别为出品/子品牌", "其他") for m in rows)}
    no_brand = [m for m in monitors if _valid_discovery_sample(m)]
    spontaneous = sum(bool(m.get("spontaneous")) for m in no_brand)
    def rate(count):
        return count / len(monitors) if monitors else None
    return {"monitor_total": len(monitors), "spontaneous_rate": spontaneous / len(no_brand) if no_brand else None, "positive_rate": rate(sum(m.get("exposure") in EXPOSURE_POSITIVE for m in monitors)), "first_rate": rate(sum(m.get("exposure") == "首位推荐" for m in monitors)), "unmentioned_rate": rate(sum(m.get("exposure") == "未提及" for m in monitors)), "entity_anomaly_rate": rate(sum(m.get("entity_qc") not in (None, "准确识别为出品/子品牌", "其他") for m in monitors)), "source_total": len(sources), "by_entity": by_entity, "empty_state": not monitors and not sources, "unbranded_monitor_count": len(no_brand), "matrix": _v2_platform_matrix(monitors), "opportunities": _v2_opportunities(monitors), "entity_risk": Counter((m.get("entity_qc") or "其他") for m in monitors)}


def _v2_platform_matrix(monitors: list[dict]) -> dict:
    matrix = {}
    for m in monitors:
        key = (m.get("entity") or "未知", m.get("platform") or "未知")
        row = matrix.setdefault(key, {"monitor_count": 0, "spontaneous": 0, "positive": 0, "unmentioned": 0})
        row["monitor_count"] += 1; row["spontaneous"] += int(bool(m.get("spontaneous"))); row["positive"] += int(m.get("exposure") in EXPOSURE_POSITIVE); row["unmentioned"] += int(m.get("exposure") == "未提及")
    return {f"{e}×{p}": v for (e, p), v in matrix.items()}


def _v2_opportunities(monitors: list[dict]) -> dict:
    rows = [{"question": m.get("question", ""), "entity": m.get("entity", ""), "platform": m.get("platform", ""), "exposure": m.get("exposure", "")} for m in monitors]
    rank = {"首位推荐": 0, "包含推荐": 1, "仅背景提及": 2, "未提及": 3}
    return {"exposed": sorted(rows, key=lambda x: rank.get(x["exposure"], 9))[:10], "missing": [x for x in rows if x["exposure"] == "未提及"][:10]}


def render_v2_html(dataset: dict) -> str:
    metrics = dataset.get("v2_metrics") or v2_metrics(dataset)
    empty = dataset.get("empty_message", "")

    def pct(value):
        return "N/A" if value is None else f"{value * 100:.1f}%"

    def esc(value):
        return escape("" if value is None else str(value), quote=True)

    status_labels = {
        "not_published": "题集尚未发布",
        "not_comparable": "数据暂不可比较",
        "insufficient_data": "有效样本不足",
        "ready": "样本可比较",
    }
    reason_labels = {
        "fixed_question_set_not_published": "固定题集尚未发布",
        "exploration_queue_not_published": "探索题队列尚未发布",
        "no_observations_in_scope": "所选范围内没有观测",
        "multiple_cohorts": "数据分属多个采集队列",
        "question_version_missing": "缺少问题版本",
        "geo_core_version_missing": "缺少固定题集版本",
        "platform_missing": "缺少平台信息",
        "channel_missing": "缺少采集通道信息",
        "config_fingerprint_missing": "缺少采集配置标识",
        "alias_version_missing": "缺少品牌别名版本",
    }

    def status_label(status):
        return status_labels.get(status, "状态待核对")

    def reason_label(code):
        return reason_labels.get(code, code.replace("_", " "))

    def rate(metric):
        metric = metric or {}
        value = metric.get("rate")
        denominator = metric.get("denominator", metric.get("valid", 0))
        return "—" if not denominator or value is None else f"{value * 100:.1f}%"

    def metric_card(label, metric, fallback_status="insufficient_data"):
        metric = metric or {}
        status = metric.get("status", fallback_status)
        status_class = status if status in status_labels else "unknown"
        numerator = esc(metric.get("numerator", metric.get("mentioned", 0)))
        denominator = esc(metric.get("denominator", metric.get("valid", 0)))
        return (
            '<article class="discovery-metric">'
            f'<span class="discovery-metric-title">{esc(label)}</span>'
            f'<strong class="discovery-metric-value">{rate(metric)}</strong>'
            f'<span class="discovery-metric-sample">{numerator} / {denominator} 个有效样本</span>'
            f'<span class="status-pill status-{status_class}">{esc(status_label(status))}</span>'
            "</article>"
        )

    def reason_details(reasons):
        if not reasons:
            return '<p class="muted">当前没有额外排除说明。</p>'
        items = "".join(f"<li>{esc(reason_label(code))}</li>" for code in reasons)
        return (
            f'<details class="quality-details"><summary>查看数据说明（{len(reasons)}）</summary>'
            f"<ul>{items}</ul></details>"
        )

    def cohort_details(cohorts, exploration=False):
        if not cohorts:
            return ""
        show_rates = len(cohorts) > 1
        entries = []
        for cohort in cohorts:
            queue_label = "探索队列" if exploration else "固定题集"
            metadata = (
                f'<p class="muted">平台 {esc("、".join(cohort.get("platforms", [])) or "未知")} · '
                f'通道 {esc(cohort.get("channel") or "未知")} · '
                f'{queue_label} {esc(cohort.get("queue_id") or "未知")} · {esc(cohort.get("queue_version") or "未知")}</p>'
                f'<p class="muted">别名版本 {esc(cohort.get("alias_version") or "未知")} · '
                f'采集配置 {esc(cohort.get("effective_config_fingerprint") or "unknown")}</p>'
            )
            rate_cards = ""
            if show_rates and exploration:
                item = cohort.get("exploration") or {}
                rate_cards = (
                    '<div class="discovery-grid">'
                    + metric_card("探索题品牌提及率", {
                        "numerator": item.get("mentioned", 0),
                        "denominator": item.get("valid", 0),
                        "rate": item.get("rate"),
                        "status": item.get("status", "insufficient_data"),
                    })
                    + "</div>"
                )
            elif show_rates:
                cohort_metrics = cohort.get("metrics") or {}
                rate_cards = (
                    '<div class="discovery-grid">'
                    + metric_card("综合固定基线提及率", cohort_metrics.get("combined_fixed_baseline"))
                    + metric_card("未提示自然发现率", cohort_metrics.get("unprompted_natural_discovery"))
                    + metric_card("品牌提示基准率", cohort_metrics.get("branded_baseline"))
                    + "</div>"
                )
            entries.append(
                f'<article class="cohort-breakdown"><h4>采集队列 {esc(cohort.get("cohort_id") or "未命名")}</h4>'
                + metadata
                + rate_cards
                + "</article>"
            )
        return (
            f'<details class="scope-details"><summary>查看采集范围与版本（{len(cohorts)} 个队列）</summary>'
            + "".join(entries)
            + "</details>"
        )

    def brand_label(brand_id):
        return {
            "hongdetang": "弘德堂",
            "hepu": "赫璞 HEPU",
            "mediste": "美华康辰",
        }.get(brand_id, brand_id)

    def discovery_panel():
        discovery = dataset.get("discovery_metrics") or {}
        if not discovery:
            return ""

        fixed_cards = []
        control_cards = []
        exploration_cards = []
        for brand_id, payload in discovery.items():
            label = esc(brand_label(brand_id))
            quality = payload.get("data_quality", {})
            fixed_metrics = payload.get("metrics") or {}
            fixed_cohorts = payload.get("cohorts", [])
            status = payload.get("status", "insufficient_data")
            fixed_metric_cards = (
                '<p class="cohort-comparison-note">队列条件不同，不能合并总率；请展开逐队列查看。</p>'
                if not fixed_metrics and len(fixed_cohorts) > 1
                else '<div class="discovery-grid">'
                + metric_card("综合固定基线提及率", fixed_metrics.get("combined_fixed_baseline"), status)
                + metric_card("未提示自然发现率", fixed_metrics.get("unprompted_natural_discovery"), status)
                + metric_card("品牌提示基准率", fixed_metrics.get("branded_baseline"), status)
                + "</div>"
            )
            fixed_cards.append(
                '<article class="discovery-brand">'
                f'<div class="discovery-heading"><h3>{label} · 固定需求题集</h3>'
                f'<span class="status-pill">{esc(status_label(status))}</span></div>'
                f'<p class="muted">有效队列 {esc(quality.get("valid_cohort_count", 0))} / {esc(quality.get("cohort_count", 0))}</p>'
                + fixed_metric_cards
                + reason_details(quality.get("reason_codes", []))
                + cohort_details(fixed_cohorts)
                + "</article>"
            )

            for cohort in payload.get("cohorts", []):
                stats = {
                    item.get("question_type"): item
                    for item in cohort.get("independent_by_type", [])
                }
                control = stats.get("branded_control")
                if control:
                    exclusions = control.get("exclusions", [])
                    exclusion_text = [
                        f"{reason_label(reason)} {count} 条"
                        for reason, count in exclusions
                    ]
                    control_cards.append(
                        f'<article class="discovery-support"><h4>{label} · 品牌提示控制题</h4>'
                        f'<p>品牌提及 {esc(control.get("mentioned", 0))} / {esc(control.get("valid", 0))} 个有效样本</p>'
                        + reason_details(exclusion_text)
                        + "</article>"
                    )

            exploration = payload.get("exploration", {})
            exploration_metric = exploration.get("metric") or {
                "rate": None,
                "numerator": 0,
                "denominator": 0,
                "status": exploration.get("status"),
            }
            exploration_quality = exploration.get("data_quality", {})
            exploration_cohorts = exploration.get("cohorts", [])
            exploration_cards.append(
                '<article class="discovery-brand">'
                f'<div class="discovery-heading"><h3>{label} · 探索题</h3>'
                f'<span class="status-pill">{esc(status_label(exploration.get("status")))}</span></div>'
                f'<p class="muted">探索队列 {esc(len(exploration.get("published_queues", [])))} 个</p>'
                '<div class="discovery-grid">'
                + metric_card("探索题品牌提及率", exploration_metric, exploration.get("status", "insufficient_data"))
                + "</div>"
                + reason_details(exploration_quality.get("reason_codes", []))
                + cohort_details(exploration_cohorts, exploration=True)
                + "</article>"
            )

        return (
            '<section id="discovery-metrics" class="card discovery-panel">'
            '<h2>共享发现指标</h2>'
            '<p class="muted discovery-intro">按已发布题集和可比采集配置计算；探索与控制结果单独呈现。</p>'
            + "".join(fixed_cards)
            + '<h3>控制题（独立展示，不计入基线率）</h3>'
            + ("".join(control_cards) or '<p class="muted">暂无已发布控制题数据。</p>')
            + '<h3>探索题（独立队列，不计入固定基线）</h3>'
            + "".join(exploration_cards)
            + "</section>"
        )

    empty = esc(empty)
    kpis = [
        ("历史监测总次数", metrics["monitor_total"]),
        ("历史自然发现率（旧口径）", pct(metrics["spontaneous_rate"])),
        ("历史正向露出率", pct(metrics["positive_rate"])),
        ("历史首位推荐率", pct(metrics["first_rate"])),
        ("历史未提及率", pct(metrics["unmentioned_rate"])),
        ("历史实体认知异常率", pct(metrics["entity_anomaly_rate"])),
        ("历史信源总数", len(dataset["sources"])),
    ]
    cards = "".join(
        f"<article><h3>{esc(entity)}</h3><p>历史监测数 {row['monitors']} · "
        f"历史自然发现率（旧口径） {pct(row['spontaneous_rate'])} · "
        f"正向露出率 {pct(row['positive'] / row['monitors']) if row['monitors'] else 'N/A'} · "
        f"首位推荐率 {pct(row['first'] / row['monitors']) if row['monitors'] else 'N/A'} · "
        f"未提及率 {pct(row['unmentioned'] / row['monitors']) if row['monitors'] else 'N/A'} · "
        f"实体异常率 {pct(row['entity_anomaly'] / row['monitors']) if row['monitors'] else 'N/A'}</p></article>"
        for entity, row in metrics["by_entity"].items()
    )

    def table(rows):
        return (
            "<div class='table-wrap'><table><tr><th>用户问题</th><th>目标实体</th>"
            "<th>AI平台</th><th>露出状态</th></tr>"
            + "".join(
                f"<tr><td>{esc(row['question'])}</td><td>{esc(row['entity'])}</td>"
                f"<td>{esc(row['platform'])}</td><td>{esc(row['exposure'])}</td></tr>"
                for row in rows
            )
            + "</table></div>"
        )

    matrix = "".join(
        f"<li>{esc(key)}: 历史监测数 {row['monitor_count']} / "
        f"旧口径自然发现 {row['spontaneous']} / 正向 {row['positive']} / "
        f"未提及 {row['unmentioned']}</li>"
        for key, row in metrics["matrix"].items()
    ) or "<li>暂无矩阵数据</li>"
    risk = "".join(
        f"<li>{esc(key)}: {esc(value)}</li>"
        for key, value in metrics["entity_risk"].items()
    ) or "<li>暂无实体风险</li>"

    return (
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<title>GEO 品牌发现简报</title>"
        "<style>"
        "*{box-sizing:border-box}body{font:15px/1.6 system-ui,-apple-system,'PingFang SC','Microsoft YaHei',sans-serif;"
        "margin:0;padding:28px;background:#f6f8fa;color:#202b36}"
        ".dashboard{max-width:1360px;margin:0 auto}h1{font-size:30px;line-height:1.25;margin:0 0 8px}"
        "h2{font-size:20px;margin:0 0 12px}h3{font-size:16px;margin:0}h4{font-size:15px;margin:0 0 6px}"
        "p{margin:8px 0}section,article{background:#fff;border:1px solid #e4e9ee;border-radius:10px;"
        "padding:18px;margin:12px 0}.muted{color:#53616e;font-size:14px}"
        ".discovery-panel{padding:22px}.discovery-intro{margin:0 0 16px}"
        ".discovery-brand{padding:16px;border-left:3px solid #245fa6}"
        ".discovery-heading{display:flex;align-items:center;justify-content:space-between;gap:12px}"
        ".status-pill{display:inline-flex;align-items:center;min-height:30px;padding:4px 10px;border-radius:999px;"
        "background:#edf1f4;color:#40505d;font-size:14px;font-weight:650}"
        ".status-ready{background:#e8f3ed;color:#28745a}.status-insufficient_data,.status-not_comparable{"
        "background:#fff3df;color:#935a12}.status-not_published{background:#edf1f4;color:#53616e}"
        ".discovery-grid,.grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}"
        ".discovery-metric{display:flex;flex-direction:column;gap:4px;background:#f4f7fa;border-left:3px solid #245fa6}"
        ".discovery-metric-title{font-size:14px;color:#53616e;font-weight:600}"
        ".discovery-metric-value{font-size:28px;line-height:1.2;font-variant-numeric:tabular-nums}"
        ".discovery-metric-sample{font-size:13px;color:#53616e}.quality-details{font-size:14px;margin-top:8px}"
        ".cohort-comparison-note{padding:10px 12px;border-left:3px solid #935a12;background:#fff8eb;color:#6f4a1e}"
        "summary{cursor:pointer;min-height:32px;display:flex;align-items:center;color:#245fa6;font-weight:600}"
        ".quality-details ul{margin:4px 0 0;padding-left:20px;color:#53616e}"
        ".scope-details{font-size:14px;margin:8px 0}.cohort-breakdown{padding:10px 12px}"
        ".cohort-breakdown p{overflow-wrap:anywhere}.cohort-breakdown .discovery-metric-value{font-size:22px}"
        ".discovery-support{padding:12px 16px}.discovery-support p{margin:3px 0}"
        ".grid article{padding:14px}.table-wrap{overflow-x:auto}table{width:100%;border-collapse:collapse}"
        "td,th{padding:10px 9px;border-bottom:1px solid #e4e9ee;text-align:left}"
        "@media(max-width:700px){body{padding:16px}h1{font-size:25px}.discovery-grid,.grid{grid-template-columns:1fr}"
        ".discovery-heading{align-items:flex-start;flex-direction:column}section,article{padding:15px}}"
        "</style></head><body><main class='dashboard'><h1>GEO 品牌发现简报</h1>"
        f"<p id='empty' class='muted'>{empty}</p>{discovery_panel()}"
        "<section id='kpi'><h2>核心 KPI <span class='status-pill'>历史旧口径</span></h2>"
        "<p class='muted'>这组历史指标不按固定需求题集计算，不能与上方发现指标直接比较。</p>"
        f"<div class='grid'>{''.join(f'<article><b>{esc(label)}</b><div>{esc(value)}</div></article>' for label, value in kpis)}</div></section>"
        f"<section id='entities'><h2>品牌 / 企业总览</h2>{cards or '<p>暂无监测数据</p>'}</section>"
        f"<section id='matrix'><h2>企业 × AI平台</h2><ul>{matrix}</ul></section>"
        f"<section id='opportunities'><h2>GEO机会问题</h2><p class='muted'>来自历史监测记录。</p>"
        f"<h3>最容易获得目标实体露出</h3>{table(metrics['opportunities']['exposed'])}"
        f"<h3>目标实体未出现</h3>{table(metrics['opportunities']['missing'])}</section>"
        f"<section id='risk'><h2>实体认知风险</h2><ul>{risk}</ul></section>"
        "</main></body></html>"
    )
# ---------------------------------------------------------------- ECharts 下载


def download_echarts() -> str | None:
    """尝试下载 ECharts 脚本用于内嵌；失败返回 None（前端回落 CDN）。"""
    try:
        resp = requests.get(ECHARTS_CDN, timeout=30)
        resp.raise_for_status()
        content = resp.text
    except requests.RequestException as exc:
        print(f"ECharts 下载失败，将回落为 CDN 引用: {exc}", file=sys.stderr)
        return None
    # 内容异常小（CDN 错误页）或包含 </script>（内嵌会截断标签）时不用内嵌
    if len(content) < 100_000 or "</script" in content.lower():
        print("ECharts 下载内容异常，将回落为 CDN 引用", file=sys.stderr)
        return None
    return content

# ---------------------------------------------------------------- HTML 模板

HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
  * { box-sizing: border-box; }
  body { margin: 0; padding: 24px; font-family: -apple-system, "PingFang SC",
         "Microsoft YaHei", sans-serif; background: #f4f6fa; color: #26303c; }
  .wrap { max-width: 1280px; margin: 0 auto; }
  h1 { font-size: 22px; margin: 0 0 16px; }
  h2 { font-size: 16px; margin: 0 0 12px; }
  .card { background: #fff; border-radius: 10px; padding: 16px 20px; margin-bottom: 20px;
          box-shadow: 0 1px 4px rgba(30, 40, 60, .08); }
  .toolbar { display: flex; flex-wrap: wrap; gap: 10px; align-items: center;
             background: #fff; border-radius: 10px; padding: 12px 20px; margin-bottom: 20px;
             box-shadow: 0 1px 4px rgba(30, 40, 60, .08); }
  .toolbar label { font-size: 13px; color: #556; }
  .toolbar input[type=date] { border: 1px solid #ccd3dd; border-radius: 6px;
                              padding: 4px 8px; font-size: 13px; }
  .toolbar button { border: 1px solid #ccd3dd; background: #fff; border-radius: 6px;
                    padding: 5px 12px; font-size: 13px; cursor: pointer; }
  .toolbar button:hover { background: #eef3ff; border-color: #7d97ff; }
  #range-hint { font-size: 12px; color: #889; }
  .banner { display: none; background: #fff7e6; border: 1px solid #ffd591;
            border-radius: 8px; padding: 10px 16px; margin-bottom: 16px;
            font-size: 13px; color: #8c6a1d; }
  .pie-grid { display: flex; flex-wrap: wrap; gap: 16px; }
  .pie-cell { width: 320px; border: 1px solid #e5e9f0; border-radius: 8px; padding: 8px 12px; }
  .pie-cell h3 { font-size: 14px; margin: 4px 0 0; }
  .pie-cell h3 small { color: #889; font-weight: normal; margin-left: 6px; }
  .pie-chart { width: 100%; height: 240px; }
  .pie-empty { height: 240px; display: flex; align-items: center; justify-content: center;
               color: #a0a8b4; font-size: 13px; }
  .kpi-grid { display: flex; flex-wrap: wrap; gap: 14px; }
  .kpi-cell { flex: 1 1 180px; border: 1px solid #e5e9f0; border-radius: 8px;
              padding: 12px 16px; }
  .kpi-cell .kpi-label { font-size: 12px; color: #889; }
  .kpi-cell .kpi-value { font-size: 24px; font-weight: 700; margin-top: 4px; }
  .kpi-cell .kpi-sub { font-size: 11px; color: #a0a8b4; margin-top: 2px; }
  #chart-exposure { width: 100%; height: 380px; }
  #chart-trend { width: 100%; height: 420px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { border-bottom: 1px solid #edf0f5; padding: 8px 10px; text-align: right; }
  th:first-child, td:first-child { text-align: left; }
  th { background: #f7f9fc; color: #556; font-weight: 600; }
  tbody tr:hover { background: #f7f9fc; }
  .muted { color: #a0a8b4; }
  footer { font-size: 12px; color: #98a0ac; margin-top: -8px; }
</style>
</head>
<body>
<div class="wrap">
  <h1>__TITLE__</h1>
  <div class="toolbar">
    <label>起始 <input type="date" id="start-date"></label>
    <label>结束 <input type="date" id="end-date"></label>
    <button type="button" data-range="7">近7天</button>
    <button type="button" data-range="30">近30天</button>
    <button type="button" data-range="all">全部</button>
    <span id="range-hint"></span>
  </div>
  <div id="cdn-warning" class="banner"></div>
  <div id="empty-banner" class="banner">当前筛选范围内暂无数据，请调整日期范围。</div>

  <section class="card">
    <h2>核心指标</h2>
    <div id="kpi-grid" class="kpi-grid"></div>
  </section>

  <section class="card">
    <h2>品牌露出趋势（按状态堆叠，越靠上的颜色越优）</h2>
    <div id="chart-exposure"></div>
  </section>

  <section class="card">
    <h2>信源平台分布（按 AI 平台）</h2>
    <div id="pie-grid" class="pie-grid"></div>
  </section>

  <section class="card">
    <h2>每日趋势</h2>
    <div id="chart-trend"></div>
  </section>

  <section class="card">
    <h2>每日明细</h2>
    <table id="detail-table">
      <thead>
        <tr>
          <th>日期</th><th>评估次数</th><th>平均得分</th>
          <th>品牌露出率</th><th>信源总数</th><th>高质量信源数</th>
        </tr>
      </thead>
      <tbody></tbody>
    </table>
  </section>

  <footer>数据生成时间：<span id="generated-at"></span></footer>
</div>

<script id="dashboard-data" type="application/json">__DATA__</script>
__ECHARTS__
<script>
"use strict";
var DATA = JSON.parse(document.getElementById("dashboard-data").textContent);
var EXPOSURE_POSITIVE = ["首位推荐", "包含推荐"];
var EXPOSURE_LEVELS = ["首位推荐", "包含推荐", "仅背景提及", "未提及"];
var EXPOSURE_COLORS = { "首位推荐": "#23b26d", "包含推荐": "#5b8ff9",
                        "仅背景提及": "#f6bd16", "未提及": "#ccd3dd" };
var charts = [];

function showBanner(el, text) {
  var node = document.getElementById(el);
  node.textContent = text;
  node.style.display = "block";
}

function pad(n) { return String(n).padStart(2, "0"); }
function dstr(d) { return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()); }
function eachDate(start, end, cb) {
  var d = new Date(start + "T00:00:00");
  var stop = new Date(end + "T00:00:00");
  while (d <= stop) { cb(dstr(d)); d.setDate(d.getDate() + 1); }
}
function shiftDate(dateStr, days) {
  var d = new Date(dateStr + "T00:00:00");
  d.setDate(d.getDate() + days);
  return dstr(d);
}

function isFullRange(start, end) {
  return !DATA.date_min || (start <= DATA.date_min && end >= DATA.date_max);
}
function evalVisible(e, start, end, full) {
  if (!e.date) return full;
  return e.date >= start && e.date <= end;
}
function sourceVisible(s, start, end, full) {
  if (!s.date) return full;
  return s.date >= start && s.date <= end;
}

/* 选项超过 12 个时，把占比小的归并为「其他」 */
function mergeSlices(counter) {
  var pairs = [];
  for (var name in counter) { pairs.push([name, counter[name]]); }
  pairs.sort(function (a, b) { return b[1] - a[1]; });
  if (pairs.length <= 12) return pairs;
  var top = pairs.slice(0, 11);
  var rest = 0;
  pairs.slice(11).forEach(function (p) { rest += p[1]; });
  top.push(["其他", rest]);
  return top;
}

function renderPies(start, end, full) {
  var grid = document.getElementById("pie-grid");
  grid.innerHTML = "";

  var evals = DATA.evals.filter(function (e) { return evalVisible(e, start, end, full); });
  var sources = DATA.sources.filter(function (s) { return sourceVisible(s, start, end, full); });

  var active = [];
  DATA.ai_platforms.forEach(function (p) {
    var hasEval = evals.some(function (e) { return e.platform === p; });
    var hasSource = sources.some(function (s) { return s.ai_platform === p; });
    if (hasEval || hasSource) active.push(p);
  });
  if (active.length === 0) return;

  active.forEach(function (p) {
    var cell = document.createElement("div");
    cell.className = "pie-cell";
    var counter = {};
    var total = 0;
    sources.forEach(function (s) {
      if (s.ai_platform === p && s.platform) {
        counter[s.platform] = (counter[s.platform] || 0) + 1;
        total += 1;
      }
    });
    var h3 = document.createElement("h3");
    h3.textContent = p;
    var small = document.createElement("small");
    small.textContent = "信源 " + total + " 条";
    h3.appendChild(small);
    cell.appendChild(h3);

    if (total === 0) {
      var empty = document.createElement("div");
      empty.className = "pie-empty";
      empty.textContent = "暂无信源数据";
      cell.appendChild(empty);
      grid.appendChild(cell);
      return;
    }

    var box = document.createElement("div");
    box.className = "pie-chart";
    cell.appendChild(box);
    grid.appendChild(cell);

    if (typeof echarts === "undefined") {
      box.className = "pie-empty";
      box.textContent = "ECharts 未加载，无法渲染图表";
      return;
    }

    var slices = mergeSlices(counter).map(function (p2) { return { name: p2[0], value: p2[1] }; });
    var chart = echarts.init(box);
    chart.setOption({
      tooltip: { trigger: "item", formatter: "{b}: {c} 条 ({d}%)" },
      legend: { bottom: 0, type: "scroll", textStyle: { fontSize: 11 } },
      series: [{
        type: "pie",
        radius: ["38%", "62%"],
        center: ["50%", "44%"],
        avoidLabelOverlap: true,
        itemStyle: { borderRadius: 4, borderColor: "#fff", borderWidth: 1 },
        label: { show: false },
        data: slices
      }]
    });
    charts.push(chart);
  });
}

function renderExposure(start, end, full) {
  var el = document.getElementById("chart-exposure");
  var evals = DATA.evals.filter(function (e) { return evalVisible(e, start, end, full); });
  var stat = {};
  eachDate(start, end, function (d) {
    stat[d] = { "首位推荐": 0, "包含推荐": 0, "仅背景提及": 0, "未提及": 0, total: 0 };
  });
  evals.forEach(function (e) {
    if (!stat[e.date] || !e.exposure) return;
    if (!(e.exposure in stat[e.date])) return;
    stat[e.date][e.exposure] += 1;
    stat[e.date].total += 1;
  });
  var dates = Object.keys(stat).sort();
  var series = EXPOSURE_LEVELS.map(function (lv) {
    return {
      name: lv, type: "bar", stack: "exposure", barMaxWidth: 42,
      itemStyle: { color: EXPOSURE_COLORS[lv] },
      data: dates.map(function (d) { return stat[d][lv]; })
    };
  });
  var rate = dates.map(function (d) {
    var st = stat[d];
    var pos = st["首位推荐"] + st["包含推荐"];
    return st.total ? +(pos / st.total * 100).toFixed(1) : null;
  });
  series.push({
    name: "正向露出率%", type: "line", data: rate, connectNulls: true,
    itemStyle: { color: "#e8684a" }, lineStyle: { width: 2.5 },
    label: { show: true, position: "top", formatter: "{c}%", fontSize: 10, color: "#e8684a" }
  });

  if (typeof echarts === "undefined") {
    el.style.height = "60px";
    el.innerHTML = '<div class="pie-empty">ECharts 未加载，无法渲染露出趋势图</div>';
    return;
  }
  var chart = echarts.init(el);
  chart.setOption({
    tooltip: { trigger: "axis", axisPointer: { type: "shadow" } },
    legend: { top: 0 },
    grid: { left: 48, right: 60, top: 40, bottom: 32 },
    xAxis: { type: "category", data: dates },
    yAxis: { type: "value", name: "评估次数", minInterval: 1 },
    series: series
  }, true);
  charts.push(chart);
}

function renderKpi(start, end, full) {
  var evals = DATA.evals.filter(function (e) { return evalVisible(e, start, end, full); });
  var sources = DATA.sources.filter(function (s) { return sourceVisible(s, start, end, full); });
  var total = evals.length;
  var first = 0, included = 0, bg = 0, none = 0, scoreSum = 0, scoreN = 0;
  var platMap = {};
  evals.forEach(function (e) {
    if (e.exposure === "首位推荐") first += 1;
    else if (e.exposure === "包含推荐") included += 1;
    else if (e.exposure === "仅背景提及") bg += 1;
    else if (e.exposure === "未提及") none += 1;
    if (e.score != null) { scoreSum += e.score; scoreN += 1; }
  });
  sources.forEach(function (s) {
    if (!s.ai_platform) return;
    platMap[s.ai_platform] = (platMap[s.ai_platform] || 0) + 1;
  });
  var exposureRate = total ? +((first + included) / total * 100).toFixed(1) : null;
  var avgScore = scoreN ? +(scoreSum / scoreN).toFixed(2) : null;
  var high = sources.filter(function (s) { return s.quality === "高"; }).length;
  var topPlat = "—", topN = 0;
  for (var p in platMap) { if (platMap[p] > topN) { topPlat = p; topN = platMap[p]; } }

  var cells = [
    ["评估总数", total, "范围内全部评估记录"],
    ["正向露出率", exposureRate == null ? "—" : exposureRate + "%", "首位推荐 + 包含推荐"],
    ["平均得分", avgScore == null ? "—" : avgScore + "★", "1~5 星（未提及=1）"],
    ["首位推荐", total ? first : 0, "推荐清单第 1 位次数"],
    ["未提及", total ? none : 0, "AI 完全没提品牌"],
    ["高质量信源", high, "信源质量=高（官网/知乎等）"],
    ["信源最多平台", topPlat, "AI 最常引用的内容平台"]
  ];
  var grid = document.getElementById("kpi-grid");
  grid.innerHTML = cells.map(function (c) {
    return '<div class="kpi-cell"><div class="kpi-label">' + c[0] +
           '</div><div class="kpi-value">' + c[1] +
           '</div><div class="kpi-sub">' + c[2] + "</div></div>";
  }).join("");
}

function renderTrend(start, end, full) {
  var el = document.getElementById("chart-trend");
  var evals = DATA.evals.filter(function (e) { return evalVisible(e, start, end, full); });
  var sources = DATA.sources.filter(function (s) { return sourceVisible(s, start, end, full); });
  var stat = {};
  eachDate(start, end, function (d) {
    stat[d] = { evals: 0, scoreSum: 0, scoreN: 0, exposure: 0, sources: 0, high: 0 };
  });
  evals.forEach(function (e) {
    if (!stat[e.date]) return;
    stat[e.date].evals += 1;
    if (e.score != null) { stat[e.date].scoreSum += e.score; stat[e.date].scoreN += 1; }
    if (EXPOSURE_POSITIVE.indexOf(e.exposure) >= 0) stat[e.date].exposure += 1;
  });
  sources.forEach(function (s) {
    if (!stat[s.date]) return;
    stat[s.date].sources += 1;
    if (s.quality === "高") stat[s.date].high += 1;
  });

  var dates = Object.keys(stat).sort();
  var evalCnt = [], avgScore = [], exposureRate = [], srcCnt = [], highCnt = [];
  dates.forEach(function (d) {
    var st = stat[d];
    evalCnt.push(st.evals);
    avgScore.push(st.scoreN ? +(st.scoreSum / st.scoreN).toFixed(2) : null);
    exposureRate.push(st.evals ? +(st.exposure / st.evals * 100).toFixed(1) : null);
    srcCnt.push(st.sources);
    highCnt.push(st.high);
  });

  if (typeof echarts === "undefined") {
    el.style.height = "60px";
    el.innerHTML = '<div class="pie-empty">ECharts 未加载，无法渲染趋势图（明细表仍可用）</div>';
    return;
  }

  var chart = echarts.init(el);
  chart.setOption({
    tooltip: { trigger: "axis", axisPointer: { type: "shadow" } },
    legend: { top: 0 },
    grid: { left: 48, right: 100, top: 40, bottom: 32 },
    xAxis: { type: "category", data: dates },
    yAxis: [
      { type: "value", name: "次数", minInterval: 1 },
      { type: "value", name: "平均得分", min: 0, max: 5, position: "right" },
      { type: "value", name: "露出率%", min: 0, max: 100, position: "right", offset: 52 }
    ],
    series: [
      { name: "每日评估次数", type: "bar", yAxisIndex: 0, data: evalCnt,
        itemStyle: { color: "#5b8ff9" } },
      { name: "每日信源总数", type: "bar", yAxisIndex: 0, data: srcCnt,
        itemStyle: { color: "#61ddaa" } },
      { name: "每日平均得分", type: "line", yAxisIndex: 1, data: avgScore,
        connectNulls: true, itemStyle: { color: "#f6bd16" } },
      { name: "品牌露出率%", type: "line", yAxisIndex: 2, data: exposureRate,
        connectNulls: true, itemStyle: { color: "#e8684a" } }
    ]
  }, true);
  charts.push(chart);
}

function renderTable(start, end, full) {
  var tbody = document.querySelector("#detail-table tbody");
  var evals = DATA.evals.filter(function (e) { return evalVisible(e, start, end, full); });
  var sources = DATA.sources.filter(function (s) { return sourceVisible(s, start, end, full); });

  var stat = {};
  eachDate(start, end, function (d) {
    stat[d] = { evals: 0, scoreSum: 0, scoreN: 0, exposure: 0, sources: 0, high: 0 };
  });
  evals.forEach(function (e) {
    if (!stat[e.date]) return;
    stat[e.date].evals += 1;
    if (e.score != null) { stat[e.date].scoreSum += e.score; stat[e.date].scoreN += 1; }
    if (EXPOSURE_POSITIVE.indexOf(e.exposure) >= 0) stat[e.date].exposure += 1;
  });
  sources.forEach(function (s) {
    if (!stat[s.date]) return;
    stat[s.date].sources += 1;
    if (s.quality === "高") stat[s.date].high += 1;
  });

  var rows = [];
  Object.keys(stat).sort().reverse().forEach(function (d) {
    var st = stat[d];
    var avg = st.scoreN ? (st.scoreSum / st.scoreN).toFixed(2) : "—";
    var rate = st.evals ? (st.exposure / st.evals * 100).toFixed(1) + "%" : "—";
    rows.push("<tr><td>" + d + "</td><td>" + st.evals + "</td><td>" + avg + "</td><td>" +
              rate + "</td><td>" + st.sources + "</td><td>" + st.high + "</td></tr>");
  });
  tbody.innerHTML = rows.length
    ? rows.join("")
    : '<tr><td colspan="6" class="muted">暂无数据</td></tr>';
}

function render() {
  var start = document.getElementById("start-date").value;
  var end = document.getElementById("end-date").value;
  var emptyBanner = document.getElementById("empty-banner");
  emptyBanner.style.display = "none";

  if (!start || !end || start > end) {
    showBanner("empty-banner", "请选择有效的日期范围（起始不晚于结束）。");
    return;
  }
  var full = isFullRange(start, end);
  document.getElementById("range-hint").textContent =
    "统计范围：" + start + " ~ " + end + (full ? "（全部数据）" : "");

  var hasData = DATA.evals.some(function (e) { return evalVisible(e, start, end, full); }) ||
                DATA.sources.some(function (s) { return sourceVisible(s, start, end, full); });
  if (!hasData) { emptyBanner.style.display = "block"; }

  charts.forEach(function (c) { c.dispose(); });
  charts = [];

  renderKpi(start, end, full);
  renderExposure(start, end, full);
  renderPies(start, end, full);
  renderTrend(start, end, full);
  renderTable(start, end, full);
}

function setRange(days) {
  if (!DATA.date_min || !DATA.date_max) return;
  document.getElementById("end-date").value = DATA.date_max;
  document.getElementById("start-date").value =
    days === "all" ? DATA.date_min : shiftDate(DATA.date_max, -(Number(days) - 1));
  render();
}

(function init() {
  document.getElementById("generated-at").textContent = DATA.generated_at || "—";

  if (!DATA.embedded) {
    showBanner("cdn-warning",
      "ECharts 未能内嵌，当前通过 CDN 在线加载，打开本页需要联网；离线打开时图表区域将为空白。");
  }
  if (typeof echarts === "undefined") {
    showBanner("cdn-warning", "ECharts 加载失败：图表无法渲染（表格仍可用）。请联网后刷新或重新生成看板。");
  }

  var startInput = document.getElementById("start-date");
  var endInput = document.getElementById("end-date");
  if (DATA.date_min) { startInput.min = DATA.date_min; endInput.min = DATA.date_min; }
  if (DATA.date_max) { startInput.max = DATA.date_max; endInput.max = DATA.date_max; }
  startInput.value = DATA.date_min || "";
  endInput.value = DATA.date_max || "";

  startInput.addEventListener("change", render);
  endInput.addEventListener("change", render);
  document.querySelectorAll(".toolbar button[data-range]").forEach(function (btn) {
    btn.addEventListener("click", function () { setRange(btn.getAttribute("data-range")); });
  });
  window.addEventListener("resize", function () {
    charts.forEach(function (c) { c.resize(); });
  });

  render();
})();
</script>
</body>
</html>
"""


def render_html(dataset: dict, echarts_js: str | None) -> str:
    """组装单文件 HTML：echarts_js 非空则内嵌脚本，否则回落 CDN 引用。"""
    dataset["embedded"] = echarts_js is not None
    payload = json.dumps(dataset, ensure_ascii=False).replace("</", "<\\/")
    echarts_block = (
        "<script>" + echarts_js + "</script>"
        if echarts_js is not None
        else f'<script src="{ECHARTS_CDN}"></script>'
    )

    html = HTML_TEMPLATE
    html = html.replace("__TITLE__", "AI 搜索表现分析数据看板")
    html = html.replace("__DATA__", payload)
    html = html.replace("__ECHARTS__", echarts_block)
    return html

# ---------------------------------------------------------------- 自检


DATA_BLOCK_RE = re.compile(
    r'<script id="dashboard-data" type="application/json">(.*?)</script>', re.DOTALL
)
REQUIRED_KEYS = ["generated_at", "date_min", "date_max", "ai_platforms", "evals", "sources", "embedded"]
REQUIRED_CONTAINERS = ["chart-trend", "chart-exposure", "pie-grid", "detail-table",
                       "start-date", "end-date"]


def self_check(path: Path, expect_evals: int, expect_sources: int) -> list[tuple[str, bool, str]]:
    """重新读取生成的 HTML 并逐项校验，返回 [(检查项, 是否通过, 说明)]。"""
    results: list[tuple[str, bool, str]] = []
    html = path.read_text(encoding="utf-8")

    match = DATA_BLOCK_RE.search(html)
    results.append(("内嵌 JSON 数据块存在", match is not None, "script#dashboard-data"))
    if not match:
        return results

    try:
        data = json.loads(match.group(1))
        results.append(("内嵌 JSON 可解析", True, f"{len(match.group(1))} 字符"))
    except json.JSONDecodeError as exc:
        results.append(("内嵌 JSON 可解析", False, str(exc)))
        return results

    missing_keys = [k for k in REQUIRED_KEYS if k not in data]
    results.append(
        (
            "数据键齐全",
            not missing_keys,
            f"evals={len(data.get('evals', []))}, sources={len(data.get('sources', []))}"
            + (f"，缺失: {missing_keys}" if missing_keys else ""),
        )
    )
    results.append(
        (
            "数据条数与统计一致",
            len(data.get("evals", [])) == expect_evals
            and len(data.get("sources", [])) == expect_sources,
            f"预期 evals={expect_evals}, sources={expect_sources}",
        )
    )

    found = [cid for cid in REQUIRED_CONTAINERS if f'id="{cid}"' in html]
    results.append(("图表容器与控件存在", len(found) == len(REQUIRED_CONTAINERS), ", ".join(found)))

    has_title = "AI 搜索表现分析数据看板" in html
    results.append(("页面标题存在", has_title, "AI 搜索表现分析数据看板"))

    if data.get("embedded"):
        inline_ok = '<script src="' not in html and html.count("<script>") >= 2
        results.append(("ECharts 内嵌", inline_ok, "脚本已内嵌，可离线打开"))
    else:
        cdn_ok = ECHARTS_CDN in html
        results.append(("ECharts CDN 回落", cdn_ok, f"引用 {ECHARTS_CDN}，打开需联网"))
    return results

# ---------------------------------------------------------------- 入口


def print_summary(evals: list[dict], sources: list[dict], cutoff: str | None) -> None:
    dates = [e["date"] for e in evals if e["date"]] + [s["date"] for s in sources if s["date"]]
    by_platform = Counter(s["ai_platform"] for s in sources if s["ai_platform"])
    print("== 统计摘要 ==")
    if dates:
        print(f"数据日期范围: {min(dates)} ~ {max(dates)}")
    else:
        print("数据日期范围: （无数据）")
    if cutoff:
        print(f"--days 筛选: 仅统计 {cutoff} 之后（含当天）的数据")
    parts = ", ".join(
        f"{p}={by_platform.get(p, 0)}" for p in PLATFORM_ORDER
    )
    print(f"各 AI 平台信源数: {parts}")
    unlinked = sum(1 for s in sources if not s["date"])
    print(f"总评估数: {len(evals)}，总信源数: {len(sources)}"
          + (f"（其中 {unlinked} 条信源未关联到日期）" if unlinked else ""))


def main() -> int:
    parser = argparse.ArgumentParser(description="生成 AI 搜索表现分析数据看板 HTML（只读飞书 / 企微）")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="输出 HTML 路径")
    parser.add_argument("--days", type=int, default=None, help="只统计最近 N 天（按数据最新日期回溯）")
    parser.add_argument("--v2", action="store_true", help="只读取 V2 四张业务表")
    parser.add_argument("--read-source", choices=("feishu", "wecom"), default=None,
                        help="数据源，覆盖 .env 的 READ_SOURCE")
    args = parser.parse_args()

    settings = get_settings()
    read_source = args.read_source or settings.parse_read_source()

    if read_source == "wecom":
        from core.wecom_client import build_wecom_reader, load_field_map

        fields_file = PROJECT_ROOT / settings.wecom_fields_file
        reader = build_wecom_reader(
            corpid=settings.wecom_corpid,
            corpsecret=settings.wecom_corpsecret,
            fields_file=fields_file,
        )
        if reader is None or not reader.is_configured():
            print("企微读取源未配置完整（docid / sheet_by_role / corpid / secret）", file=sys.stderr)
            return 1
        entities, questions, monitors, sources = load_from_wecom(
            reader, load_field_map(fields_file)
        )
        dataset = build_v2_dataset(entities, questions, monitors, sources)
        dataset["v2_metrics"] = v2_metrics(dataset)
        try:
            dataset["discovery_metrics"] = _v2_discovery_metrics(dataset)
        except DiscoveryMetricsRegistryError as exc:
            print(f"发现指标注册表不可用: {exc}", file=sys.stderr)
            return 1
        dataset["empty_message"] = (
            "企微已就绪，尚无真实监测结果。" if not monitors and not sources else ""
        )
        html = render_v2_html(dataset)
        out_path: Path = args.output
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(html, encoding="utf-8")
        enabled = sum(bool((r.get("fields") or {}).get("启用状态")) for r in questions)
        print(
            f"V2 看板已生成（企微源）: questions={len(questions)}, enabled={enabled}, "
            f"monitors={len(monitors)}, sources={len(sources)}\n输出: {out_path}"
        )
        return 0

    client = FeishuBitableClient(
        settings.feishu_app_id,
        settings.feishu_app_secret,
        settings.feishu_app_token,
        max_retry=settings.feishu_max_retry,
    )
    if args.v2:
        tables = {x["name"]: x["table_id"] for x in client.list_tables()}
        if any(name not in tables for name in V2_TABLE_NAMES):
            print("V2 表结构不完整", file=sys.stderr); return 1
        entities = list(client.list_records(tables["企业知识库"]))
        questions = list(client.list_records(tables["用户问题库"]))
        monitors = list(client.list_records(tables["AI GEO监测库"]))
        sources = list(client.list_records(tables["AI GEO监测信源明细"]))
        dataset = build_v2_dataset(entities, questions, monitors, sources)
        dataset["v2_metrics"] = v2_metrics(dataset)
        try:
            dataset["discovery_metrics"] = _v2_discovery_metrics(dataset)
        except DiscoveryMetricsRegistryError as exc:
            print(f"发现指标注册表不可用: {exc}", file=sys.stderr)
            return 1
        dataset["empty_message"] = "V2 已就绪，尚无真实监测结果。" if not monitors and not sources else ""
        html = render_v2_html(dataset)
        out_path: Path = args.output; out_path.parent.mkdir(parents=True, exist_ok=True); out_path.write_text(html, encoding="utf-8")
        print(f"V2 看板已生成: questions={len(questions)}, enabled={sum(bool((r.get('fields') or {}).get('启用状态')) for r in questions)}, monitors={len(monitors)}, sources={len(sources)}")
        if not monitors and not sources: print(dataset["empty_message"])
        return 0

    # 只读看板也走同一份契约：系统配置表里改了字段名/表 ID，这里自动跟随
    schema = TableSchema()
    try:
        overrides = load_config_overrides(client, schema)
        if overrides:
            from core.schema import apply_config_overrides
            apply_config_overrides(schema, overrides)
    except PreflightError as exc:
        print(f"读取系统配置表失败: {exc}", file=sys.stderr)
        return 1
    try:
        print("正在拉取评估记录表 ...")
        evals = fetch_evals(
            client, schema.table_record or settings.feishu_record_table_id, schema.record
        )
        print(f"  获取 {len(evals)} 条评估记录")
        print("正在拉取信源明细表 ...")
        eval_date_by_id = {e["record_id"]: e["date"] for e in evals if e["record_id"] and e["date"]}
        sources = fetch_sources(
            client, schema.table_source or settings.feishu_source_table_id,
            eval_date_by_id, schema.source,
        )
        print(f"  获取 {len(sources)} 条信源记录")
    except FeishuAPIError as exc:
        print(f"飞书 API 错误: {exc}", file=sys.stderr)
        return 1
    except requests.RequestException as exc:
        print(f"网络异常，无法访问飞书: {exc}", file=sys.stderr)
        return 1

    cutoff = None
    if args.days and args.days > 0:
        evals, sources, cutoff = apply_days_filter(evals, sources, args.days)

    dataset = build_dataset(evals, sources)
    echarts_js = download_echarts()
    html = render_html(dataset, echarts_js)

    out_path: Path = args.output
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(html, encoding="utf-8")
    except OSError as exc:
        print(f"写入 HTML 失败 ({out_path}): {exc}", file=sys.stderr)
        return 1

    print_summary(evals, sources, cutoff)
    if not dataset["evals"] and not dataset["sources"]:
        print("提示: 无任何数据，已生成带提示的空看板。")

    results = self_check(out_path, len(evals), len(sources))
    print("== 自检结果 ==")
    all_pass = True
    for name, ok, detail in results:
        mark = "PASS" if ok else "FAIL"
        if not ok:
            all_pass = False
        print(f"[{mark}] {name} ({detail})")

    size_kb = out_path.stat().st_size / 1024
    mode = "内嵌 ECharts（离线可用）" if echarts_js else "CDN 回落（打开需联网）"
    print("== 生成完成 ==")
    print(f"输出文件: {out_path} ({size_kb:.1f} KB，ECharts {mode})")
    return 0 if all_pass else 2


if __name__ == "__main__":
    sys.exit(main())

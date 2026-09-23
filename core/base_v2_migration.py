"""Base V2 迁移的纯校验与执行辅助。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable
from collections import Counter
import math


@dataclass
class SourceIdValidation:
    missing_source_ids: set[str] = field(default_factory=set)
    duplicated_source_ids: set[str] = field(default_factory=set)
    orphan_relation_ids: set[str] = field(default_factory=set)


def extract_relation_ids(value: object) -> set[str]:
    """提取飞书关联字段返回值中的 record_ids，不接受文本猜测。"""
    if not isinstance(value, list):
        return set()
    result: set[str] = set()
    for item in value:
        if isinstance(item, str) and item:
            result.add(item)
            continue
        if isinstance(item, dict):
            ids = item.get("record_ids")
            if isinstance(ids, list):
                result.update(str(record_id) for record_id in ids if record_id)
    return result


def relation_audit(records: Iterable[dict], field_name: str) -> dict[str, int]:
    total = with_relation = edges = without_relation = unparseable = 0
    for record in records:
        total += 1
        value = (record.get("fields") or {}).get(field_name)
        if value is None:
            without_relation += 1
            continue
        if not isinstance(value, list) or any(not isinstance(item, dict) or not isinstance(item.get("record_ids"), list) for item in value):
            unparseable += 1
            continue
        ids = extract_relation_ids(value)
        if ids:
            with_relation += 1
            edges += len(ids)
        else:
            without_relation += 1
    return {"records": total, "with_relation": with_relation, "edges": edges, "without_relation": without_relation, "unparseable": unparseable}


def relation_pairs(records: Iterable[dict], source_field: str, relation_field: str) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for record in records:
        left = record.get("record_id")
        if not left:
            continue
        for right in extract_relation_ids((record.get("fields") or {}).get(relation_field)):
            pairs.add((str(left), right))
    return pairs


def relation_pair_diff(expected: set[tuple[str, str]], actual: set[tuple[str, str]]) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    return expected - actual, actual - expected


def compare_source_ids(source_ids: set[str], target_ids: set[str], relation_ids: set[str]) -> SourceIdValidation:
    return SourceIdValidation(
        missing_source_ids=source_ids - target_ids,
        duplicated_source_ids=set(),
        orphan_relation_ids=relation_ids - target_ids,
    )


def validate_relation_targets(fields: Iterable[dict], expected: dict[str, str]) -> list[str]:
    errors = []
    for field in fields:
        name = field.get("field_name")
        if name not in expected:
            continue
        actual = (field.get("property") or {}).get("table_id")
        if actual != expected[name]:
            errors.append(f"{name}: expected {expected[name]}, got {actual}")
    return errors


def parse_person_value(value: object) -> list[str]:
    """Return writable person IDs without falling back to PII or display names."""
    items = value if isinstance(value, list) else [value]
    result: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        person_id = item.get("id") or item.get("user_id") or item.get("open_id")
        if isinstance(person_id, str) and person_id:
            result.append(person_id)
    return result


def person_audit(records: Iterable[dict], field_name: str) -> dict[str, object]:
    value_types: set[str] = set()
    id_keys: set[str] = set()
    non_empty = parseable = unparseable = 0
    for record in records:
        value = (record.get("fields") or {}).get(field_name)
        if value in (None, "", [], {}):
            continue
        non_empty += 1
        value_types.add(type(value).__name__)
        items = value if isinstance(value, list) else [value]
        for item in items:
            if isinstance(item, dict):
                id_keys.update(key for key in ("id", "user_id", "open_id", "union_id") if item.get(key))
        if parse_person_value(value):
            parseable += 1
        else:
            unparseable += 1
    return {"non_empty": non_empty, "parseable": parseable, "unparseable": unparseable,
            "value_types": sorted(value_types), "id_keys": sorted(id_keys)}


def select_text(value: object) -> str | None:
    """Read a select value for exact matching; never normalize or fuzzy-match it."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and isinstance(value.get("value"), str):
        return value["value"]
    if isinstance(value, list) and len(value) == 1:
        return select_text(value[0])
    return None


def exact_entity_links(question_records: Iterable[dict], entity_ids: dict[str, str], brand_field: str = "品牌标识") -> dict[str, object]:
    expected: dict[str, str] = {}
    unmapped: list[str] = []
    for record in question_records:
        name = select_text((record.get("fields") or {}).get(brand_field))
        if name in entity_ids:
            expected[str(record.get("record_id"))] = entity_ids[name]
        else:
            unmapped.append(str(record.get("record_id")))
    return {"mapping": expected, "expected": len(question_records), "mapped": len(expected), "unmapped": len(unmapped), "unmapped_record_ids": unmapped}


def signal_counts(source_records: Iterable[dict], source_relation_field: str = "来源评估") -> dict[str, int]:
    counts: Counter[str] = Counter()
    for record in source_records:
        for monitor_id in extract_relation_ids((record.get("fields") or {}).get(source_relation_field)):
            counts[monitor_id] += 1
    return dict(counts)


def normalize_number_for_write(value: object) -> int | float | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise ValueError("boolean is not a numeric field value")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite numeric field value")
        return value
    if isinstance(value, str):
        try:
            parsed = float(value.strip())
        except ValueError as exc:
            raise ValueError("invalid numeric string") from exc
        return int(parsed) if parsed.is_integer() else parsed
    raise ValueError("unsupported numeric field value")


def parse_number_value(value: object) -> int | float | None:
    """Parse Feishu numeric readback, which may be returned as a string."""
    return normalize_number_for_write(value)

"""Pure adapters from V2 records and decoded SQLite rows to discovery metrics."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, TypeAlias

from core.discovery_metrics import NormalizedObservation

Origin: TypeAlias = Literal["runtime", "imported"]
V2Format: TypeAlias = Literal["feishu_ids", "wecom_codes"]
SourceKind: TypeAlias = Literal["v2", "sqlite_runtime", "sqlite_imported"]
Pair: TypeAlias = tuple[str, str]
RawScalar: TypeAlias = str | int | float | None

UNKNOWN_VALUE = "unknown"
@dataclass(frozen=True, slots=True)
class ObservationProvenance:
    """Source identifiers and acquisition metadata kept outside the classifier DTO."""

    source_kind: SourceKind
    source: str | None
    source_record_id: str | None
    external_id: str | None
    local_observation_id: str | None
    batch_id: str | None
    job_id: str | None
    collected_at_raw: RawScalar
    is_mock: bool | None


@dataclass(frozen=True, slots=True)
class ObservationAdapterResult:
    observation: NormalizedObservation
    provenance: ObservationProvenance
    issues: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _ParsedRelation:
    values: tuple[str, ...]
    issue: str | None


def _issues(values: Sequence[str] | set[str]) -> tuple[str, ...]:
    return tuple(sorted(set(values)))


def _record_fields(record: object) -> Mapping[str, object] | None:
    if not isinstance(record, Mapping):
        return None
    fields = record.get("fields", {})
    return fields if isinstance(fields, Mapping) else None


def _strict_text(value: object, field: str, issues: set[str]) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        issues.add(f"raw_field_invalid_type:{field}")
        return None
    if not value.strip():
        return None
    return value


def _raw_scalar(value: object, field: str, issues: set[str]) -> RawScalar:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        issues.add(f"raw_field_invalid_type:{field}")
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return value


def _version(value: object, field: str, issues: set[str]) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        issues.add(f"raw_field_invalid_type:{field}")
        return None
    if isinstance(value, int):
        if value < 1:
            issues.add(f"raw_field_invalid_type:{field}")
            return None
        return str(value)
    if isinstance(value, str):
        return value if value.strip() else None
    issues.add(f"raw_field_invalid_type:{field}")
    return None


def _mock(value: object, field: str, issues: set[str]) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if type(value) is int and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        if not value.strip():
            return None
        if value == UNKNOWN_VALUE:
            issues.add("provenance_is_mock_unknown")
            return None
    issues.add("provenance_is_mock_invalid")
    return None


def _field(
    fields: Mapping[str, object],
    aliases: Sequence[str],
    name: str,
    issues: set[str],
    *,
    cell_text: bool = False,
) -> str | None:
    present = [(key, fields[key]) for key in aliases if key in fields]
    if not present:
        return None
    values: list[str | None] = []
    for _, raw in present:
        if cell_text and isinstance(raw, list):
            if not raw:
                values.append(None)
                continue
            if any(not isinstance(item, Mapping) or not isinstance(item.get("text"), str) for item in raw):
                issues.add(f"raw_field_invalid_type:{name}")
                return None
            texts = [item["text"] for item in raw]
            if len(texts) != 1:
                issues.add(f"raw_field_ambiguous:{name}")
                return None
            raw = texts[0]
        value = _strict_text(raw, name, issues)
        values.append(value)
    if any(value != values[0] for value in values[1:]):
        issues.add(f"raw_field_conflict:{name}")
        return None
    return values[0]


def _field_value(
    fields: Mapping[str, object],
    aliases: Sequence[str],
    name: str,
    issues: set[str],
    converter,
) -> object:
    present = [(key, fields[key]) for key in aliases if key in fields]
    if not present:
        return None
    converted: list[object] = []
    for _, raw in present:
        local_issues: set[str] = set()
        converted.append(converter(raw, name, local_issues))
        issues.update(local_issues)
    first = converted[0]
    if any(value != first or type(value) is not type(first) for value in converted[1:]):
        issues.add(f"raw_field_conflict:{name}")
        return None
    return first


def _parse_relation(value: object, prefix: str, source_format: V2Format) -> _ParsedRelation:
    if value is None:
        return _ParsedRelation((), f"{prefix}_relation_missing")
    ids: list[str] = []
    if source_format == "feishu_ids":
        if not isinstance(value, list):
            return _ParsedRelation((), f"{prefix}_relation_invalid")
        for item in value:
            if isinstance(item, str):
                candidate_ids = [item]
            elif isinstance(item, Mapping) and isinstance(item.get("record_ids"), list):
                candidate_ids = item["record_ids"]
            else:
                return _ParsedRelation((), f"{prefix}_relation_invalid")
            if any(not isinstance(record_id, str) or not record_id.strip() for record_id in candidate_ids):
                return _ParsedRelation((), f"{prefix}_relation_invalid")
            ids.extend(candidate_ids)
    else:
        if isinstance(value, str):
            ids = [value] if value.strip() else []
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, str) and item.strip():
                    ids.append(item)
                elif isinstance(item, Mapping) and isinstance(item.get("text"), str) and item["text"].strip():
                    ids.append(item["text"])
                else:
                    return _ParsedRelation((), f"{prefix}_relation_invalid")
        else:
            return _ParsedRelation((), f"{prefix}_relation_invalid")

    if not ids:
        return _ParsedRelation((), f"{prefix}_relation_missing")
    unique = set(ids)
    if len(unique) != len(ids):
        return _ParsedRelation(tuple(ids), f"{prefix}_relation_duplicate")
    if len(unique) > 1:
        return _ParsedRelation(tuple(ids), f"{prefix}_relation_ambiguous")
    return _ParsedRelation(tuple(ids), None)


def _build_record_index(
    records: Sequence[object], kind: str, issues: set[str]
) -> dict[str, list[Mapping[str, object]]]:
    index: dict[str, list[Mapping[str, object]]] = defaultdict(list)
    id_name = f"{kind}_record_id"
    for record in records:
        if not isinstance(record, Mapping):
            issues.add(f"{kind}_record_invalid")
            continue
        record_id = record.get("record_id")
        if not isinstance(record_id, str) or not record_id.strip():
            issues.add(f"{id_name}_missing")
            continue
        index[record_id].append(record)
    for record_id, matches in index.items():
        if len(matches) > 1:
            issues.add(f"{id_name}_duplicate")
    return dict(index)


def _build_pairs(
    entries: Sequence[object], name: str, issues: set[str], *, duplicate_targets: bool
) -> dict[str, str | None]:
    grouped: dict[str, list[str]] = defaultdict(list)
    for index, entry in enumerate(entries):
        if (
            not isinstance(entry, (tuple, list))
            or len(entry) != 2
            or any(not isinstance(part, str) or not part.strip() or part == UNKNOWN_VALUE for part in entry)
        ):
            issues.add(f"{name}_mapping_entry_invalid:{index}")
            continue
        key, target = entry
        grouped[key].append(target)
    mapping: dict[str, str | None] = {}
    for key, targets in grouped.items():
        unique = set(targets)
        if len(targets) > 1:
            issues.add(f"{name}_mapping_duplicate" if len(unique) == 1 else f"{name}_mapping_conflict")
        if duplicate_targets and len(unique) == 1:
            # Distinct business codes resolving to one row are suspicious and stay unresolved.
            mapping[key] = targets[0]
        else:
            mapping[key] = targets[0] if len(unique) == 1 else None
    if duplicate_targets:
        reverse: dict[str, list[str]] = defaultdict(list)
        for key, target in mapping.items():
            if target is not None:
                reverse[target].append(key)
        duplicated = {target for target, keys in reverse.items() if len(keys) > 1}
        for target in duplicated:
            issues.add(f"{name}_mapping_target_duplicate")
            for key in reverse[target]:
                mapping[key] = None
    return mapping


def _canonical_brands(values: Sequence[object], issues: set[str]) -> set[str]:
    valid: set[str] = set()
    for value in values:
        if not isinstance(value, str) or not value.strip() or value == UNKNOWN_VALUE:
            issues.add("canonical_brand_id_invalid")
        elif value in valid:
            issues.add("canonical_brand_id_duplicate")
        else:
            valid.add(value)
    return valid


def _resolve_relation(
    raw_value: object,
    prefix: str,
    source_format: V2Format,
    index: Mapping[str, list[Mapping[str, object]]],
    issues: set[str],
    *,
    code_map: Mapping[str, str | None] | None = None,
) -> Mapping[str, object] | None:
    parsed = _parse_relation(raw_value, prefix, source_format)
    if parsed.issue:
        issues.add(parsed.issue)
        return None
    reference = parsed.values[0]
    if code_map is not None:
        if reference not in code_map or code_map[reference] is None:
            issues.add(f"{prefix}_relation_unresolved_code")
            return None
        reference = code_map[reference]  # type: ignore[assignment]
    matches = index.get(reference, [])
    if not matches:
        issues.add(f"{prefix}_relation_target_missing")
        return None
    if len(matches) > 1:
        issues.add(f"{prefix}_relation_target_duplicate")
        return None
    return matches[0]


def _map_entity_brand(
    record: Mapping[str, object] | None,
    brand_map: Mapping[str, str | None],
    issues: set[str],
) -> str | None:
    if record is None:
        return None
    record_id = record.get("record_id")
    if not isinstance(record_id, str):
        return None
    if record_id not in brand_map or brand_map[record_id] is None:
        issues.add("brand_mapping_missing")
        return None
    return brand_map[record_id]


def _v2_scalar(fields: Mapping[str, object], name: str, aliases: Sequence[str], fmt: V2Format, issues: set[str]) -> str | None:
    return _field(fields, aliases, name, issues, cell_text=fmt == "wecom_codes")


def adapt_v2_observations(
    monitors: Sequence[object],
    questions: Sequence[object],
    entities: Sequence[object],
    *,
    source_format: V2Format,
    wecom_entity_code_mappings: Sequence[object] = (),
    wecom_question_code_mappings: Sequence[object] = (),
    entity_brand_mappings: Sequence[object] = (),
    canonical_brand_ids: Sequence[object] = (),
) -> tuple[ObservationAdapterResult, ...]:
    """Adapt a complete V2 input set without choosing ambiguous relationships."""
    if source_format not in {"feishu_ids", "wecom_codes"}:
        raise ValueError("source_format must be 'feishu_ids' or 'wecom_codes'")
    global_issues: set[str] = set()
    entity_index = _build_record_index(entities, "entity", global_issues)
    question_index = _build_record_index(questions, "question", global_issues)
    monitor_index = _build_record_index(monitors, "monitor", global_issues)
    valid_brands = _canonical_brands(canonical_brand_ids, global_issues)
    brand_map = _build_pairs(entity_brand_mappings, "entity_brand", global_issues, duplicate_targets=False)
    entity_codes = _build_pairs(wecom_entity_code_mappings, "wecom_entity_code", global_issues, duplicate_targets=True)
    question_codes = _build_pairs(wecom_question_code_mappings, "wecom_question_code", global_issues, duplicate_targets=True)
    for source_value, target in tuple(brand_map.items()):
        if target not in valid_brands:
            global_issues.add("canonical_brand_id_unknown")
            brand_map[source_value] = None
    for code, target in tuple(entity_codes.items()):
        if target is not None and not entity_index.get(target):
            global_issues.add("wecom_entity_code_target_missing")
            entity_codes[code] = None
    for code, target in tuple(question_codes.items()):
        if target is not None and not question_index.get(target):
            global_issues.add("wecom_question_code_target_missing")
            question_codes[code] = None

    results: list[ObservationAdapterResult] = []
    for monitor in monitors:
        issues = set(global_issues)
        if not isinstance(monitor, Mapping):
            issues.add("monitor_record_invalid")
            monitor_record: Mapping[str, object] = {}
        else:
            monitor_record = monitor
        fields = _record_fields(monitor_record)
        if fields is None:
            if "fields" in monitor_record:
                issues.add("monitor_fields_invalid")
            fields = {}
        monitor_id = monitor_record.get("record_id")
        if not isinstance(monitor_id, str) or not monitor_id.strip():
            issues.add("monitor_record_id_missing")
            observation_id = None
        else:
            observation_id = monitor_id
            if len(monitor_index.get(monitor_id, [])) > 1:
                issues.add("monitor_record_id_duplicate")

        monitor_brand_record = _resolve_relation(
            fields.get("企业"), "monitor_brand", source_format, entity_index, issues,
            code_map=entity_codes if source_format == "wecom_codes" else None,
        )
        question_record = _resolve_relation(
            fields.get("用户问题"), "monitor_question", source_format, question_index, issues,
            code_map=question_codes if source_format == "wecom_codes" else None,
        )
        question_brand_record = None
        question_fields = _record_fields(question_record) if question_record else None
        if question_record is not None and question_fields is not None:
            question_brand_record = _resolve_relation(
                question_fields.get("企业"), "question_brand", source_format, entity_index, issues,
                code_map=entity_codes if source_format == "wecom_codes" else None,
            )
        elif question_record is not None:
            issues.add("question_fields_invalid" if "fields" in question_record else "question_record_invalid")

        monitor_brand = _map_entity_brand(monitor_brand_record, brand_map, issues)
        question_brand = _map_entity_brand(question_brand_record, brand_map, issues)
        if monitor_brand is not None and question_brand is not None and monitor_brand != question_brand:
            issues.add("brand_mismatch")
            brand_id = None
        else:
            brand_id = monitor_brand

        answer = _v2_scalar(fields, "answer", ("AI回答内容", "answer"), source_format, issues)
        status = _v2_scalar(fields, "status", ("采集状态", "status"), source_format, issues)
        platform = _v2_scalar(fields, "platform", ("AI平台", "platform"), source_format, issues)
        channel = _v2_scalar(fields, "channel", ("采集通道", "channel"), source_format, issues)
        question_id = None
        if question_record is not None:
            question_id = _strict_text(question_record.get("record_id"), "question_id", issues)
        question_type = _v2_scalar(fields, "question_type", ("question_type",), source_format, issues)
        question_version = _version(fields.get("question_version"), "question_version", issues) if "question_version" in fields else None
        geo_core_version = _v2_scalar(fields, "geo_core_version", ("geo_core_version",), source_format, issues)
        exploration_queue_id = _v2_scalar(fields, "exploration_queue_id", ("exploration_queue_id",), source_format, issues)
        exploration_queue_version = _v2_scalar(fields, "exploration_queue_version", ("exploration_queue_version",), source_format, issues)
        alias_version = _v2_scalar(fields, "alias_version", ("alias_version",), source_format, issues)
        fingerprint = _v2_scalar(fields, "effective_config_fingerprint", ("effective_config_fingerprint",), source_format, issues)
        pair_id = _v2_scalar(fields, "pair_id", ("pair_id",), source_format, issues)
        time_value = _raw_scalar(fields.get("监测时间", fields.get("collected_at")), "collected_at_raw", issues)
        business_id = _v2_scalar(fields, "external_id", ("监测编号",), source_format, issues)
        provenance = ObservationProvenance(
            source_kind="v2",
            source="feishu" if source_format == "feishu_ids" else "wecom",
            source_record_id=observation_id,
            external_id=business_id,
            local_observation_id=None,
            batch_id=None,
            job_id=None,
            collected_at_raw=time_value,
            is_mock=None,
        )
        observation = NormalizedObservation(
            observation_id=observation_id,
            brand_id=brand_id,
            question_id=question_id,
            question_version=question_version,
            question_type=question_type,
            status=status,
            answer=answer,
            platform=platform,
            channel=channel,
            geo_core_version=geo_core_version,
            exploration_queue_id=exploration_queue_id,
            exploration_queue_version=exploration_queue_version,
            alias_version=alias_version,
            effective_config_fingerprint=fingerprint,
            pair_id=pair_id,
        )
        results.append(ObservationAdapterResult(observation, provenance, _issues(issues)))
    return tuple(results)


def _raw_business_fields(
    raw_record: object, issues: set[str]
) -> tuple[Mapping[str, object], ...] | None:
    if raw_record is None:
        return None
    if not isinstance(raw_record, Mapping):
        issues.add("raw_record_invalid")
        return None
    containers: list[Mapping[str, object]] = []
    for name in ("fields", "values"):
        if name in raw_record:
            container = raw_record[name]
            if not isinstance(container, Mapping):
                issues.add(f"raw_container_invalid:{name}")
                return None
            containers.append(container)
    if not containers:
        return (
            {key: value for key, value in raw_record.items() if key not in {"record_id", "id"}},
        )
    return tuple(containers)


def _raw_value(
    fields: Sequence[Mapping[str, object]],
    aliases: Sequence[str],
    name: str,
    issues: set[str],
    converter,
) -> object:
    present = [container[key] for container in fields for key in aliases if key in container]
    if not present:
        return None
    converted: list[object] = []
    for raw in present:
        local: set[str] = set()
        converted.append(converter(raw, name, local))
        issues.update(local)
    first = converted[0]
    if any(value != first or type(value) is not type(first) for value in converted[1:]):
        issues.add(f"raw_field_conflict:{name}")
        return None
    return first


def _sqlite_brand(
    raw: object,
    valid_brands: set[str],
    mapping: Mapping[str, str | None],
    issues: set[str],
) -> str | None:
    value = _strict_text(raw, "brand_id", issues)
    if value is None:
        return None
    if value == UNKNOWN_VALUE:
        return UNKNOWN_VALUE
    if value in valid_brands:
        return value
    if value not in mapping or mapping[value] is None:
        issues.add("brand_mapping_unknown")
        return None
    target = mapping[value]
    if target not in valid_brands:
        issues.add("canonical_brand_id_unknown")
        return None
    return target


def _sqlite_question_id(
    raw: object,
    origin: Origin,
    mapping: Mapping[str, str | None],
    issues: set[str],
) -> str | None:
    value = _strict_text(raw, "question_id", issues)
    if value is None or value == UNKNOWN_VALUE:
        return value
    if origin == "runtime":
        return value
    if value not in mapping or mapping[value] is None:
        issues.add("sqlite_question_mapping_missing")
        return None
    return mapping[value]


def adapt_sqlite_observation(
    row: Mapping[str, object],
    *,
    origin: Origin,
    canonical_brand_ids: Sequence[object],
    brand_mappings: Sequence[object] = (),
    question_mappings: Sequence[object] = (),
) -> ObservationAdapterResult:
    """Adapt one already-decoded SQLite row; never opens a database or Store."""
    if origin not in {"runtime", "imported"}:
        raise ValueError("origin must be 'runtime' or 'imported'")
    issues: set[str] = set()
    if not isinstance(row, Mapping):
        issues.add("sqlite_row_invalid")
        row = {}
    valid_brands = _canonical_brands(canonical_brand_ids, issues)
    brand_map = _build_pairs(brand_mappings, "sqlite_brand", issues, duplicate_targets=False)
    question_map = _build_pairs(question_mappings, "sqlite_question", issues, duplicate_targets=True)
    for target in brand_map.values():
        if target is not None and target not in valid_brands:
            issues.add("canonical_brand_id_unknown")
    row_id = _strict_text(row.get("id"), "observation_id", issues)
    source_record_id: str | None = None
    local_id = row_id
    fields: Mapping[str, object] | tuple[Mapping[str, object], ...]
    if origin == "runtime":
        fields = row
        source = _strict_text(row.get("source"), "source", issues)
        external_id = _strict_text(row.get("external_id"), "external_id", issues)
        batch_id = _strict_text(row.get("batch_id"), "batch_id", issues)
        job_id = _strict_text(row.get("job_id"), "job_id", issues)
        collected_at = _raw_scalar(row.get("collected_at"), "collected_at_raw", issues)
        is_mock = _mock(row.get("is_mock"), "is_mock", issues) if "is_mock" in row else None
        if "is_mock" in row and row.get("is_mock") is None:
            is_mock = None
    else:
        source = _strict_text(row.get("source"), "source", issues)
        raw_record = row.get("raw_record")
        raw_fields = _raw_business_fields(raw_record, issues)
        if raw_fields is None:
            if raw_record is None:
                issues.add("raw_record_missing")
            elif not isinstance(raw_record, Mapping):
                issues.add("raw_record_invalid")
            fields = ()
            source_record_id = None
            external_id = None
            batch_id = None
            job_id = None
            collected_at = None
            is_mock = None
        else:
            fields = raw_fields
            raw_outer = raw_record if isinstance(raw_record, Mapping) else {}
            source_record_id = _field(raw_outer, ("record_id", "id"), "source_record_id", issues)
            business_external = _raw_value(raw_fields, ("external_id", "business_external_id", "业务外部编号"), "external_id", issues, _strict_text)
            external_id = business_external if isinstance(business_external, str) else None
            batch_id = _raw_value(raw_fields, ("batch_id",), "batch_id", issues, _strict_text)
            job_id = _raw_value(raw_fields, ("job_id",), "job_id", issues, _strict_text)
            collected_at = _raw_value(raw_fields, ("collected_at", "评估时间", "监测时间"), "collected_at_raw", issues, _raw_scalar)
            if any("is_mock" in container for container in raw_fields):
                is_mock = _raw_value(raw_fields, ("is_mock",), "is_mock", issues, _mock)
            else:
                is_mock = None

    brand_raw = _raw_value(fields, ("brand_id", "品牌标识"), "brand_id", issues, _strict_text) if origin == "imported" else fields.get("brand_id")
    brand_id = _sqlite_brand(brand_raw, valid_brands, brand_map, issues)
    if origin == "imported":
        question_raw = _raw_value(fields, ("question_id", "关联词库", "用户问题"), "question_id", issues, _strict_text)
        status = _raw_value(fields, ("status", "采集状态"), "status", issues, _strict_text)
        answer = _raw_value(fields, ("answer", "AI回答内容"), "answer", issues, _strict_text)
        platform = _raw_value(fields, ("platform", "测试平台", "AI平台"), "platform", issues, _strict_text)
        channel = _raw_value(fields, ("channel", "采集通道"), "channel", issues, _strict_text)
        question_version = _raw_value(fields, ("question_version",), "question_version", issues, _version)
        question_type = _raw_value(fields, ("question_type",), "question_type", issues, _strict_text)
        geo_core_version = _raw_value(fields, ("geo_core_version",), "geo_core_version", issues, _strict_text)
        exploration_queue_id = _raw_value(fields, ("exploration_queue_id",), "exploration_queue_id", issues, _strict_text)
        exploration_queue_version = _raw_value(fields, ("exploration_queue_version",), "exploration_queue_version", issues, _strict_text)
        alias_version = _raw_value(fields, ("alias_version",), "alias_version", issues, _strict_text)
        fingerprint = _raw_value(fields, ("effective_config_fingerprint",), "effective_config_fingerprint", issues, _strict_text)
        pair_id = _raw_value(fields, ("pair_id",), "pair_id", issues, _strict_text)
    else:
        question_raw = fields.get("question_id")
        status = _strict_text(fields.get("status"), "status", issues)
        answer = _strict_text(fields.get("answer"), "answer", issues)
        platform = _strict_text(fields.get("platform"), "platform", issues)
        channel = _strict_text(fields.get("channel"), "channel", issues)
        question_version = _version(fields.get("question_version"), "question_version", issues)
        question_type = _strict_text(fields.get("question_type"), "question_type", issues)
        geo_core_version = _strict_text(fields.get("geo_core_version"), "geo_core_version", issues)
        exploration_queue_id = _strict_text(fields.get("exploration_queue_id"), "exploration_queue_id", issues)
        exploration_queue_version = _strict_text(fields.get("exploration_queue_version"), "exploration_queue_version", issues)
        alias_version = _strict_text(fields.get("alias_version"), "alias_version", issues)
        fingerprint = _strict_text(fields.get("effective_config_fingerprint"), "effective_config_fingerprint", issues)
        pair_id = _strict_text(fields.get("pair_id"), "pair_id", issues)
    question_id = _sqlite_question_id(question_raw, origin, question_map, issues)
    observation = NormalizedObservation(
        observation_id=row_id,
        brand_id=brand_id,
        question_id=question_id,
        question_version=question_version if isinstance(question_version, str) else None,
        question_type=question_type,
        status=status,
        answer=answer,
        platform=platform,
        channel=channel,
        geo_core_version=geo_core_version,
        exploration_queue_id=exploration_queue_id,
        exploration_queue_version=exploration_queue_version,
        alias_version=alias_version,
        effective_config_fingerprint=fingerprint,
        pair_id=pair_id,
    )
    provenance = ObservationProvenance(
        source_kind="sqlite_runtime" if origin == "runtime" else "sqlite_imported",
        source=source,
        source_record_id=source_record_id,
        external_id=external_id,
        local_observation_id=local_id,
        batch_id=batch_id,
        job_id=job_id,
        collected_at_raw=collected_at,
        is_mock=is_mock,
    )
    return ObservationAdapterResult(observation, provenance, _issues(issues))

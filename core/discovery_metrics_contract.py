"""Shared JSON contract serialization for discovery metrics consumers."""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
from datetime import datetime
from typing import Any


NOT_COMPARABLE_REASON_CODES = {
    "alias_set_missing",
    "alias_set_mismatch",
    "alias_version_missing",
    "alias_version_unknown",
    "brand_id_missing",
    "channel_missing",
    "config_fingerprint_invalid",
    "config_fingerprint_missing",
    "config_fingerprint_unknown",
    "effective_config_fingerprint_unknown",
    "geo_core_member_missing",
    "geo_core_version_missing",
    "geo_core_version_mismatch",
    "geo_core_version_unknown",
    "observation_id_conflict",
    "observation_id_missing",
    "platform_missing",
    "question_id_missing",
    "question_platform_not_applicable",
    "question_type_invalid",
    "question_type_missing",
    "question_type_missing_or_invalid",
    "question_type_mismatch",
    "question_type_unknown",
    "question_version_missing",
    "question_version_mismatch",
    "question_version_unknown",
    "source_identity_conflict",
    "source_identity_unknown",
    "sqlite_question_mapping_missing",
}


def json_value(value: Any) -> Any:
    """Convert domain dataclasses and tuples to JSON-compatible values."""
    if is_dataclass(value) and not isinstance(value, type):
        return json_value(asdict(value))
    if isinstance(value, dict):
        return {key: json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [json_value(item) for item in value]
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def empty_metric(name: str, question_types: list[str], status: str) -> dict[str, Any]:
    return {
        "name": name,
        "numerator": 0,
        "denominator": 0,
        "rate": None,
        "status": status,
        "question_types": question_types,
        "exclusions": [],
        "by_question": [],
        "by_platform": [],
        "by_question_type": [],
    }


def empty_baseline_metrics(status: str) -> dict[str, Any]:
    return {
        "combined_fixed_baseline": empty_metric(
            "combined_fixed_baseline",
            ["unprompted_baseline", "branded_baseline"],
            status,
        ),
        "unprompted_natural_discovery": empty_metric(
            "unprompted_natural_discovery", ["unprompted_baseline"], status
        ),
        "branded_baseline": empty_metric(
            "branded_baseline", ["branded_baseline"], status
        ),
    }


def metric_payload(metric: Any) -> dict[str, Any]:
    payload = json_value(metric)
    payload["status"] = "ready" if metric.denominator else "insufficient_data"
    return payload


def cohort_payload(cohort: Any) -> dict[str, Any]:
    return {
        "cohort_id": cohort.cohort_id,
        "brand_id": cohort.brand_id,
        "queue_id": cohort.queue_id,
        "queue_version": cohort.queue_version,
        "platforms": list(cohort.platforms),
        "channel": cohort.channel,
        "effective_config_fingerprint": cohort.effective_config_fingerprint,
        "alias_version": cohort.alias_version,
        "observation_window": json_value(cohort.observation_window),
        "adapter_diagnostics": json_value(cohort.adapter_diagnostics),
        "member_questions": json_value(cohort.member_questions),
        "metrics": {
            "combined_fixed_baseline": metric_payload(cohort.combined_fixed_baseline),
            "unprompted_natural_discovery": metric_payload(
                cohort.unprompted_natural_discovery
            ),
            "branded_baseline": metric_payload(cohort.branded_baseline),
        },
        "independent_by_type": json_value(cohort.independent_by_type),
        "pair_validation": json_value(cohort.pair_validation),
    }


def exploration_cohort_payload(cohort: Any) -> dict[str, Any]:
    payload = cohort_payload(cohort)
    exploration = next(
        (
            item
            for item in cohort.independent_by_type
            if item.question_type == "exploration"
        ),
        None,
    )
    payload.pop("metrics", None)
    payload.pop("pair_validation", None)
    payload["independent_by_type"] = (
        [json_value(exploration)] if exploration is not None else []
    )
    payload["exploration"] = (
        json_value(exploration)
        if exploration is not None
        else {
            "question_type": "exploration",
            "valid": 0,
            "mentioned": 0,
            "rate": None,
            "status": "insufficient_data",
            "exclusions": [],
            "by_question": [],
            "by_platform": [],
        }
    )
    stats = payload["exploration"]
    stats["rate"] = stats["mentioned"] / stats["valid"] if stats["valid"] else None
    stats["status"] = "ready" if stats["valid"] else "insufficient_data"
    return payload


def discovery_response(
    *,
    brand_id: str,
    query: dict[str, Any],
    status: str,
    data_quality: dict[str, Any],
    metrics: dict[str, Any] | None,
    cohorts: list[dict[str, Any]],
    published_scope: dict[str, Any],
    unassigned_exclusions: Any = (),
    unassigned_by_type: Any = (),
    adapter_diagnostics: Any = (),
    source_identity_diagnostics: Any = (),
    out_of_scope_count: int = 0,
    unattributed_count: int = 0,
    identity_conflicts: Any = (),
    exploration: dict[str, Any] | None = None,
) -> dict[str, Any]:
    response = {
        "schema_version": 1,
        "status": status,
        "data_quality": json_value(data_quality),
        "brand_id": brand_id,
        "query": json_value(query),
        "metrics": json_value(metrics),
        "published_scope": json_value(published_scope),
        "cohorts": json_value(cohorts),
        "unassigned_exclusions": json_value(unassigned_exclusions),
        "unassigned_by_type": json_value(unassigned_by_type),
        "adapter_diagnostics": json_value(adapter_diagnostics),
        "source_identity_diagnostics": json_value(source_identity_diagnostics),
        "out_of_scope_count": out_of_scope_count,
        "unattributed_count": unattributed_count,
        "identity_conflicts": json_value(identity_conflicts),
    }
    if exploration is not None:
        response["exploration"] = json_value(exploration)
    return response

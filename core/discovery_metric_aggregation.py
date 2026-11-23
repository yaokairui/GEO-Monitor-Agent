"""Deterministic, in-memory aggregation for versioned discovery metrics."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone

from core.discovery_brand_matching import BrandAliasSet, matches_brand_mention
from core.discovery_metrics import (
    BRANDED_BASELINE,
    BRANDED_CONTROL,
    EXPLORATION,
    QUESTION_TYPES,
    UNPROMPTED_BASELINE,
    NormalizedObservation,
    ObservationClassification,
    PairMember,
    PairValidationResult,
    classify_observation,
    validate_control_pairs,
)
from core.discovery_metrics_adapters import ObservationAdapterResult
from core.discovery_metrics_registry import (
    DiscoveryMetricsRegistry,
    DiscoveryMetricsRegistryError,
)

_FIXED_TYPES = frozenset({UNPROMPTED_BASELINE, BRANDED_BASELINE, BRANDED_CONTROL})
_BASELINE_TYPES = frozenset({UNPROMPTED_BASELINE, BRANDED_BASELINE})
_METRIC_COMBINED = "combined_fixed_baseline"
_METRIC_NATURAL = "unprompted_natural_discovery"
_METRIC_BRANDED = "branded_baseline"
_UTC = timezone.utc  # noqa: UP017 - keep support for Python 3.10.


@dataclass(frozen=True, slots=True)
class FixedQuestionSet:
    """Published, brand-scoped immutable geo-core member snapshot."""

    brand_id: str
    version: str
    members: tuple[PairMember, ...]

    def __post_init__(self) -> None:
        _require_text(self.brand_id, "brand_id")
        _require_text(self.version, "version")
        members = tuple(self.members)
        if not members:
            raise ValueError("fixed question set must contain members")
        if any(not isinstance(member, PairMember) for member in members):
            raise TypeError("fixed question set members must be PairMember values")
        if any(member.question_type not in _FIXED_TYPES for member in members):
            raise ValueError("fixed question set contains a non-fixed question type")
        if any(
            member.brand_id != self.brand_id
            or member.geo_core_version != self.version
            or not _is_known(member.question_id)
            or not _is_known(member.question_version)
            for member in members
        ):
            raise ValueError(
                "fixed question set members must have matching brand/version and stable question ID/version"
            )
        object.__setattr__(self, "members", members)


@dataclass(frozen=True, slots=True)
class ExplorationQueue:
    """Published exploration queue; its version is independent of geo-core."""

    brand_id: str
    queue_id: str
    version: str
    members: tuple[PairMember, ...]

    def __post_init__(self) -> None:
        _require_text(self.brand_id, "brand_id")
        _require_text(self.queue_id, "queue_id")
        _require_text(self.version, "version")
        members = tuple(self.members)
        if not members:
            raise ValueError("exploration queue must contain members")
        if any(not isinstance(member, PairMember) for member in members):
            raise TypeError("exploration queue members must be PairMember values")
        if any(member.question_type != EXPLORATION for member in members):
            raise ValueError("exploration queue contains a non-exploration member")
        if any(
            member.geo_core_version is not None or member.pair_id is not None
            for member in members
        ):
            raise ValueError(
                "exploration queue members must be independent of geo-core and pairs"
            )
        if any(
            member.brand_id != self.brand_id
            or not _is_known(member.question_id)
            or not _is_known(member.question_version)
            for member in members
        ):
            raise ValueError(
                "exploration queue members must have matching brand and stable question ID/version"
            )
        object.__setattr__(self, "members", members)


@dataclass(frozen=True, slots=True)
class DiscoveryQuery:
    """Optional reporting window and explicit cross-platform selection."""

    start_at: datetime | None = None
    end_at: datetime | None = None
    platforms: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        for value, name in ((self.start_at, "start_at"), (self.end_at, "end_at")):
            if value is not None and (
                not isinstance(value, datetime) or value.tzinfo is None
            ):
                raise ValueError(f"{name} must be a timezone-aware datetime")
        if self.start_at and self.end_at and self.start_at >= self.end_at:
            raise ValueError("start_at must be earlier than end_at")
        if self.platforms is not None:
            if any(
                not isinstance(item, str) or not item.strip() for item in self.platforms
            ):
                raise ValueError("platforms must be a non-empty set of names")
            platforms = tuple(sorted(set(self.platforms)))
            if not platforms:
                raise ValueError("platforms must be a non-empty set of names")
            object.__setattr__(self, "platforms", platforms)


@dataclass(frozen=True, slots=True)
class Breakdown:
    key: str
    denominator: int
    numerator: int
    exclusions: tuple[tuple[str, int], ...]


@dataclass(frozen=True, slots=True)
class RateMetric:
    name: str
    numerator: int
    denominator: int
    rate: float | None
    question_types: tuple[str, ...]
    exclusions: tuple[tuple[str, int], ...]
    by_question: tuple[Breakdown, ...]
    by_platform: tuple[Breakdown, ...]
    by_question_type: tuple[Breakdown, ...]


@dataclass(frozen=True, slots=True)
class TypeStats:
    question_type: str
    valid: int
    mentioned: int
    exclusions: tuple[tuple[str, int], ...]
    by_question: tuple[Breakdown, ...] = ()
    by_platform: tuple[Breakdown, ...] = ()


@dataclass(frozen=True, slots=True)
class CohortReport:
    cohort_id: str
    brand_id: str
    queue_id: str
    queue_version: str
    platforms: tuple[str, ...]
    channel: str
    effective_config_fingerprint: str
    alias_version: str
    observation_window: tuple[datetime | None, datetime | None]
    adapter_diagnostics: tuple[tuple[str, int], ...]
    member_questions: tuple[tuple[str, str, str, str], ...]
    combined_fixed_baseline: RateMetric
    unprompted_natural_discovery: RateMetric
    branded_baseline: RateMetric
    independent_by_type: tuple[TypeStats, ...]
    pair_validation: PairValidationResult | None


@dataclass(frozen=True, slots=True)
class DiscoveryAggregation:
    cohorts: tuple[CohortReport, ...]
    unassigned_exclusions: tuple[tuple[str, int], ...]
    unassigned_by_type: tuple[TypeStats, ...]


def compare_discovery_aggregations(
    before: DiscoveryAggregation,
    after: DiscoveryAggregation,
    *,
    before_positions: dict[tuple[str, str, str, str, int], tuple[str, str, str]] | None = None,
    after_positions: dict[tuple[str, str, str, str, int], tuple[str, str, str]] | None = None,
) -> dict[str, object]:
    """Compare descriptive rates only when both windows contain the same cohorts.

    Rates are recomputed from summed numerators and denominators. This keeps a
    small cohort from receiving the same weight as a large one.
    """
    before_by_id = {
        cohort.cohort_id: cohort
        for cohort in before.cohorts
        if cohort.queue_id == "geo-core"
    }
    after_by_id = {
        cohort.cohort_id: cohort
        for cohort in after.cohorts
        if cohort.queue_id == "geo-core"
    }
    before_fixed_count = sum(cohort.queue_id == "geo-core" for cohort in before.cohorts)
    after_fixed_count = sum(cohort.queue_id == "geo-core" for cohort in after.cohorts)
    if len(before_by_id) != before_fixed_count or len(after_by_id) != after_fixed_count:
        return {"status": "not_comparable", "reason_codes": ["duplicate_cohort_id"]}
    if not before_by_id or not after_by_id:
        return {"status": "not_comparable", "reason_codes": ["geo_core_cohort_missing"]}
    if before_by_id.keys() != after_by_id.keys():
        return {"status": "not_comparable", "reason_codes": ["cohort_set_mismatch"]}
    if (before_positions is None) != (after_positions is None):
        return {
            "status": "not_comparable",
            "reason_codes": ["position_identity_missing"],
        }
    if before_positions is not None and before_positions != after_positions:
        return {
            "status": "not_comparable",
            "reason_codes": ["position_configuration_mismatch"],
        }

    metric_names = (
        "combined_fixed_baseline",
        "unprompted_natural_discovery",
        "branded_baseline",
    )

    def merge_breakdowns(rows):
        values: dict[str, dict[str, object]] = {}
        for row in rows:
            bucket = values.setdefault(
                row.key,
                {"key": row.key, "numerator": 0, "denominator": 0, "exclusions": {}},
            )
            bucket["numerator"] += row.numerator
            bucket["denominator"] += row.denominator
            exclusions = bucket["exclusions"]
            for reason, count in row.exclusions:
                exclusions[reason] = exclusions.get(reason, 0) + count
        return [
            {
                **item,
                "exclusions": [
                    {"reason": reason, "count": count}
                    for reason, count in sorted(item["exclusions"].items())
                ],
            }
            for _, item in sorted(values.items())
        ]

    def summarize(metrics):
        numerator = sum(metric.numerator for metric in metrics)
        denominator = sum(metric.denominator for metric in metrics)

        exclusions: Counter[str] = Counter()
        for metric in metrics:
            exclusions.update(dict(metric.exclusions))
        return {
            "numerator": numerator,
            "denominator": denominator,
            "rate": numerator / denominator if denominator else None,
            "exclusions": [
                {"reason": reason, "count": count}
                for reason, count in sorted(exclusions.items())
            ],
            "by_question": merge_breakdowns(
                row for metric in metrics for row in metric.by_question
            ),
            "by_platform": merge_breakdowns(
                row for metric in metrics for row in metric.by_platform
            ),
            "by_question_type": merge_breakdowns(
                row for metric in metrics for row in metric.by_question_type
            ),
        }

    comparison_question_types = (
        UNPROMPTED_BASELINE,
        BRANDED_BASELINE,
        BRANDED_CONTROL,
    )

    def summarize_type_stats(stats):
        stats = tuple(stats)
        numerator = sum(item.mentioned for item in stats)
        denominator = sum(item.valid for item in stats)
        exclusions: Counter[str] = Counter()
        for item in stats:
            exclusions.update(dict(item.exclusions))
        return {
            "numerator": numerator,
            "denominator": denominator,
            "rate": numerator / denominator if denominator else None,
            "exclusions": [
                {"reason": reason, "count": count}
                for reason, count in sorted(exclusions.items())
            ],
            "by_question": merge_breakdowns(
                row for item in stats for row in item.by_question
            ),
            "by_platform": merge_breakdowns(
                row for item in stats for row in item.by_platform
            ),
        }

    def serialize_pair_validation(result):
        if result is None:
            return None

        def serialize_identity(identity):
            brand_id, version, question_id, question_version, question_type = identity
            return {
                "brand_id": brand_id,
                "geo_core_version": version,
                "question_id": question_id,
                "question_version": question_version,
                "question_type": question_type,
            }

        return {
            "valid_pair_count": len(result.valid_pairs),
            "valid_pairs": [
                {
                    "pair_id": pair.pair_id,
                    "baseline_question_id": pair.baseline_member.question_id,
                    "baseline_question_version": pair.baseline_member.question_version,
                    "control_question_id": pair.control_member.question_id,
                    "control_question_version": pair.control_member.question_version,
                }
                for pair in result.valid_pairs
            ],
            "pair_issues": [
                {
                    "pair_id": issue.pair_id,
                    "reasons": list(issue.reasons),
                    "member_identities": [
                        serialize_identity(identity)
                        for identity in issue.member_identities
                    ],
                }
                for issue in result.pair_issues
            ],
            "member_issues": [
                {
                    "pair_id": issue.pair_id,
                    "member_identity": serialize_identity(issue.member_identity),
                    "reasons": list(issue.reasons),
                    "related_pair_ids": list(issue.related_pair_ids),
                    "occurrences": issue.occurrences,
                }
                for issue in result.member_issues
            ],
        }

    def summarize_types(cohorts):
        return {
            question_type: summarize_type_stats(
                stats
                for cohort in cohorts
                for stats in cohort.independent_by_type
                if stats.question_type == question_type
            )
            for question_type in comparison_question_types
        }

    results: dict[str, object] = {}
    for name in metric_names:
        before_metrics = [getattr(item, name) for item in before_by_id.values()]
        after_metrics = [getattr(after_by_id[key], name) for key in before_by_id]
        before_summary = summarize(before_metrics)
        after_summary = summarize(after_metrics)
        before_rate = before_summary["rate"]
        after_rate = after_summary["rate"]
        results[name] = {
            "before": before_summary,
            "after": after_summary,
            "delta_percentage_points": (
                (after_rate - before_rate) * 100
                if before_rate is not None and after_rate is not None
                else None
            ),
            "status": (
                "ready"
                if before_rate is not None and after_rate is not None
                else "insufficient_data"
            ),
        }
    return {
        "status": (
            "ready"
            if any(
                item["status"] == "ready"
                for item in results.values()
            )
            else "insufficient_data"
        ),
        "reason_codes": [],
        "cohort_ids": sorted(before_by_id),
        "independent_by_type": {
            question_type: {
                "before": summarize_type_stats(
                    stats
                    for cohort in before_by_id.values()
                    for stats in cohort.independent_by_type
                    if stats.question_type == question_type
                ),
                "after": summarize_type_stats(
                    stats
                    for cohort in after_by_id.values()
                    for stats in cohort.independent_by_type
                    if stats.question_type == question_type
                ),
            }
            for question_type in comparison_question_types
        },
        "cohorts": [
            {
                "cohort_id": cohort_id,
                "before": {
                    name: summarize([getattr(before_by_id[cohort_id], name)])
                    for name in metric_names
                } | {
                    "independent_by_type": summarize_types(
                        [before_by_id[cohort_id]]
                    ),
                    "pair_validation": serialize_pair_validation(
                        before_by_id[cohort_id].pair_validation
                    ),
                },
                "after": {
                    name: summarize([getattr(after_by_id[cohort_id], name)])
                    for name in metric_names
                } | {
                    "independent_by_type": summarize_types(
                        [after_by_id[cohort_id]]
                    ),
                    "pair_validation": serialize_pair_validation(
                        after_by_id[cohort_id].pair_validation
                    ),
                },
            }
            for cohort_id in sorted(before_by_id)
        ],
        "metrics": results,
    }


@dataclass(frozen=True, slots=True)
class RegisteredDiscoveryMetricsInputs:
    fixed_question_set: FixedQuestionSet | None
    fixed_question_sets: tuple[FixedQuestionSet, ...]
    exploration_queues: tuple[ExplorationQueue, ...]
    aliases: dict[tuple[str, str], BrandAliasSet]


@dataclass(slots=True)
class _Bucket:
    valid: int = 0
    mentioned: int = 0
    exclusions: Counter[str] = field(default_factory=Counter)
    by_question: dict[str, _CountBucket] = field(default_factory=dict)
    by_platform: dict[str, _CountBucket] = field(default_factory=dict)
    by_type: dict[str, _CountBucket] = field(default_factory=dict)

    def add_valid(self, observation: NormalizedObservation, mention: bool) -> None:
        self.valid += 1
        self.mentioned += int(mention)
        _breakdown_bucket(
            self.by_question, observation.question_id or "unknown"
        ).add_total(mention)
        _breakdown_bucket(
            self.by_platform, observation.platform or "unknown"
        ).add_total(mention)
        _breakdown_bucket(
            self.by_type, observation.question_type or "unknown"
        ).add_total(mention)

    def add_exclusions(
        self, observation: NormalizedObservation, reasons: Iterable[str]
    ) -> None:
        for reason in reasons:
            self.exclusions[reason] += 1
            _breakdown_bucket(
                self.by_question, observation.question_id or "unknown"
            ).exclusions[reason] += 1
            _breakdown_bucket(
                self.by_platform, observation.platform or "unknown"
            ).exclusions[reason] += 1
            _breakdown_bucket(
                self.by_type, observation.question_type or "unknown"
            ).exclusions[reason] += 1


@dataclass(slots=True)
class _CountBucket:
    valid: int = 0
    mentioned: int = 0
    exclusions: Counter[str] = field(default_factory=Counter)

    def add_total(self, mention: bool) -> None:
        self.valid += 1
        self.mentioned += int(mention)


@dataclass(slots=True)
class _Cohort:
    brand_id: str
    queue_id: str
    queue_version: str
    platforms: tuple[str, ...]
    channel: str
    fingerprint: str
    alias_version: str
    member_scope_digest: str
    observation_window: tuple[datetime | None, datetime | None]
    adapter_diagnostics: Counter[str]
    members: tuple[tuple[str, str, str, str], ...]
    pair_validation: PairValidationResult | None
    metrics: dict[str, _Bucket] = field(
        default_factory=lambda: {
            name: _Bucket()
            for name in (_METRIC_COMBINED, _METRIC_NATURAL, _METRIC_BRANDED)
        }
    )
    types: dict[str, _Bucket] = field(
        default_factory=lambda: {name: _Bucket() for name in sorted(QUESTION_TYPES)}
    )


def _require_text(value: str, name: str) -> None:
    if not isinstance(value, str) or not value.strip() or value.strip() == "unknown":
        raise ValueError(f"{name} must be a known non-empty string")


def _is_known(value: str | None) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value != "unknown"


def _breakdown_bucket(target: dict[str, _CountBucket], key: str) -> _CountBucket:
    if key not in target:
        target[key] = _CountBucket()
    return target[key]


def _member_matches(
    observation: NormalizedObservation, members: tuple[PairMember, ...]
) -> bool:
    return any(
        observation.brand_id == member.brand_id
        and observation.question_id == member.question_id
        and observation.question_version == member.question_version
        and observation.question_type == member.question_type
        for member in members
    )


def _member_platform_applicable(
    observation: NormalizedObservation, members: tuple[PairMember, ...]
) -> bool:
    return any(
        observation.brand_id == member.brand_id
        and observation.question_id == member.question_id
        and observation.question_version == member.question_version
        and observation.question_type == member.question_type
        and observation.platform in member.applicable_platforms
        for member in members
    )


def _parse_collected_at(value: object) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
            parsed = datetime.fromisoformat(normalized)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(_UTC)


def _window_reason(item: ObservationAdapterResult, query: DiscoveryQuery) -> str | None:
    if query.start_at is None and query.end_at is None:
        return None
    collected = _parse_collected_at(item.provenance.collected_at_raw)
    if collected is None:
        return "collected_at_missing_or_invalid"
    if query.start_at and collected < query.start_at.astimezone(_UTC):
        return "outside_observation_window"
    if query.end_at and collected >= query.end_at.astimezone(_UTC):
        return "outside_observation_window"
    return None


def _metric_result(
    name: str, bucket: _Bucket, question_types: tuple[str, ...]
) -> RateMetric:
    rate = bucket.mentioned / bucket.valid if bucket.valid else None
    return RateMetric(
        name=name,
        numerator=bucket.mentioned,
        denominator=bucket.valid,
        rate=rate,
        question_types=question_types,
        exclusions=tuple(sorted(bucket.exclusions.items())),
        by_question=_freeze_breakdowns(bucket.by_question),
        by_platform=_freeze_breakdowns(bucket.by_platform),
        by_question_type=_freeze_breakdowns(bucket.by_type),
    )


def _freeze_breakdowns(buckets: dict[str, _CountBucket]) -> tuple[Breakdown, ...]:
    return tuple(
        Breakdown(
            key=key,
            denominator=bucket.valid,
            numerator=bucket.mentioned,
            exclusions=tuple(sorted(bucket.exclusions.items())),
        )
        for key, bucket in sorted(buckets.items())
    )


def _replay_signature(item: ObservationAdapterResult) -> tuple[object, ...]:
    """Provenance batch/source may vary across imports of the same observation."""
    return (item.observation, item.issues, item.provenance.collected_at_raw)


def _observation_identity(
    item: ObservationAdapterResult,
) -> tuple[str, str | None, str]:
    """IDs from V2 and SQLite live in separate source namespaces."""
    return (
        item.provenance.source_kind,
        item.provenance.source,
        item.observation.observation_id or "",
    )


def aggregate_discovery_metrics(
    *,
    observations: Iterable[ObservationAdapterResult],
    fixed_question_sets: Iterable[FixedQuestionSet],
    aliases: dict[tuple[str, str], BrandAliasSet],
    exploration_queues: Iterable[ExplorationQueue] = (),
    query: DiscoveryQuery | None = None,
) -> DiscoveryAggregation:
    """Aggregate compatible observations without mutating input records.

    When ``query.platforms`` is omitted, platforms remain separate cohorts.
    Supplying a platform set explicitly allows a weighted cross-platform cohort;
    platform-level breakdowns are retained in every metric.
    """
    query = query or DiscoveryQuery()
    fixed_sets = tuple(fixed_question_sets)
    queues = tuple(exploration_queues)
    # Collapse exact replays, and quarantine every conflicting payload for an ID.
    by_id: dict[tuple[str, str | None, str], list[ObservationAdapterResult]] = (
        defaultdict(list)
    )
    unassigned: Counter[str] = Counter()
    unassigned_types: dict[str, Counter[str]] = defaultdict(Counter)

    def add_unassigned(question_type: str | None, reasons: Iterable[str]) -> None:
        normalized_type = (
            question_type if question_type in QUESTION_TYPES else "unknown"
        )
        for reason in set(reasons):
            unassigned[reason] += 1
            unassigned_types[normalized_type][reason] += 1

    for item in observations:
        observation_id = item.observation.observation_id
        if not observation_id:
            classification = classify_observation(item.observation)
            add_unassigned(
                item.observation.question_type,
                (
                    "observation_id_missing",
                    *classification.general_exclusion_reasons,
                    *_eligibility_reasons_for_type(item.observation, classification),
                ),
            )
            continue
        by_id[_observation_identity(item)].append(item)

    deduplicated: list[ObservationAdapterResult] = []
    for _identity, records in sorted(
        by_id.items(),
        key=lambda entry: (
            entry[0][0],
            entry[0][1] is not None,
            entry[0][1] or "",
            entry[0][2],
        ),
    ):
        signatures = {_replay_signature(record) for record in records}
        if len(signatures) > 1:
            add_unassigned("unknown", ("observation_id_conflict",))
            continue
        deduplicated.append(
            min(
                records,
                key=lambda item: (
                    item.provenance.source_kind,
                    item.provenance.source or "",
                    item.provenance.batch_id or "",
                    item.provenance.source_record_id or "",
                ),
            )
        )

    cohorts: dict[tuple[object, ...], _Cohort] = {}
    pair_validation_by_version = {
        (question_set.brand_id, question_set.version): validate_control_pairs(
            question_set.members
        )
        for question_set in fixed_sets
    }

    for item in deduplicated:
        observation = item.observation
        classification = classify_observation(observation)
        question_type = observation.question_type

        queue_id: str | None = None
        queue_version: str | None = None
        members: tuple[PairMember, ...] = ()
        scope_status = None
        scope_reasons: tuple[str, ...] = ()
        pair_validation: PairValidationResult | None = None

        if question_type in _FIXED_TYPES:
            if not fixed_sets:
                add_unassigned(
                    question_type,
                    (
                        "geo_core_not_published",
                        *classification.general_exclusion_reasons,
                        *classification.baseline_metric.reasons,
                    ),
                )
                continue
            if (
                observation.geo_core_version is None
                or not observation.geo_core_version.strip()
            ):
                add_unassigned(
                    question_type,
                    (
                        "geo_core_version_missing",
                        *classification.general_exclusion_reasons,
                        *classification.baseline_metric.reasons,
                    ),
                )
                continue
            if observation.geo_core_version == "unknown":
                add_unassigned(
                    question_type,
                    (
                        "geo_core_version_unknown",
                        *classification.general_exclusion_reasons,
                        *classification.baseline_metric.reasons,
                    ),
                )
                continue
            matching_sets = tuple(
                question_set
                for question_set in fixed_sets
                if question_set.brand_id == observation.brand_id
                and question_set.version == observation.geo_core_version
            )
            if len(matching_sets) != 1:
                add_unassigned(
                    question_type,
                    (
                        "geo_core_version_mismatch",
                        *classification.general_exclusion_reasons,
                        *classification.baseline_metric.reasons,
                    ),
                )
                continue
            fixed_question_set = matching_sets[0]
            queue_id = "geo-core"
            queue_version = fixed_question_set.version
            members = fixed_question_set.members
            pair_validation = pair_validation_by_version[
                (fixed_question_set.brand_id, fixed_question_set.version)
            ]
            if observation.brand_id != fixed_question_set.brand_id:
                scope_reasons = ("geo_core_brand_mismatch",)
            elif not _member_matches(observation, members):
                same_question = [
                    m for m in members if m.question_id == observation.question_id
                ]
                if same_question and all(
                    m.question_version != observation.question_version
                    for m in same_question
                ):
                    scope_reasons = ("question_version_mismatch",)
                elif same_question:
                    scope_reasons = ("question_type_mismatch",)
                else:
                    scope_reasons = ("geo_core_member_missing",)
            elif not _member_platform_applicable(observation, members):
                scope_reasons = ("question_platform_not_applicable",)
            elif question_type == BRANDED_CONTROL:
                scope_status = classification.control_independent
            else:
                scope_status = classification.baseline_metric
        elif question_type == EXPLORATION:
            candidates = [
                queue
                for queue in queues
                if queue.brand_id == observation.brand_id
                and queue.queue_id == observation.exploration_queue_id
                and queue.version == observation.exploration_queue_version
            ]
            if len(candidates) != 1:
                add_unassigned(
                    question_type,
                    (
                        "exploration_queue_missing_or_ambiguous",
                        *classification.general_exclusion_reasons,
                        *classification.exploration_independent.reasons,
                    ),
                )
                continue
            queue = candidates[0]
            queue_id = queue.queue_id
            queue_version = queue.version
            members = queue.members
            if not _member_matches(observation, members):
                same_question = [
                    m for m in members if m.question_id == observation.question_id
                ]
                if same_question and all(
                    m.question_version != observation.question_version
                    for m in same_question
                ):
                    scope_reasons = ("question_version_mismatch",)
                elif same_question:
                    scope_reasons = ("question_type_mismatch",)
                else:
                    scope_reasons = ("exploration_member_missing",)
            elif not _member_platform_applicable(observation, members):
                scope_reasons = ("question_platform_not_applicable",)
            else:
                scope_status = classification.exploration_independent
        else:
            add_unassigned(
                question_type,
                (
                    "question_type_missing_or_invalid",
                    *classification.general_exclusion_reasons,
                    *classification.baseline_metric.reasons,
                    *classification.control_independent.reasons,
                    *classification.exploration_independent.reasons,
                ),
            )
            continue

        # A fixed queue is an explicit brand-scoped manifest; other brands never leak in.
        if queue_id is None or queue_version is None:
            add_unassigned(question_type, ("queue_metadata_missing",))
            continue

        if query.platforms is not None and observation.platform not in query.platforms:
            if (
                observation.platform is None
                or not observation.platform.strip()
                or observation.platform == "unknown"
            ):
                add_unassigned(question_type, classification.general_exclusion_reasons)
            else:
                add_unassigned(question_type, ("platform_outside_requested_set",))
            continue
        window_reason = _window_reason(item, query)
        if window_reason == "outside_observation_window":
            continue

        key_alias = (
            observation.brand_id or "unknown",
            observation.alias_version or "unknown",
        )
        alias_set = aliases.get(key_alias)
        base_reasons = set(classification.general_exclusion_reasons)
        base_reasons.update(scope_reasons)
        if item.provenance.is_mock is True:
            base_reasons.add("observation_mock")
        if window_reason:
            base_reasons.add(window_reason)
        if scope_status is not None and scope_status.status != "eligible":
            base_reasons.update(scope_status.reasons)
        if alias_set is None:
            base_reasons.add("alias_set_missing")
        elif (
            alias_set.brand_id != observation.brand_id
            or alias_set.version != observation.alias_version
        ):
            base_reasons.add("alias_set_mismatch")

        mention = False
        if not base_reasons and alias_set is not None:
            mention = matches_brand_mention(
                classification.answer_body,
                alias_set,
                brand_id=observation.brand_id or "",
                alias_version=observation.alias_version or "",
            )

        platform_key = observation.platform or "unknown"
        platforms = query.platforms if query.platforms is not None else (platform_key,)
        member_scope = tuple(
            sorted(
                (
                    member.question_id,
                    member.question_version,
                    member.question_type,
                    member.scenario,
                    tuple(sorted(member.applicable_platforms)),
                    member.pair_id,
                )
                for member in members
            )
        )
        member_scope_digest = hashlib.sha256(
            json.dumps(member_scope, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
        ).hexdigest()
        cohort_key = (
            observation.brand_id,
            queue_id,
            queue_version,
            platforms,
            observation.channel or "unknown",
            observation.effective_config_fingerprint or "unknown",
            observation.alias_version or "unknown",
            member_scope_digest,
        )
        cohort = cohorts.get(cohort_key)
        if cohort is None:
            cohort = _Cohort(
                brand_id=observation.brand_id or "unknown",
                queue_id=queue_id,
                queue_version=queue_version,
                platforms=platforms,
                channel=observation.channel or "unknown",
                fingerprint=observation.effective_config_fingerprint or "unknown",
                alias_version=observation.alias_version or "unknown",
                member_scope_digest=member_scope_digest,
                observation_window=(query.start_at, query.end_at),
                adapter_diagnostics=Counter(),
                members=tuple(
                    sorted(
                        {
                            (
                                m.question_id or "",
                                m.question_version or "",
                                m.question_type or "",
                                m.pair_id or "",
                            )
                            for m in members
                        }
                    )
                ),
                pair_validation=pair_validation,
            )
            if query.platforms is not None:
                for bucket in (*cohort.metrics.values(), *cohort.types.values()):
                    for platform in query.platforms:
                        bucket.by_platform[platform] = _CountBucket()
            cohorts[cohort_key] = cohort
        # Keep adapter warnings visible without letting pair-only/optional-field
        # warnings disqualify a sample whose required normalized evidence is valid.
        cohort.adapter_diagnostics.update(item.issues)

        applicable_metrics = _applicable_metrics(question_type)
        for metric_name in applicable_metrics:
            bucket = cohort.metrics[metric_name]
            if base_reasons:
                bucket.add_exclusions(observation, sorted(base_reasons))
            else:
                bucket.add_valid(observation, mention)
        type_bucket = cohort.types[question_type]
        if base_reasons:
            type_bucket.add_exclusions(observation, base_reasons)
        else:
            type_bucket.add_valid(observation, mention)

    reports = tuple(
        _freeze_cohort(cohort)
        for _, cohort in sorted(
            cohorts.items(), key=lambda pair: tuple(str(part) for part in pair[0])
        )
    )
    return DiscoveryAggregation(
        cohorts=reports,
        unassigned_exclusions=tuple(sorted(unassigned.items())),
        unassigned_by_type=tuple(
            TypeStats(
                question_type=question_type,
                valid=0,
                mentioned=0,
                exclusions=tuple(sorted(reasons.items())),
            )
            for question_type, reasons in sorted(unassigned_types.items())
        ),
    )


def _applicable_metrics(question_type: str) -> tuple[str, ...]:
    if question_type == UNPROMPTED_BASELINE:
        return (_METRIC_COMBINED, _METRIC_NATURAL)
    if question_type == BRANDED_BASELINE:
        return (_METRIC_COMBINED, _METRIC_BRANDED)
    return ()


def _eligibility_reasons_for_type(
    observation: NormalizedObservation,
    classification: ObservationClassification,
) -> tuple[str, ...]:
    if observation.question_type in _BASELINE_TYPES:
        return classification.baseline_metric.reasons
    if observation.question_type == BRANDED_CONTROL:
        return classification.control_independent.reasons
    if observation.question_type == EXPLORATION:
        return classification.exploration_independent.reasons
    return tuple(
        sorted(
            set(classification.baseline_metric.reasons)
            | set(classification.control_independent.reasons)
            | set(classification.exploration_independent.reasons)
        )
    )


def _freeze_cohort(cohort: _Cohort) -> CohortReport:
    cohort_id = "|".join(
        (
            cohort.brand_id,
            cohort.queue_id,
            cohort.queue_version,
            ",".join(cohort.platforms),
            cohort.channel,
            cohort.fingerprint,
            cohort.alias_version,
            cohort.member_scope_digest,
        )
    )
    return CohortReport(
        cohort_id=cohort_id,
        brand_id=cohort.brand_id,
        queue_id=cohort.queue_id,
        queue_version=cohort.queue_version,
        platforms=cohort.platforms,
        channel=cohort.channel,
        effective_config_fingerprint=cohort.fingerprint,
        alias_version=cohort.alias_version,
        observation_window=cohort.observation_window,
        adapter_diagnostics=tuple(sorted(cohort.adapter_diagnostics.items())),
        member_questions=cohort.members,
        combined_fixed_baseline=_metric_result(
            _METRIC_COMBINED,
            cohort.metrics[_METRIC_COMBINED],
            (UNPROMPTED_BASELINE, BRANDED_BASELINE),
        ),
        unprompted_natural_discovery=_metric_result(
            _METRIC_NATURAL,
            cohort.metrics[_METRIC_NATURAL],
            (UNPROMPTED_BASELINE,),
        ),
        branded_baseline=_metric_result(
            _METRIC_BRANDED,
            cohort.metrics[_METRIC_BRANDED],
            (BRANDED_BASELINE,),
        ),
        independent_by_type=tuple(
            TypeStats(
                question_type=question_type,
                valid=cohort.types[question_type].valid,
                mentioned=cohort.types[question_type].mentioned,
                exclusions=tuple(
                    sorted(cohort.types[question_type].exclusions.items())
                ),
                by_question=_freeze_breakdowns(cohort.types[question_type].by_question),
                by_platform=_freeze_breakdowns(cohort.types[question_type].by_platform),
            )
            for question_type in sorted(QUESTION_TYPES)
        ),
        pair_validation=cohort.pair_validation,
    )


def discovery_metrics_inputs_from_registry(
    registry: DiscoveryMetricsRegistry, *, brand_id: str
) -> RegisteredDiscoveryMetricsInputs:
    """Map validated immutable registry releases to domain metric inputs."""
    brand = next((item for item in registry.brands if item.brand_id == brand_id), None)
    if brand is None:
        raise ValueError(f"unknown discovery metrics brand: {brand_id}")

    geo_pointer = brand.active_geo_core_version
    fixed_question_sets: list[FixedQuestionSet] = []
    for geo_version in registry.release_versions(brand_id, "geo_core"):
        geo_payload = registry.release_snapshot(brand_id, "geo_core", geo_version)
        if geo_payload is None:
            raise DiscoveryMetricsRegistryError(
                f"published geo_core snapshot {geo_version} is unavailable for {brand_id}"
            )
        try:
            members = tuple(
                PairMember(
                    brand_id=brand_id,
                    geo_core_version=geo_version,
                    question_id=member["question_id"],
                    question_version=member["question_version"],
                    question_type=member["question_type"],
                    scenario=member["scenario"],
                    applicable_platforms=tuple(member["applicable_platforms"]),
                    pair_id=member["pair_id"],
                )
                for member in geo_payload["members"]
            )
            fixed_question_sets.append(
                FixedQuestionSet(
                    brand_id=brand_id,
                    version=geo_version,
                    members=members,
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise DiscoveryMetricsRegistryError(
                f"published geo_core snapshot cannot map to domain inputs for {brand_id}"
            ) from exc

    exploration_queues: list[ExplorationQueue] = []
    for queue_version in registry.release_versions(brand_id, "exploration_queue"):
        queue_payload = registry.release_snapshot(
            brand_id, "exploration_queue", queue_version
        )
        if queue_payload is None:
            raise DiscoveryMetricsRegistryError(
                f"published exploration snapshot {queue_version} is unavailable for {brand_id}"
            )
        try:
            members = tuple(
                PairMember(
                    brand_id=brand_id,
                    geo_core_version=None,
                    question_id=member["question_id"],
                    question_version=member["question_version"],
                    question_type=member["question_type"],
                    scenario=member["scenario"],
                    applicable_platforms=tuple(member["applicable_platforms"]),
                    pair_id=member["pair_id"],
                )
                for member in queue_payload["members"]
            )
            exploration_queues.append(
                ExplorationQueue(
                    brand_id=brand_id,
                    queue_id=queue_payload["queue_id"],
                    version=queue_version,
                    members=members,
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise DiscoveryMetricsRegistryError(
                f"published exploration snapshot cannot map to domain inputs for {brand_id}"
            ) from exc

    aliases: dict[tuple[str, str], BrandAliasSet] = {}
    for alias_version in registry.release_versions(brand_id, "alias"):
        alias_payload = registry.release_snapshot(brand_id, "alias", alias_version)
        if alias_payload is None:
            raise DiscoveryMetricsRegistryError(
                f"published alias snapshot {alias_version} is unavailable for {brand_id}"
            )
        try:
            aliases[(brand_id, alias_version)] = BrandAliasSet(
                brand_id,
                alias_version,
                tuple(alias["value"] for alias in alias_payload["aliases"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise DiscoveryMetricsRegistryError(
                f"published alias snapshot cannot map to domain inputs for {brand_id}"
            ) from exc

    return RegisteredDiscoveryMetricsInputs(
        fixed_question_set=(
            next(
                (
                    question_set
                    for question_set in fixed_question_sets
                    if geo_pointer is not None
                    and question_set.version == geo_pointer.version
                ),
                None,
            )
        ),
        fixed_question_sets=tuple(fixed_question_sets),
        exploration_queues=tuple(exploration_queues),
        aliases=aliases,
    )


def aggregate_discovery_metrics_from_registry(
    *,
    registry: DiscoveryMetricsRegistry,
    brand_id: str,
    observations: Iterable[ObservationAdapterResult],
    query: DiscoveryQuery | None = None,
) -> DiscoveryAggregation:
    """Aggregate using only the requested brand's validated published releases."""
    inputs = discovery_metrics_inputs_from_registry(registry, brand_id=brand_id)
    if not inputs.fixed_question_sets and not inputs.exploration_queues:
        raise ValueError(f"brand {brand_id} has no published discovery release")
    return aggregate_discovery_metrics(
        observations=observations,
        fixed_question_sets=inputs.fixed_question_sets,
        aliases=inputs.aliases,
        exploration_queues=inputs.exploration_queues,
        query=query,
    )

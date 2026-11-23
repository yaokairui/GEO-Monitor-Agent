"""Read-only orchestration from decoded source batches to discovery metrics."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TypeAlias

from core.discovery_metric_aggregation import (
    DiscoveryAggregation,
    DiscoveryQuery,
    aggregate_discovery_metrics_from_registry,
)
from core.discovery_metrics_adapters import (
    ObservationAdapterResult,
    Origin,
    SourceKind,
    V2Format,
    adapt_sqlite_observation,
    adapt_v2_observations,
)
from core.discovery_metrics_registry import DiscoveryMetricsRegistry


@dataclass(frozen=True, slots=True)
class V2SourceBatch:
    """Decoded records and explicit relationship maps from one V2 source."""

    monitors: Sequence[object]
    questions: Sequence[object]
    entities: Sequence[object]
    source_format: V2Format
    wecom_entity_code_mappings: Sequence[tuple[str, str]] = ()
    wecom_question_code_mappings: Sequence[tuple[str, str]] = ()
    entity_brand_mappings: Sequence[tuple[str, str]] = ()


@dataclass(frozen=True, slots=True)
class SQLiteSourceBatch:
    """Already-decoded SQLite rows and explicit historical identity maps."""

    rows: Sequence[Mapping[str, object]]
    origin: Origin
    brand_mappings: Sequence[tuple[str, str]] = ()
    question_mappings: Sequence[tuple[str, str]] = ()


DiscoveryMetricsSourceBatch: TypeAlias = V2SourceBatch | SQLiteSourceBatch


@dataclass(frozen=True, slots=True)
class AdapterDiagnostic:
    source_kind: SourceKind
    issue: str
    count: int


@dataclass(frozen=True, slots=True)
class ImportedIdentityConflict:
    """Conflicting copies of one imported upstream observation identity."""

    source: str
    source_record_id: str
    observation_count: int


@dataclass(frozen=True, slots=True)
class DiscoveryMetricsServiceResult:
    """Metrics plus adapter evidence retained for audit and source review."""

    aggregation: DiscoveryAggregation
    adapted_observations: tuple[ObservationAdapterResult, ...]
    out_of_scope_observations: tuple[ObservationAdapterResult, ...]
    unattributed_observations: tuple[ObservationAdapterResult, ...]
    identity_conflicts: tuple[ImportedIdentityConflict, ...]
    adapter_diagnostics: tuple[AdapterDiagnostic, ...]


def _imported_identity(item: ObservationAdapterResult) -> tuple[str, str] | None:
    provenance = item.provenance
    source = provenance.source
    record_id = provenance.source_record_id
    if (
        provenance.source_kind != "sqlite_imported"
        or not isinstance(source, str)
        or not source.strip()
        or source == "unknown"
        or not isinstance(record_id, str)
        or not record_id.strip()
        or record_id == "unknown"
    ):
        return None
    return source, record_id


def _imported_replay_signature(item: ObservationAdapterResult) -> tuple[object, ...]:
    observation = replace(item.observation, observation_id=None)
    provenance = item.provenance
    return (
        observation,
        provenance.external_id,
        provenance.batch_id,
        provenance.job_id,
        provenance.collected_at_raw,
        provenance.is_mock,
        item.issues,
    )


def _deduplicate_imported_observations(
    observations: Sequence[ObservationAdapterResult],
) -> tuple[tuple[ObservationAdapterResult, ...], tuple[ImportedIdentityConflict, ...]]:
    grouped: dict[tuple[str, str], list[ObservationAdapterResult]] = {}
    unkeyed: list[ObservationAdapterResult] = []
    for item in observations:
        identity = _imported_identity(item)
        if identity is None:
            unkeyed.append(item)
        else:
            grouped.setdefault(identity, []).append(item)

    retained = list(unkeyed)
    conflicts: list[ImportedIdentityConflict] = []
    for (source, source_record_id), items in grouped.items():
        signatures = {_imported_replay_signature(item) for item in items}
        if len(signatures) > 1:
            conflicts.append(
                ImportedIdentityConflict(source, source_record_id, len(items))
            )
            continue
        retained.append(
            min(
                items,
                key=lambda item: item.provenance.local_observation_id or "",
            )
        )
    return tuple(retained), tuple(
        sorted(conflicts, key=lambda item: (item.source, item.source_record_id))
    )


def aggregate_discovery_metrics_from_sources(
    *,
    registry: DiscoveryMetricsRegistry,
    brand_id: str,
    sources: Sequence[DiscoveryMetricsSourceBatch],
    query: DiscoveryQuery | None = None,
) -> DiscoveryMetricsServiceResult:
    """Adapt decoded V2/SQLite inputs and aggregate against published releases.

    This function performs no database or network I/O. Incomplete source records
    remain in the adapter results and are passed through the domain classifier;
    observations explicitly associated with other brands are retained separately
    and cannot leak into the requested brand's metrics.
    """
    canonical_brand_ids = tuple(brand.brand_id for brand in registry.brands)
    adapted: list[ObservationAdapterResult] = []
    for source in sources:
        if isinstance(source, V2SourceBatch):
            adapted.extend(
                adapt_v2_observations(
                    source.monitors,
                    source.questions,
                    source.entities,
                    source_format=source.source_format,
                    wecom_entity_code_mappings=source.wecom_entity_code_mappings,
                    wecom_question_code_mappings=source.wecom_question_code_mappings,
                    entity_brand_mappings=source.entity_brand_mappings,
                    canonical_brand_ids=canonical_brand_ids,
                )
            )
        elif isinstance(source, SQLiteSourceBatch):
            adapted.extend(
                adapt_sqlite_observation(
                    row,
                    origin=source.origin,
                    canonical_brand_ids=canonical_brand_ids,
                    brand_mappings=source.brand_mappings,
                    question_mappings=source.question_mappings,
                )
                for row in source.rows
            )
        else:
            raise TypeError(
                "sources must contain only V2SourceBatch or SQLiteSourceBatch values"
            )

    adapted_results = tuple(adapted)
    in_scope, identity_conflicts = _deduplicate_imported_observations(adapted_results)
    in_scope = tuple(item for item in in_scope if item.observation.brand_id == brand_id)
    out_of_scope = tuple(
        item
        for item in adapted_results
        if item.observation.brand_id is not None
        and item.observation.brand_id != brand_id
    )
    unattributed = tuple(
        item for item in adapted_results if item.observation.brand_id is None
    )
    issues: Counter[tuple[SourceKind, str]] = Counter()
    for item in adapted_results:
        issues.update((item.provenance.source_kind, issue) for issue in item.issues)

    aggregation = aggregate_discovery_metrics_from_registry(
        registry=registry,
        brand_id=brand_id,
        observations=in_scope,
        query=query,
    )
    return DiscoveryMetricsServiceResult(
        aggregation=aggregation,
        adapted_observations=adapted_results,
        out_of_scope_observations=out_of_scope,
        unattributed_observations=unattributed,
        identity_conflicts=identity_conflicts,
        adapter_diagnostics=tuple(
            AdapterDiagnostic(source_kind, issue, count)
            for (source_kind, issue), count in sorted(issues.items())
        ),
    )

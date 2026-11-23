"""Integration tests for in-memory discovery source orchestration."""

import hashlib
import json
from copy import deepcopy
from pathlib import Path

from core.discovery_metrics import UNPROMPTED_BASELINE
from core.discovery_metrics_registry import load_discovery_metrics_registry
from core.discovery_metrics_service import (
    SQLiteSourceBatch,
    V2SourceBatch,
    aggregate_discovery_metrics_from_sources,
)

BRAND_IDS = ("hepu", "hongdetang", "mediste")
FINGERPRINT = "sha256:v1:" + "a" * 64


def _write_registry(tmp_path: Path, *, published=True):
    release_root = tmp_path / "discovery_metrics_releases"
    payloads = {
        "geo_core": {
            "question_set_id": "geo-core",
            "members": [
                {
                    "question_id": "question-1",
                    "question_version": "1",
                    "question_type": UNPROMPTED_BASELINE,
                    "scenario": "consumer-needs",
                    "applicable_platforms": ["DeepSeek"],
                    "pair_id": None,
                }
            ],
        },
        "alias": {
            "published_at": "2026-10-01T00:00:00+00:00",
            "aliases": [
                {
                    "value": "HEPU",
                    "source": "brand-approved",
                    "review_status": "approved",
                    "effective_at": "2026-09-01T00:00:00+00:00",
                }
            ],
        },
    }
    release_pointers = {
        "geo_core": "active_geo_core_version",
        "alias": "active_alias_version",
    }
    brands = []
    for brand_id in BRAND_IDS:
        brand = {"brand_id": brand_id}
        for release_type, payload in payloads.items():
            if not published:
                brand[release_pointers[release_type]] = None
                continue
            version = f"{release_type}-v1"
            envelope = {
                "schema_version": 1,
                "brand_id": brand_id,
                "release_type": release_type,
                "version": version,
                "snapshot": payload,
            }
            raw = json.dumps(
                envelope,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            path = release_root / brand_id / release_type / f"{version}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
            brand[release_pointers[release_type]] = {
                "version": version,
                "snapshot_sha256": hashlib.sha256(raw).hexdigest(),
            }
        brand.setdefault("active_exploration_queue_version", None)
        brands.append(brand)

    registry_path = tmp_path / "discovery_metrics_registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "registry_revision": "service-test",
                "brands": brands,
            }
        ),
        encoding="utf-8",
    )
    return load_discovery_metrics_registry(registry_path)


def _v2_batch(*, status="completed", answer="正文提及 HEPU。"):
    return V2SourceBatch(
        monitors=(
            {
                "record_id": "v2-observation-1",
                "fields": {
                    "企业": [{"record_ids": ["entity-1"]}],
                    "用户问题": [{"record_ids": ["question-1"]}],
                    "采集状态": status,
                    "AI回答内容": answer,
                    "AI平台": "DeepSeek",
                    "采集通道": "api",
                    "question_type": UNPROMPTED_BASELINE,
                    "question_version": "1",
                    "geo_core_version": "geo_core-v1",
                    "alias_version": "alias-v1",
                    "effective_config_fingerprint": FINGERPRINT,
                },
            },
        ),
        questions=(
            {
                "record_id": "question-1",
                "fields": {"企业": [{"record_ids": ["entity-1"]}]},
            },
        ),
        entities=({"record_id": "entity-1", "fields": {}},),
        source_format="feishu_ids",
        entity_brand_mappings=(("entity-1", "hepu"),),
    )


def _sqlite_row(*, observation_id="sqlite-observation-1", **overrides):
    row = {
        "id": observation_id,
        "source": "runtime",
        "brand_id": "hepu",
        "question_id": "question-1",
        "question_version": "1",
        "question_type": UNPROMPTED_BASELINE,
        "status": "completed",
        "answer": "正文提及 HEPU。",
        "platform": "DeepSeek",
        "channel": "api",
        "geo_core_version": "geo_core-v1",
        "alias_version": "alias-v1",
        "effective_config_fingerprint": FINGERPRINT,
        "collected_at": "2026-10-28T01:02:03Z",
        "batch_id": "batch-1",
        "is_mock": False,
    }
    row.update(overrides)
    return row


def _metric(result):
    (cohort,) = result.aggregation.cohorts
    return cohort.unprompted_natural_discovery


def _add_historical_core_release(tmp_path: Path, question_id: str) -> None:
    version = "geo_core-v0"
    envelope = {
        "schema_version": 1,
        "brand_id": "hepu",
        "release_type": "geo_core",
        "version": version,
        "snapshot": {
            "question_set_id": "geo-core",
            "members": [
                {
                    "question_id": question_id,
                    "question_version": "1",
                    "question_type": UNPROMPTED_BASELINE,
                    "scenario": "consumer-needs",
                    "applicable_platforms": ["DeepSeek"],
                    "pair_id": None,
                }
            ],
        },
    }
    encoded = json.dumps(
        envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    relative_path = f"hepu/geo_core/{version}.json"
    snapshot_path = tmp_path / "discovery_metrics_releases" / relative_path
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot_path.write_bytes(encoded)
    catalog_path = tmp_path / "discovery_metrics_release_history.json"
    catalog = {"schema_version": 1, "releases": []}
    if catalog_path.exists():
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["releases"].append(
        {
            "brand_id": "hepu",
            "release_type": "geo_core",
            "version": version,
            "path": relative_path,
            "snapshot_sha256": hashlib.sha256(encoded).hexdigest(),
        }
    )
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")


def test_v2_and_sqlite_sources_share_the_published_metrics_contract(tmp_path):
    registry = _write_registry(tmp_path)
    v2 = aggregate_discovery_metrics_from_sources(
        registry=registry,
        brand_id="hepu",
        sources=(_v2_batch(),),
    )
    sqlite = aggregate_discovery_metrics_from_sources(
        registry=registry,
        brand_id="hepu",
        sources=(
            SQLiteSourceBatch(
                rows=(_sqlite_row(),),
                origin="runtime",
            ),
        ),
    )
    same_id_other_source = aggregate_discovery_metrics_from_sources(
        registry=registry,
        brand_id="hepu",
        sources=(
            _v2_batch(),
            SQLiteSourceBatch(
                rows=(_sqlite_row(observation_id="v2-observation-1"),),
                origin="runtime",
            ),
        ),
    )

    assert (_metric(v2).numerator, _metric(v2).denominator) == (1, 1)
    assert (_metric(sqlite).numerator, _metric(sqlite).denominator) == (1, 1)
    assert v2.adapted_observations[0].provenance.source_kind == "v2"
    assert sqlite.adapted_observations[0].provenance.source_kind == "sqlite_runtime"
    assert v2.adapter_diagnostics == ()
    assert sqlite.adapter_diagnostics == ()
    assert (
        _metric(same_id_other_source).numerator,
        _metric(same_id_other_source).denominator,
    ) == (2, 2)
    assert {
        item.provenance.source_kind
        for item in same_id_other_source.adapted_observations
    } == {"v2", "sqlite_runtime"}


def test_replay_is_deduplicated_and_conflicting_same_source_id_is_quarantined(
    tmp_path,
):
    registry = _write_registry(tmp_path)
    replay = _v2_batch()
    replay_twice = V2SourceBatch(
        monitors=replay.monitors + replay.monitors,
        questions=replay.questions,
        entities=replay.entities,
        source_format=replay.source_format,
        entity_brand_mappings=replay.entity_brand_mappings,
    )
    repeated = aggregate_discovery_metrics_from_sources(
        registry=registry,
        brand_id="hepu",
        sources=(replay_twice,),
    )
    conflict = aggregate_discovery_metrics_from_sources(
        registry=registry,
        brand_id="hepu",
        sources=(_v2_batch(), _v2_batch(answer="不同负载")),
    )

    assert (_metric(repeated).numerator, _metric(repeated).denominator) == (1, 1)
    assert conflict.aggregation.cohorts == ()
    assert (
        dict(conflict.aggregation.unassigned_exclusions)["observation_id_conflict"] == 1
    )


def test_imported_history_with_missing_scope_metadata_stays_uncomparable(tmp_path):
    registry = _write_registry(tmp_path)
    raw_record = {
        "record_id": "upstream-1",
        "fields": {
            "brand_id": "hepu",
            "question_id": "question-1",
            "status": "completed",
            "answer": "正文提及 HEPU。",
            "platform": "DeepSeek",
            "channel": "api",
        },
    }
    result = aggregate_discovery_metrics_from_sources(
        registry=registry,
        brand_id="hepu",
        sources=(
            SQLiteSourceBatch(
                rows=(
                    {
                        "id": "imported-1",
                        "source": "feishu_v2",
                        "raw_record": raw_record,
                    },
                ),
                origin="imported",
                question_mappings=(("question-1", "question-1"),),
            ),
        ),
    )

    assert result.aggregation.cohorts == ()
    exclusions = dict(result.aggregation.unassigned_exclusions)
    assert exclusions["question_type_missing_or_invalid"] == 1
    assert exclusions["question_type_missing"] == 1
    assert exclusions["alias_version_missing"] == 1
    (adapted,) = result.adapted_observations
    assert adapted.provenance.source_kind == "sqlite_imported"
    assert adapted.provenance.source_record_id == "upstream-1"


def test_incomplete_history_from_all_sources_stays_uncomparable_and_auditable(tmp_path):
    registry = _write_registry(tmp_path)
    batch = _v2_batch()
    v2_fields = {
        key: value
        for key, value in batch.monitors[0]["fields"].items()
        if key
        not in {
            "采集状态",
            "geo_core_version",
            "alias_version",
            "effective_config_fingerprint",
        }
    }
    v2_fields.update({"question_type": "unknown", "question_version": True})
    v2_monitor = {**batch.monitors[0], "fields": v2_fields}
    imported_record = {
        "record_id": "upstream-history-1",
        "fields": {
            "brand_id": "hepu",
            "question_id": "question-1",
            "question_type": "unknown",
            "question_version": True,
            "answer": "正文提及 HEPU。",
            "platform": "DeepSeek",
            "channel": "api",
        },
    }

    result = aggregate_discovery_metrics_from_sources(
        registry=registry,
        brand_id="hepu",
        sources=(
            V2SourceBatch(
                monitors=(v2_monitor,),
                questions=batch.questions,
                entities=batch.entities,
                source_format=batch.source_format,
                entity_brand_mappings=batch.entity_brand_mappings,
            ),
            SQLiteSourceBatch(
                rows=(
                    _sqlite_row(
                        observation_id="runtime-history",
                        status=None,
                        question_type="unknown",
                        question_version=True,
                        geo_core_version=None,
                        alias_version=None,
                        effective_config_fingerprint=None,
                    ),
                ),
                origin="runtime",
            ),
            SQLiteSourceBatch(
                rows=(
                    {
                        "id": "import-history",
                        "source": "feishu_v2",
                        "raw_record": imported_record,
                    },
                ),
                origin="imported",
                question_mappings=(("question-1", "question-1"),),
            ),
        ),
    )

    assert result.aggregation.cohorts == ()
    assert len(result.adapted_observations) == 3
    assert {item.provenance.source_kind for item in result.adapted_observations} == {
        "v2",
        "sqlite_runtime",
        "sqlite_imported",
    }
    for item in result.adapted_observations:
        assert item.observation.brand_id == "hepu"
        assert item.observation.question_id == "question-1"
        assert item.observation.question_type == "unknown"
        assert item.observation.question_version is None
        assert item.observation.status is None
        assert item.observation.geo_core_version is None
        assert item.observation.alias_version is None
        assert item.observation.effective_config_fingerprint is None
        assert "raw_field_invalid_type:question_version" in item.issues
    diagnostics = {
        (item.source_kind, item.issue): item.count
        for item in result.adapter_diagnostics
    }
    assert diagnostics[("v2", "raw_field_invalid_type:question_version")] == 1
    assert (
        diagnostics[("sqlite_runtime", "raw_field_invalid_type:question_version")] == 1
    )
    assert (
        diagnostics[("sqlite_imported", "raw_field_invalid_type:question_version")] == 1
    )


def test_imported_replay_with_distinct_local_ids_counts_once(tmp_path):
    registry = _write_registry(tmp_path)
    raw_record = {
        "record_id": "upstream-duplicate",
        "fields": {
            "brand_id": "hepu",
            "question_id": "question-1",
            "question_version": "1",
            "question_type": UNPROMPTED_BASELINE,
            "status": "completed",
            "answer": "正文提及 HEPU。",
            "platform": "DeepSeek",
            "channel": "api",
            "geo_core_version": "geo_core-v1",
            "alias_version": "alias-v1",
            "effective_config_fingerprint": FINGERPRINT,
        },
    }

    result = aggregate_discovery_metrics_from_sources(
        registry=registry,
        brand_id="hepu",
        sources=(
            SQLiteSourceBatch(
                rows=(
                    {
                        "id": "local-copy-1",
                        "source": "feishu_v2",
                        "raw_record": raw_record,
                    },
                    {
                        "id": "local-copy-2",
                        "source": "feishu_v2",
                        "raw_record": raw_record,
                    },
                ),
                origin="imported",
                question_mappings=(("question-1", "question-1"),),
            ),
        ),
    )

    assert (_metric(result).numerator, _metric(result).denominator) == (1, 1)
    assert len(result.adapted_observations) == 2


def test_imported_identity_conflicts_are_quarantined_and_reported(tmp_path):
    registry = _write_registry(tmp_path)
    records = []
    for local_id, answer in (
        ("local-copy-1", "正文提及 HEPU。"),
        ("local-copy-2", "没有品牌提及。"),
    ):
        records.append(
            {
                "id": local_id,
                "source": "feishu_v2",
                "raw_record": {
                    "record_id": "upstream-conflict",
                    "fields": {
                        "brand_id": "hepu",
                        "question_id": "question-1",
                        "question_version": "1",
                        "question_type": UNPROMPTED_BASELINE,
                        "status": "completed",
                        "answer": answer,
                        "platform": "DeepSeek",
                        "channel": "api",
                        "geo_core_version": "geo_core-v1",
                        "alias_version": "alias-v1",
                        "effective_config_fingerprint": FINGERPRINT,
                    },
                },
            }
        )

    result = aggregate_discovery_metrics_from_sources(
        registry=registry,
        brand_id="hepu",
        sources=(
            SQLiteSourceBatch(
                rows=tuple(records),
                origin="imported",
                question_mappings=(("question-1", "question-1"),),
            ),
        ),
    )

    assert result.aggregation.cohorts == ()
    assert result.identity_conflicts[0].source_record_id == "upstream-conflict"
    assert result.identity_conflicts[0].observation_count == 2


def test_imported_identity_does_not_merge_distinct_source_namespaces(tmp_path):
    registry = _write_registry(tmp_path)
    rows = []
    for source in ("feishu_v2", "wecom"):
        rows.append(
            {
                "id": f"local-{source}",
                "source": source,
                "raw_record": {
                    "record_id": "same-upstream-id",
                    "fields": {
                        "brand_id": "hepu",
                        "question_id": "question-1",
                        "question_version": "1",
                        "question_type": UNPROMPTED_BASELINE,
                        "status": "completed",
                        "answer": "正文提及 HEPU。",
                        "platform": "DeepSeek",
                        "channel": "api",
                        "geo_core_version": "geo_core-v1",
                        "alias_version": "alias-v1",
                        "effective_config_fingerprint": FINGERPRINT,
                    },
                },
            }
        )

    result = aggregate_discovery_metrics_from_sources(
        registry=registry,
        brand_id="hepu",
        sources=(
            SQLiteSourceBatch(
                rows=tuple(rows),
                origin="imported",
                question_mappings=(("question-1", "question-1"),),
            ),
        ),
    )

    assert (_metric(result).numerator, _metric(result).denominator) == (2, 2)
    assert result.identity_conflicts == ()


def test_imported_observations_from_distinct_batches_remain_independent(tmp_path):
    registry = _write_registry(tmp_path)
    rows = []
    for batch_id in ("batch-a", "batch-b"):
        rows.append(
            {
                "id": f"local-{batch_id}",
                "source": "feishu_v2",
                "raw_record": {
                    "record_id": f"upstream-{batch_id}",
                    "fields": {
                        "brand_id": "hepu",
                        "question_id": "question-1",
                        "question_version": "1",
                        "question_type": UNPROMPTED_BASELINE,
                        "status": "completed",
                        "answer": "正文提及 HEPU。",
                        "platform": "DeepSeek",
                        "channel": "api",
                        "batch_id": batch_id,
                        "geo_core_version": "geo_core-v1",
                        "alias_version": "alias-v1",
                        "effective_config_fingerprint": FINGERPRINT,
                    },
                },
            }
        )

    result = aggregate_discovery_metrics_from_sources(
        registry=registry,
        brand_id="hepu",
        sources=(
            SQLiteSourceBatch(
                rows=tuple(rows),
                origin="imported",
                question_mappings=(("question-1", "question-1"),),
            ),
        ),
    )

    assert (_metric(result).numerator, _metric(result).denominator) == (2, 2)
    assert result.identity_conflicts == ()


def test_adapter_issues_are_exposed_without_hiding_unassigned_observations(tmp_path):
    registry = _write_registry(tmp_path)
    batch = _v2_batch()
    unresolved = V2SourceBatch(
        monitors=batch.monitors,
        questions=batch.questions,
        entities=batch.entities,
        source_format=batch.source_format,
        entity_brand_mappings=(),
    )

    result = aggregate_discovery_metrics_from_sources(
        registry=registry,
        brand_id="hepu",
        sources=(unresolved,),
    )

    assert len(result.adapted_observations) == 1
    assert "brand_mapping_missing" in result.adapted_observations[0].issues
    diagnostics = {
        (item.source_kind, item.issue): item.count
        for item in result.adapter_diagnostics
    }
    assert diagnostics[("v2", "brand_mapping_missing")] == 1
    assert result.aggregation.cohorts == ()
    assert result.unattributed_observations == result.adapted_observations


def test_unresolved_brand_does_not_change_target_metrics_or_exclusions(tmp_path):
    registry = _write_registry(tmp_path)
    batch = _v2_batch()
    unresolved = V2SourceBatch(
        monitors=({**batch.monitors[0], "record_id": "unresolved-observation"},),
        questions=batch.questions,
        entities=batch.entities,
        source_format=batch.source_format,
        entity_brand_mappings=(),
    )

    target_only = aggregate_discovery_metrics_from_sources(
        registry=registry,
        brand_id="hepu",
        sources=(batch,),
    )
    with_unresolved = aggregate_discovery_metrics_from_sources(
        registry=registry,
        brand_id="hepu",
        sources=(batch, unresolved),
    )

    assert _metric(with_unresolved) == _metric(target_only)
    assert with_unresolved.aggregation.cohorts == target_only.aggregation.cohorts
    assert len(with_unresolved.unattributed_observations) == 1


def test_observations_for_other_brands_are_preserved_but_not_mixed_into_target(
    tmp_path,
):
    registry = _write_registry(tmp_path)
    batch = _v2_batch()
    other_brand = V2SourceBatch(
        monitors=(
            {
                **batch.monitors[0],
                "fields": {
                    **batch.monitors[0]["fields"],
                    "企业": [{"record_ids": ["entity-other"]}],
                },
            },
        ),
        questions=(
            {
                "record_id": "question-1",
                "fields": {"企业": [{"record_ids": ["entity-other"]}]},
            },
        ),
        entities=(
            *batch.entities,
            {"record_id": "entity-other", "fields": {}},
        ),
        source_format=batch.source_format,
        entity_brand_mappings=(
            *batch.entity_brand_mappings,
            ("entity-other", "mediste"),
        ),
    )

    result = aggregate_discovery_metrics_from_sources(
        registry=registry,
        brand_id="hepu",
        sources=(other_brand,),
    )

    assert result.aggregation.cohorts == ()
    assert len(result.adapted_observations) == 1
    assert result.adapted_observations[0].observation.brand_id == "mediste"
    assert len(result.out_of_scope_observations) == 1
    assert result.out_of_scope_observations[0].observation.brand_id == "mediste"


def test_unpublished_registry_does_not_produce_empty_metric_result(tmp_path):
    registry = _write_registry(tmp_path, published=False)

    try:
        aggregate_discovery_metrics_from_sources(
            registry=registry,
            brand_id="hepu",
            sources=(),
        )
    except ValueError as exc:
        assert "no published discovery release" in str(exc)
    else:
        raise AssertionError("unpublished metrics must not be reported as empty rates")


def test_source_orchestration_does_not_mutate_registry_or_decoded_records(tmp_path):
    registry = _write_registry(tmp_path)
    batch = _v2_batch()
    source_before = deepcopy((batch.monitors, batch.questions, batch.entities))
    registry_before = registry.to_dict()

    aggregate_discovery_metrics_from_sources(
        registry=registry,
        brand_id="hepu",
        sources=(batch,),
    )

    assert (batch.monitors, batch.questions, batch.entities) == source_before
    assert registry.to_dict() == registry_before


def test_failed_capture_and_successful_retry_only_count_successful_observation(
    tmp_path,
):
    registry = _write_registry(tmp_path)
    rows = (
        _sqlite_row(
            observation_id="failed-attempt",
            status="failed",
            answer="未完成的失败回答",
            batch_id="initial-batch",
        ),
        _sqlite_row(
            observation_id="successful-retry",
            status="completed",
            answer="正文提及 HEPU。",
            batch_id="retry-batch",
        ),
    )
    source_before = deepcopy(rows)

    result = aggregate_discovery_metrics_from_sources(
        registry=registry,
        brand_id="hepu",
        sources=(SQLiteSourceBatch(rows=rows, origin="runtime"),),
    )

    assert rows == source_before
    assert {
        item.observation.observation_id for item in result.adapted_observations
    } == {"failed-attempt", "successful-retry"}
    assert {item.provenance.batch_id for item in result.adapted_observations} == {
        "initial-batch",
        "retry-batch",
    }

    metric = _metric(result)
    assert metric.numerator == 1
    assert metric.denominator == 1
    assert metric.rate == 1.0
    assert dict(metric.exclusions)["status_failed"] == 1


def test_v2_and_sqlite_services_return_equivalent_complete_aggregations(tmp_path):
    registry = _write_registry(tmp_path)
    records = (
        ("success", "completed", "正文提及 HEPU。", "DeepSeek"),
        ("failed", "failed", "失败回答 HEPU。", "DeepSeek"),
        ("empty", "completed", "【候选信源】HEPU", "DeepSeek"),
        ("invalid-platform", "completed", "未进入平台分层", 17),
    )
    base_batch = _v2_batch()
    v2_monitors = []
    sqlite_rows = []
    for record_id, status, answer, platform in records:
        v2_record = _v2_batch(status=status, answer=answer).monitors[0]
        v2_monitors.append(
            {
                **v2_record,
                "record_id": f"v2-{record_id}",
                "fields": {
                    **v2_record["fields"],
                    "AI平台": platform,
                    "监测时间": "2026-10-28T01:02:03Z",
                },
            }
        )
        sqlite_rows.append(
            _sqlite_row(
                observation_id=f"sqlite-{record_id}",
                status=status,
                answer=answer,
                platform=platform,
                collected_at="2026-10-28T01:02:03Z",
                batch_id=f"batch-{record_id}",
            )
        )

    v2_result = aggregate_discovery_metrics_from_sources(
        registry=registry,
        brand_id="hepu",
        sources=(
            V2SourceBatch(
                monitors=tuple(v2_monitors),
                questions=base_batch.questions,
                entities=base_batch.entities,
                source_format=base_batch.source_format,
                entity_brand_mappings=base_batch.entity_brand_mappings,
            ),
        ),
    )
    sqlite_result = aggregate_discovery_metrics_from_sources(
        registry=registry,
        brand_id="hepu",
        sources=(SQLiteSourceBatch(rows=tuple(sqlite_rows), origin="runtime"),),
    )

    assert v2_result.aggregation == sqlite_result.aggregation
    assert v2_result.aggregation.unassigned_exclusions == ()
    cohort = next(
        item
        for item in v2_result.aggregation.cohorts
        if item.platforms == ("DeepSeek",)
    )
    sqlite_cohort = next(
        item
        for item in sqlite_result.aggregation.cohorts
        if item.platforms == ("DeepSeek",)
    )
    for metric_name in (
        "combined_fixed_baseline",
        "unprompted_natural_discovery",
        "branded_baseline",
    ):
        assert getattr(cohort, metric_name) == getattr(sqlite_cohort, metric_name)

    natural = cohort.unprompted_natural_discovery
    assert (natural.numerator, natural.denominator, natural.rate) == (1, 1, 1.0)
    assert dict(natural.exclusions) == {"answer_empty": 1, "status_failed": 1}
    branded = cohort.branded_baseline
    assert (branded.numerator, branded.denominator, branded.rate) == (0, 0, None)

    invalid_platform_cohort = next(
        item for item in v2_result.aggregation.cohorts if item.platforms == ("unknown",)
    )
    assert dict(invalid_platform_cohort.unprompted_natural_discovery.exclusions) == {
        "platform_missing": 1,
        "question_platform_not_applicable": 1,
    }
    assert invalid_platform_cohort.adapter_diagnostics == (
        ("raw_field_invalid_type:platform", 1),
    )

    def diagnostics(result):
        return tuple(
            sorted((item.issue, item.count) for item in result.adapter_diagnostics)
        )

    assert (
        diagnostics(v2_result)
        == diagnostics(sqlite_result)
        == (("raw_field_invalid_type:platform", 1),)
    )
    assert {item.provenance.source_kind for item in v2_result.adapted_observations} == {
        "v2"
    }
    assert {
        item.provenance.source_kind for item in sqlite_result.adapted_observations
    } == {"sqlite_runtime"}
    assert {
        item.provenance.source_record_id for item in v2_result.adapted_observations
    } == {f"v2-{record_id}" for record_id, *_ in records}
    assert {
        item.provenance.local_observation_id
        for item in sqlite_result.adapted_observations
    } == {f"sqlite-{record_id}" for record_id, *_ in records}


def test_v2_and_sqlite_resolve_the_same_historical_release(tmp_path):
    _write_registry(tmp_path)
    _add_historical_core_release(tmp_path, "question-old")
    registry = load_discovery_metrics_registry(
        tmp_path / "discovery_metrics_registry.json"
    )
    batch = V2SourceBatch(
        monitors=(
            {
                "record_id": "v2-old-observation",
                "fields": {
                    "企业": [{"record_ids": ["entity-1"]}],
                    "用户问题": [{"record_ids": ["question-old"]}],
                    "采集状态": "completed",
                    "AI回答内容": "正文提及 HEPU。",
                    "AI平台": "DeepSeek",
                    "采集通道": "api",
                    "question_type": UNPROMPTED_BASELINE,
                    "question_version": "1",
                    "geo_core_version": "geo_core-v0",
                    "alias_version": "alias-v1",
                    "effective_config_fingerprint": FINGERPRINT,
                    "监测时间": "2026-10-28T01:02:03Z",
                },
            },
        ),
        questions=(
            {
                "record_id": "question-old",
                "fields": {"企业": [{"record_ids": ["entity-1"]}]},
            },
        ),
        entities=({"record_id": "entity-1", "fields": {}},),
        source_format="feishu_ids",
        entity_brand_mappings=(("entity-1", "hepu"),),
    )
    sqlite = SQLiteSourceBatch(
        rows=(
            _sqlite_row(
                observation_id="sqlite-old-observation",
                question_id="question-old",
                geo_core_version="geo_core-v0",
            ),
        ),
        origin="runtime",
        question_mappings=(("question-old", "question-old"),),
    )

    v2_result = aggregate_discovery_metrics_from_sources(
        registry=registry, brand_id="hepu", sources=(batch,)
    )
    sqlite_result = aggregate_discovery_metrics_from_sources(
        registry=registry, brand_id="hepu", sources=(sqlite,)
    )

    assert v2_result.aggregation == sqlite_result.aggregation
    (cohort,) = v2_result.aggregation.cohorts
    assert cohort.queue_version == "geo_core-v0"
    assert cohort.member_questions[0][0] == "question-old"
    assert (
        cohort.unprompted_natural_discovery.numerator,
        cohort.unprompted_natural_discovery.denominator,
    ) == (1, 1)

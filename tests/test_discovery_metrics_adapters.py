"""Discovery metric adapter tests: source truth, provenance, and pure mapping."""

from copy import deepcopy

import pytest

from core.discovery_metrics import NormalizedObservation, classify_observation
from core.discovery_metrics_adapters import (
    ObservationAdapterResult,
    adapt_sqlite_observation,
    adapt_v2_observations,
)


def v2_feishu(
    *, monitor_fields=None, question_fields=None, entities=None, questions=None, monitors=None,
    entity_brand_mappings=None, canonical_brand_ids=None,
):
    return adapt_v2_observations(
        monitors or [{
            "record_id": "m-1",
            "fields": {
                "企业": [{"record_ids": ["e-1"]}],
                "用户问题": [{"record_ids": ["q-1"]}],
                "采集状态": "completed",
                "AI回答内容": "正文包含品牌。",
                "AI平台": "deepseek",
                **(monitor_fields or {}),
            },
        }],
        questions or [{
            "record_id": "q-1",
            "fields": {"企业": [{"record_ids": ["e-1"]}], "用户问题": "需求问题", **(question_fields or {})},
        }],
        entities or [{"record_id": "e-1", "fields": {"标准名称": "Brand"}}],
        source_format="feishu_ids",
        entity_brand_mappings=entity_brand_mappings if entity_brand_mappings is not None else [("e-1", "brand-1")],
        canonical_brand_ids=canonical_brand_ids if canonical_brand_ids is not None else ["brand-1"],
    )


def sqlite_runtime(**changes):
    row = {
        "id": "local-1",
        "brand_id": "brand-1",
        "question_id": "question-local-1",
        "question_version": 2,
        "question_type": "unprompted_baseline",
        "status": "completed",
        "answer": "正文包含品牌。",
        "platform": "deepseek",
        "channel": "api",
        "geo_core_version": "geo-3",
        "alias_version": "alias-2",
        "effective_config_fingerprint": "sha256:v1:" + "a" * 64,
        "batch_id": "batch-1",
        "job_id": "job-1",
        "collected_at": "2026-10-28T01:02:03Z",
        "is_mock": False,
    }
    row.update(changes)
    return adapt_sqlite_observation(row, origin="runtime", canonical_brand_ids=["brand-1"])


def imported(raw_record, **row_changes):
    row = {
        "id": "local-import-1",
        "source": "feishu_v2",
        "external_id": "upstream-1",
        "brand_id": "brand-1",  # importer-derived values must not be trusted
        "question_id": "q-local-current",
        "question_version": 99,
        "status": "unknown",
        "answer": "importer-derived answer",
        "platform": "importer-derived platform",
        "is_mock": 0,
        "collected_at": "converted-time",
        "raw_record": raw_record,
    }
    row.update(row_changes)
    return adapt_sqlite_observation(
        row,
        origin="imported",
        canonical_brand_ids=["brand-1"],
        question_mappings=[("q-upstream", "q-local")],
    )


def test_v2_feishu_maps_explicit_relation_fields_and_provenance():
    result, = v2_feishu(monitor_fields={"监测编号": "GEO-4", "监测时间": 1793154000000})

    assert isinstance(result, ObservationAdapterResult)
    assert result.observation == NormalizedObservation(
        observation_id="m-1",
        brand_id="brand-1",
        question_id="q-1",
        question_version=None,
        question_type=None,
        status="completed",
        answer="正文包含品牌。",
        platform="deepseek",
        channel=None,
        geo_core_version=None,
        exploration_queue_id=None,
        exploration_queue_version=None,
        alias_version=None,
        effective_config_fingerprint=None,
        pair_id=None,
    )
    assert result.provenance.source_kind == "v2"
    assert result.provenance.source == "feishu"
    assert result.provenance.source_record_id == "m-1"
    assert result.provenance.external_id == "GEO-4"
    assert result.provenance.collected_at_raw == 1793154000000
    assert result.provenance.local_observation_id is None
    assert "status" not in result.issues


def test_v2_missing_status_is_not_inferred_as_success():
    result, = v2_feishu(monitors=[{
        "record_id": "m-1",
        "fields": {"企业": [{"record_ids": ["e-1"]}], "用户问题": [{"record_ids": ["q-1"]}], "AI回答内容": "正文"},
    }])

    assert result.observation.status is None
    assert "status_missing" in classify_observation(result.observation).general_exclusion_reasons


def test_v2_wecom_uses_table_scoped_code_maps():
    result, = adapt_v2_observations(
        [{"record_id": "m-1", "fields": {"企业": "ENT-1", "用户问题": "Q-1", "采集状态": "completed", "AI回答内容": "正文", "AI平台": "Kimi"}}],
        [{"record_id": "q-1", "fields": {"问题编号": "Q-1", "企业": "ENT-1", "用户问题": "问题"}}],
        [{"record_id": "e-1", "fields": {"实体编号": "ENT-1"}}],
        source_format="wecom_codes",
        wecom_entity_code_mappings=[("ENT-1", "e-1")],
        wecom_question_code_mappings=[("Q-1", "q-1")],
        entity_brand_mappings=[("e-1", "brand-1")],
        canonical_brand_ids=["brand-1"],
    )

    assert result.observation.brand_id == "brand-1"
    assert result.observation.question_id == "q-1"
    assert result.provenance.source == "wecom"
    assert result.issues == ()


@pytest.mark.parametrize(
    ("relation", "expected"),
    [
        ([], "monitor_brand_relation_missing"),
        ([{"record_ids": ["e-1", "e-2"]}], "monitor_brand_relation_ambiguous"),
        ([{"record_ids": ["e-1", "e-1"]}], "monitor_brand_relation_duplicate"),
        ([{"record_ids": "e-1"}], "monitor_brand_relation_invalid"),
        ([{"record_ids": ["missing"]}], "monitor_brand_relation_target_missing"),
    ],
)
def test_v2_monitor_brand_relation_edges_are_explicit(relation, expected):
    result, = v2_feishu(monitors=[{
        "record_id": "m-1",
        "fields": {"企业": relation, "用户问题": [{"record_ids": ["q-1"]}], "采集状态": "completed", "AI回答内容": "正文"},
    }])
    assert expected in result.issues
    assert result.observation.brand_id is None


def test_v2_duplicate_target_index_is_not_reported_as_missing_or_selected():
    result, = v2_feishu(entities=[
        {"record_id": "e-1", "fields": {"标准名称": "first"}},
        {"record_id": "e-1", "fields": {"标准名称": "second"}},
    ])
    assert "entity_record_id_duplicate" in result.issues
    assert "monitor_brand_relation_target_duplicate" in result.issues
    assert "monitor_brand_relation_target_missing" not in result.issues
    assert result.observation.brand_id is None


def test_v2_brand_mismatch_requires_two_resolved_brands():
    result, = v2_feishu(
        entities=[{"record_id": "e-1", "fields": {}}, {"record_id": "e-2", "fields": {}}],
        questions=[{"record_id": "q-1", "fields": {"企业": [{"record_ids": ["e-2"]}]}}],
        monitor_fields={},
        entity_brand_mappings=[("e-1", "brand-1"), ("e-2", "brand-2")],
        canonical_brand_ids=["brand-1", "brand-2"],
    )
    assert "brand_mismatch" in result.issues
    assert result.observation.brand_id is None

    unresolved, = v2_feishu(
        entities=[{"record_id": "e-1", "fields": {}}],
        entity_brand_mappings=[],
    )
    assert "brand_mismatch" not in unresolved.issues


def test_v2_duplicate_monitor_ids_are_reported_for_each_result_in_input_order():
    monitors = [
        {"record_id": "m-1", "fields": {"企业": [{"record_ids": ["e-1"]}], "用户问题": [{"record_ids": ["q-1"]}]}},
        {"record_id": "m-1", "fields": {"企业": [{"record_ids": ["e-1"]}], "用户问题": [{"record_ids": ["q-1"]}]}},
    ]
    results = v2_feishu(monitors=monitors)
    assert [item.observation.observation_id for item in results] == ["m-1", "m-1"]
    assert all("monitor_record_id_duplicate" in item.issues for item in results)


def test_mapping_entries_detect_duplicates_conflicts_and_duplicate_targets():
    result, = adapt_v2_observations(
        [{"record_id": "m-1", "fields": {"企业": "ENT-1", "用户问题": "Q-1"}}],
        [{"record_id": "q-1", "fields": {"企业": "ENT-1"}}],
        [{"record_id": "e-1", "fields": {}}],
        source_format="wecom_codes",
        wecom_entity_code_mappings=[("ENT-1", "e-1"), ("ENT-1", "e-1"), ("ENT-2", "e-1")],
        wecom_question_code_mappings=[("Q-1", "q-1")],
        entity_brand_mappings=[("e-1", "brand-1"), ("e-2", "brand-1")],
        canonical_brand_ids=["brand-1", "brand-1", "unknown", ""],
    )
    assert "wecom_entity_code_mapping_duplicate" in result.issues
    assert "wecom_entity_code_mapping_target_duplicate" in result.issues
    assert "canonical_brand_id_duplicate" in result.issues
    assert "canonical_brand_id_invalid" in result.issues


def test_mapping_conflict_does_not_silently_choose_target():
    result, = adapt_v2_observations(
        [{"record_id": "m-1", "fields": {"企业": "ENT-1", "用户问题": "Q-1"}}],
        [{"record_id": "q-1", "fields": {"企业": "ENT-1"}}],
        [{"record_id": "e-1", "fields": {}}, {"record_id": "e-2", "fields": {}}],
        source_format="wecom_codes",
        wecom_entity_code_mappings=[("ENT-1", "e-1"), ("ENT-1", "e-2")],
        wecom_question_code_mappings=[("Q-1", "q-1")],
        entity_brand_mappings=[("e-1", "brand-1"), ("e-2", "brand-1")],
        canonical_brand_ids=["brand-1"],
    )
    assert "wecom_entity_code_mapping_conflict" in result.issues
    assert result.observation.brand_id is None


def test_v2_inputs_are_not_mutated_and_results_are_deterministic():
    monitors = [{"record_id": "m-1", "fields": {"企业": [{"record_ids": ["e-1"]}], "用户问题": [{"record_ids": ["q-1"]}]}}]
    questions = [{"record_id": "q-1", "fields": {"企业": [{"record_ids": ["e-1"]}]}}]
    entities = [{"record_id": "e-1", "fields": {}}]
    before = deepcopy((monitors, questions, entities))
    kwargs = {
        "source_format": "feishu_ids",
        "entity_brand_mappings": [("e-1", "brand-1")],
        "canonical_brand_ids": ["brand-1"],
    }
    first = adapt_v2_observations(monitors, questions, entities, **kwargs)
    second = adapt_v2_observations(monitors, questions, entities, **kwargs)
    assert (monitors, questions, entities) == before
    assert first == second
    assert first[0].issues == tuple(sorted(set(first[0].issues)))


@pytest.mark.parametrize(
    ("value", "expected"),
    [(1, "1"), (0, None), (True, None), (2.0, None), ("2", "2"), ("unknown", "unknown"), (None, None)],
)
def test_sqlite_runtime_question_version_conversion(value, expected):
    result = sqlite_runtime(question_version=value)
    assert result.observation.question_version == expected
    if isinstance(value, bool) or value == 0 or isinstance(value, float):
        assert "raw_field_invalid_type:question_version" in result.issues


def test_sqlite_runtime_maps_fields_and_provenance_without_io():
    result = sqlite_runtime(external_id="external-business-id")
    assert result.observation.question_version == "2"
    assert result.provenance.source_kind == "sqlite_runtime"
    assert result.provenance.local_observation_id == "local-1"
    assert result.provenance.batch_id == "batch-1"
    assert result.provenance.job_id == "job-1"
    assert result.provenance.external_id == "external-business-id"
    assert result.provenance.collected_at_raw == "2026-10-28T01:02:03Z"


def test_imported_sqlite_uses_raw_record_not_importer_derived_fields():
    result = imported({"record_id": "upstream-1", "fields": {"平台": "wrong"}})
    assert result.observation.brand_id is None
    assert result.observation.question_id is None
    assert result.observation.question_version is None
    assert result.observation.status is None
    assert result.observation.answer is None
    assert result.observation.platform is None
    assert result.provenance.source_record_id == "upstream-1"
    assert result.provenance.external_id is None
    assert result.provenance.is_mock is None
    assert result.provenance.collected_at_raw is None


def test_imported_sqlite_maps_raw_capture_fields_and_frozen_question_mapping():
    result = imported({
        "record_id": "upstream-1",
        "fields": {
            "brand_id": "brand-1",
            "question_id": "q-upstream",
            "question_version": 3,
            "status": "completed",
            "answer": "真实正文",
            "platform": "deepseek",
            "channel": "api",
            "collected_at": 1793154000000,
            "is_mock": False,
        },
    })
    assert result.observation.brand_id == "brand-1"
    assert result.observation.question_id == "q-local"
    assert result.observation.question_version == "3"
    assert result.observation.status == "completed"
    assert result.observation.answer == "真实正文"
    assert result.provenance.collected_at_raw == 1793154000000
    assert result.provenance.is_mock is False


def test_imported_top_level_external_id_cannot_masquerade_as_business_id():
    result = imported({"record_id": "upstream-1", "fields": {}}, external_id="upstream-1")
    assert result.provenance.external_id is None
    assert result.provenance.source_record_id == "upstream-1"


def test_imported_explicit_raw_business_external_id_is_mapped():
    result = imported({"record_id": "upstream-1", "fields": {"business_external_id": "biz-44"}})
    assert result.provenance.external_id == "biz-44"
    assert result.provenance.source_record_id == "upstream-1"


def test_imported_missing_raw_record_is_not_treated_as_runtime():
    result = imported(None)
    assert result.observation.brand_id is None
    assert result.observation.status is None
    assert result.provenance.source_record_id is None
    assert "raw_record_missing" in result.issues


def test_imported_conflicting_aliases_invalidate_only_the_conflicting_field():
    result = imported({
        "record_id": "upstream-1",
        "fields": {"status": "completed", "采集状态": "failed", "answer": "正文", "brand_id": "brand-1"},
    })
    assert result.observation.status is None
    assert "raw_field_conflict:status" in result.issues


def test_all_sources_preserve_unknown_and_invalid_historical_metadata_consistently():
    (v2,) = adapt_v2_observations(
        [
            {
                "record_id": "v2-history",
                "fields": {
                    "企业": [{"record_ids": ["e-1"]}],
                    "用户问题": [{"record_ids": ["q-local"]}],
                    "question_type": "unknown",
                    "question_version": True,
                    "AI回答内容": "正文",
                    "AI平台": "deepseek",
                    "采集通道": "api",
                },
            }
        ],
        [{"record_id": "q-local", "fields": {"企业": [{"record_ids": ["e-1"]}]}}],
        [{"record_id": "e-1", "fields": {}}],
        source_format="feishu_ids",
        entity_brand_mappings=[("e-1", "brand-1")],
        canonical_brand_ids=["brand-1"],
    )
    runtime = sqlite_runtime(
        id="runtime-history",
        question_id="q-local",
        question_type="unknown",
        question_version=True,
        status=None,
        geo_core_version=None,
        alias_version=None,
        effective_config_fingerprint=None,
    )
    imported_result = adapt_sqlite_observation(
        {
            "id": "import-history",
            "source": "feishu_v2",
            "raw_record": {
                "record_id": "upstream-history",
                "fields": {
                    "brand_id": "brand-1",
                    "question_id": "q-upstream",
                    "question_type": "unknown",
                    "question_version": True,
                    "answer": "正文",
                    "platform": "deepseek",
                    "channel": "api",
                },
            },
        },
        origin="imported",
        canonical_brand_ids=["brand-1"],
        question_mappings=[("q-upstream", "q-local")],
    )

    observations = (v2.observation, runtime.observation, imported_result.observation)
    for observation in observations:
        assert observation.question_id == "q-local"
        assert observation.question_type == "unknown"
        assert observation.question_version is None
        assert observation.status is None
        assert observation.geo_core_version is None
        assert observation.alias_version is None
        assert observation.effective_config_fingerprint is None
    for result in (v2, runtime, imported_result):
        assert "raw_field_invalid_type:question_version" in result.issues
    assert result.observation.answer == "正文"
    assert result.observation.brand_id == "brand-1"


def test_imported_container_conflict_is_not_silently_resolved():
    result = imported({
        "record_id": "upstream-1",
        "fields": {"status": "completed"},
        "values": {"status": "failed"},
    })
    assert result.observation.status is None
    assert "raw_field_conflict:status" in result.issues


def test_imported_malformed_container_does_not_fall_back_to_other_container():
    result = imported({
        "record_id": "upstream-1",
        "fields": [],
        "values": {"status": "completed", "brand_id": "brand-1"},
    })
    assert result.observation.status is None
    assert result.observation.brand_id is None
    assert "raw_container_invalid:fields" in result.issues


@pytest.mark.parametrize(
    ("value", "expected", "issue"),
    [(True, True, None), (False, False, None), (1, True, None), (0, False, None), ("unknown", None, "provenance_is_mock_unknown"), ("false", None, "provenance_is_mock_invalid")],
)
def test_sqlite_runtime_mock_is_strict(value, expected, issue):
    result = sqlite_runtime(is_mock=value)
    assert result.provenance.is_mock is expected
    if issue:
        assert issue in result.issues


@pytest.mark.parametrize("value", [[], {}, 1, False])
def test_non_string_sqlite_text_does_not_get_coerced(value):
    result = sqlite_runtime(answer=value)
    assert result.observation.answer is None
    assert "raw_field_invalid_type:answer" in result.issues


def test_invalid_canonical_brand_and_mapping_targets_are_not_accepted():
    result = adapt_sqlite_observation(
        {"id": "row-1", "brand_id": "legacy-name", "question_id": "q"},
        origin="runtime",
        canonical_brand_ids=["", "unknown"],
        brand_mappings=[("legacy-name", "brand-not-declared")],
    )
    assert result.observation.brand_id is None
    assert "canonical_brand_id_invalid" in result.issues
    assert "canonical_brand_id_unknown" in result.issues


def test_imported_original_fields_preserve_exact_unknown_and_missing():
    result = imported({"record_id": "upstream-1", "fields": {"status": "unknown", "answer": "  "}})
    assert result.observation.status == "unknown"
    assert result.observation.answer is None


@pytest.mark.parametrize(
    ("relationship_field", "relationship_value", "include_field", "expected"),
    [
        ("企业", None, False, "monitor_brand_relation_missing"),
        ("企业", None, True, "monitor_brand_relation_missing"),
        ("企业", [], True, "monitor_brand_relation_missing"),
        ("企业", "bad-shape", True, "monitor_brand_relation_invalid"),
        ("用户问题", None, False, "monitor_question_relation_missing"),
        ("用户问题", None, True, "monitor_question_relation_missing"),
        ("用户问题", [], True, "monitor_question_relation_missing"),
        ("用户问题", "bad-shape", True, "monitor_question_relation_invalid"),
    ],
)
def test_v2_monitor_missing_empty_and_invalid_relations_are_distinguished(
    relationship_field, relationship_value, include_field, expected
):
    fields = {"采集状态": "completed", "AI回答内容": "正文"}
    if include_field:
        fields[relationship_field] = relationship_value
    result, = v2_feishu(monitors=[{"record_id": "m-1", "fields": fields}])
    assert expected in result.issues
    if expected.endswith("_relation_missing"):
        assert expected.replace("_missing", "_invalid") not in result.issues
    else:
        assert expected.replace("_invalid", "_missing") not in result.issues


@pytest.mark.parametrize(
    ("question_fields", "expected"),
    [
        ({}, "question_brand_relation_missing"),
        ({"企业": None}, "question_brand_relation_missing"),
        ({"企业": []}, "question_brand_relation_missing"),
        ({"企业": "bad-shape"}, "question_brand_relation_invalid"),
    ],
)
def test_v2_question_brand_missing_empty_and_invalid_relations_are_distinguished(
    question_fields, expected
):
    result, = v2_feishu(
        questions=[{"record_id": "q-1", "fields": question_fields}]
    )
    assert expected in result.issues


def test_imported_fields_none_and_blank_values_normalize_without_conflict():
    result = imported({
        "record_id": "upstream-1",
        "fields": {"status": None},
        "values": {"status": "  "},
    })
    assert result.observation.status is None
    assert "raw_field_conflict:status" not in result.issues


@pytest.mark.parametrize(
    ("fields_status", "values_status"),
    [("unknown", "completed"), (None, "completed")],
)
def test_imported_field_conflict_is_checked_after_normalization(
    fields_status, values_status
):
    result = imported({
        "record_id": "upstream-1",
        "fields": {"status": fields_status},
        "values": {"status": values_status},
    })
    assert result.observation.status is None
    assert "raw_field_conflict:status" in result.issues


def test_imported_question_version_bool_and_int_are_not_equal_candidates():
    result = imported({
        "record_id": "upstream-1",
        "fields": {"question_version": True},
        "values": {"question_version": 1},
    })
    assert result.observation.question_version is None
    assert "raw_field_invalid_type:question_version" in result.issues
    assert "raw_field_conflict:question_version" in result.issues


def test_equal_semantic_v2_and_sqlite_observations_classify_identically():
    v2, = v2_feishu(monitor_fields={
        "question_type": "unprompted_baseline",
        "question_version": "2",
        "channel": "api",
        "geo_core_version": "geo-3",
        "alias_version": "alias-2",
        "effective_config_fingerprint": "sha256:v1:" + "a" * 64,
    })
    sqlite = sqlite_runtime()
    assert classify_observation(v2.observation) == classify_observation(sqlite.observation)

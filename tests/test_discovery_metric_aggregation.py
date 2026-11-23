from dataclasses import replace
from datetime import datetime, timezone

import pytest

from core.discovery_brand_matching import BrandAliasSet
from core.discovery_metric_aggregation import (
    DiscoveryQuery,
    ExplorationQueue,
    FixedQuestionSet,
    aggregate_discovery_metrics,
    compare_discovery_aggregations,
)
from core.discovery_metrics import (
    BRANDED_BASELINE,
    BRANDED_CONTROL,
    EXPLORATION,
    UNPROMPTED_BASELINE,
    NormalizedObservation,
    PairMember,
)
from core.discovery_metrics_adapters import (
    ObservationAdapterResult,
    ObservationProvenance,
)

UTC = timezone.utc  # noqa: UP017 - keep support for Python 3.10.

FINGERPRINT = "sha256:v1:" + "a" * 64
ALIAS = BrandAliasSet("brand-1", "alias-v1", ("Acme", "艾克米"))


def _member(
    question_id: str,
    question_type: str,
    *,
    pair_id: str | None = None,
    applicable_platforms: tuple[str, ...] = ("DeepSeek",),
):
    return PairMember(
        brand_id="brand-1",
        geo_core_version=None if question_type == EXPLORATION else "core-v1",
        question_id=question_id,
        question_version="q-v1",
        question_type=question_type,
        scenario="consumer-needs",
        applicable_platforms=applicable_platforms,
        pair_id=pair_id,
    )


def _adapted(
    observation_id: str,
    question_id: str,
    question_type: str,
    answer: str,
    *,
    platform: str = "DeepSeek",
    batch_id: str = "batch-1",
    status: str = "completed",
    question_version: str = "q-v1",
    geo_core_version: str | None = "core-v1",
    queue_id: str | None = None,
    queue_version: str | None = None,
    channel: str = "api",
    fingerprint: str = FINGERPRINT,
    alias_version: str = "alias-v1",
    issues: tuple[str, ...] = (),
    collected_at: str = "2026-10-28T10:00:00+00:00",
    is_mock: bool | None = False,
    source_kind: str = "sqlite_runtime",
    source: str = "test",
):
    observation = NormalizedObservation(
        observation_id=observation_id,
        brand_id="brand-1",
        question_id=question_id,
        question_version=question_version,
        question_type=question_type,
        status=status,
        answer=answer,
        platform=platform,
        channel=channel,
        geo_core_version=geo_core_version,
        exploration_queue_id=queue_id,
        exploration_queue_version=queue_version,
        alias_version=alias_version,
        effective_config_fingerprint=fingerprint,
    )
    provenance = ObservationProvenance(
        source_kind=source_kind,
        source=source,
        source_record_id=observation_id,
        external_id=None,
        local_observation_id=observation_id,
        batch_id=batch_id,
        job_id=None,
        collected_at_raw=collected_at,
        is_mock=is_mock,
    )
    return ObservationAdapterResult(observation, provenance, issues)


def _fixed_set():
    return FixedQuestionSet(
        brand_id="brand-1",
        version="core-v1",
        members=(
            _member("q-u", UNPROMPTED_BASELINE, pair_id="pair-1"),
            _member("q-b", BRANDED_BASELINE),
            _member("q-c", BRANDED_CONTROL, pair_id="pair-1"),
        ),
    )


def test_aggregates_three_rates_with_independent_denominators_and_type_isolation():
    result = aggregate_discovery_metrics(
        observations=(
            _adapted("u1", "q-u", UNPROMPTED_BASELINE, "Acme is useful"),
            _adapted("u2", "q-u", UNPROMPTED_BASELINE, "Other option"),
            _adapted("b1", "q-b", BRANDED_BASELINE, "ACME works"),
            _adapted("c1", "q-c", BRANDED_CONTROL, "Acme works"),
        ),
        fixed_question_sets=(_fixed_set(),),
        aliases={("brand-1", "alias-v1"): ALIAS},
    )

    cohort = result.cohorts[0]
    assert cohort.combined_fixed_baseline.numerator == 2
    assert cohort.combined_fixed_baseline.denominator == 3
    assert cohort.combined_fixed_baseline.rate == pytest.approx(2 / 3)
    assert cohort.unprompted_natural_discovery.numerator == 1
    assert cohort.unprompted_natural_discovery.denominator == 2
    assert cohort.branded_baseline.numerator == 1
    assert cohort.branded_baseline.denominator == 1
    for metric in (
        cohort.combined_fixed_baseline,
        cohort.unprompted_natural_discovery,
        cohort.branded_baseline,
    ):
        for breakdown in (
            metric.by_question,
            metric.by_platform,
            metric.by_question_type,
        ):
            assert sum(item.denominator for item in breakdown) == metric.denominator
            assert sum(item.numerator for item in breakdown) == metric.numerator

    assert {
        item.key: (item.denominator, item.numerator)
        for item in cohort.combined_fixed_baseline.by_question
    } == {"q-u": (2, 1), "q-b": (1, 1)}
    assert {
        item.key: (item.denominator, item.numerator)
        for item in cohort.combined_fixed_baseline.by_question_type
    } == {UNPROMPTED_BASELINE: (2, 1), BRANDED_BASELINE: (1, 1)}
    assert cohort.combined_fixed_baseline.by_platform[0].key == "DeepSeek"
    assert (
        cohort.combined_fixed_baseline.by_platform[0].denominator,
        cohort.combined_fixed_baseline.by_platform[0].numerator,
    ) == (3, 2)
    assert {
        item.key: (item.denominator, item.numerator)
        for item in cohort.unprompted_natural_discovery.by_question
    } == {"q-u": (2, 1)}
    assert {
        item.key: (item.denominator, item.numerator)
        for item in cohort.branded_baseline.by_question
    } == {"q-b": (1, 1)}
    type_stats = {item.question_type: item for item in cohort.independent_by_type}
    assert type_stats[BRANDED_CONTROL].valid == 1
    assert type_stats[BRANDED_CONTROL].by_question[0].key == "q-c"
    assert type_stats[BRANDED_CONTROL].by_platform[0].key == "DeepSeek"


def test_other_brands_mentioned_in_answer_do_not_change_target_brand_attribution():
    result = aggregate_discovery_metrics(
        observations=(
            _adapted("u1", "q-u", UNPROMPTED_BASELINE, "Rival is recommended"),
        ),
        fixed_question_sets=(_fixed_set(),),
        aliases={
            ("brand-1", "alias-v1"): ALIAS,
            ("brand-2", "alias-v1"): BrandAliasSet("brand-2", "alias-v1", ("Rival",)),
        },
    )

    metric = result.cohorts[0].unprompted_natural_discovery
    assert metric.denominator == 1
    assert metric.numerator == 0


def test_target_and_other_brand_aliases_count_one_target_mention():
    result = aggregate_discovery_metrics(
        observations=(
            _adapted(
                "both-brands",
                "q-u",
                UNPROMPTED_BASELINE,
                "Acme and Rival are both relevant; Acme is mentioned again.",
            ),
        ),
        fixed_question_sets=(_fixed_set(),),
        aliases={
            ("brand-1", "alias-v1"): ALIAS,
            ("brand-2", "alias-v1"): BrandAliasSet("brand-2", "alias-v1", ("Rival",)),
        },
    )

    metric = result.cohorts[0].unprompted_natural_discovery
    assert metric.denominator == 1
    assert metric.numerator == 1


def test_other_brand_alias_snapshot_cannot_substitute_for_target_snapshot():
    result = aggregate_discovery_metrics(
        observations=(
            _adapted("rival-only", "q-u", UNPROMPTED_BASELINE, "Rival is recommended"),
        ),
        fixed_question_sets=(_fixed_set(),),
        aliases={
            ("brand-2", "alias-v1"): BrandAliasSet("brand-2", "alias-v1", ("Rival",)),
        },
    )

    metric = result.cohorts[0].unprompted_natural_discovery
    assert metric.denominator == 0
    assert dict(metric.exclusions) == {"alias_set_missing": 1}


def test_exploration_queue_does_not_require_geo_core_and_is_separate():
    queue = ExplorationQueue(
        brand_id="brand-1",
        queue_id="explore-1",
        version="explore-v1",
        members=(_member("q-e", EXPLORATION),),
    )
    observation = _adapted(
        "e1",
        "q-e",
        EXPLORATION,
        "艾克米 is suggested",
        geo_core_version=None,
        queue_id="explore-1",
        queue_version="explore-v1",
    )
    result = aggregate_discovery_metrics(
        observations=(observation,),
        fixed_question_sets=(_fixed_set(),),
        exploration_queues=(queue,),
        aliases={("brand-1", "alias-v1"): ALIAS},
    )

    cohort = next(item for item in result.cohorts if item.queue_id == "explore-1")
    type_stats = {item.question_type: item for item in cohort.independent_by_type}
    assert type_stats[EXPLORATION].valid == 1
    assert type_stats[EXPLORATION].by_question[0].key == "q-e"
    assert cohort.combined_fixed_baseline.denominator == 0
    assert cohort.combined_fixed_baseline.rate is None


def test_exploration_queue_rejects_geo_core_or_control_pair_metadata():
    with pytest.raises(ValueError, match="independent of geo-core and pairs"):
        ExplorationQueue(
            brand_id="brand-1",
            queue_id="explore-1",
            version="explore-v1",
            members=(
                PairMember(
                    brand_id="brand-1",
                    geo_core_version="core-v1",
                    question_id="q-e",
                    question_version="q-v1",
                    question_type=EXPLORATION,
                    scenario="consumer-needs",
                    applicable_platforms=("DeepSeek",),
                ),
            ),
        )


def test_platform_outside_published_member_scope_is_excluded_from_denominator():
    fixed = FixedQuestionSet(
        brand_id="brand-1",
        version="core-v1",
        members=(
            _member(
                "q-u",
                UNPROMPTED_BASELINE,
                applicable_platforms=("DeepSeek",),
            ),
        ),
    )
    item = _adapted(
        "outside-platform",
        "q-u",
        UNPROMPTED_BASELINE,
        "Acme 在回答中。",
        platform="Kimi",
    )

    result = aggregate_discovery_metrics(
        observations=[item],
        fixed_question_sets=(fixed,),
        aliases={("brand-1", "alias-v1"): ALIAS},
    )

    metric = result.cohorts[0].unprompted_natural_discovery
    assert metric.denominator == 0
    assert dict(metric.exclusions) == {"question_platform_not_applicable": 1}


def test_exploration_observation_outside_member_platform_scope_is_excluded():
    queue = ExplorationQueue(
        brand_id="brand-1",
        queue_id="explore-1",
        version="explore-v1",
        members=(
            _member(
                "q-e",
                EXPLORATION,
                applicable_platforms=("DeepSeek",),
            ),
        ),
    )
    item = _adapted(
        "exploration-outside-platform",
        "q-e",
        EXPLORATION,
        "Acme 在回答中。",
        platform="Kimi",
        geo_core_version=None,
        queue_id="explore-1",
        queue_version="explore-v1",
    )

    result = aggregate_discovery_metrics(
        observations=[item],
        fixed_question_sets=(_fixed_set(),),
        exploration_queues=(queue,),
        aliases={("brand-1", "alias-v1"): ALIAS},
    )

    cohort = next(item for item in result.cohorts if item.queue_id == "explore-1")
    exploration = next(
        stat for stat in cohort.independent_by_type if stat.question_type == EXPLORATION
    )
    assert exploration.valid == 0
    assert dict(exploration.exclusions) == {"question_platform_not_applicable": 1}


def test_missing_exploration_queue_version_is_kept_as_typed_exclusion():
    result = aggregate_discovery_metrics(
        observations=(
            _adapted(
                "unversioned",
                "q-e",
                EXPLORATION,
                "Acme",
                geo_core_version=None,
                queue_id="explore-1",
                queue_version=None,
            ),
        ),
        fixed_question_sets=(_fixed_set(),),
        aliases={("brand-1", "alias-v1"): ALIAS},
    )

    assert result.cohorts == ()
    assert (
        dict(result.unassigned_exclusions)["exploration_queue_missing_or_ambiguous"]
        == 1
    )
    typed = {item.question_type: item for item in result.unassigned_by_type}
    assert dict(typed[EXPLORATION].exclusions)["exploration_queue_version_missing"] == 1


def test_invalid_control_pair_does_not_remove_qualified_control_from_independent_report():
    fixed_set = FixedQuestionSet(
        brand_id="brand-1",
        version="core-v1",
        members=(
            _member("q-u", UNPROMPTED_BASELINE, pair_id="pair-1"),
            _member("q-c", BRANDED_CONTROL, pair_id="pair-2"),
        ),
    )
    result = aggregate_discovery_metrics(
        observations=(_adapted("control", "q-c", BRANDED_CONTROL, "Acme"),),
        fixed_question_sets=(fixed_set,),
        aliases={("brand-1", "alias-v1"): ALIAS},
    )

    cohort = result.cohorts[0]
    type_stats = {item.question_type: item for item in cohort.independent_by_type}
    assert type_stats[BRANDED_CONTROL].valid == 1
    assert cohort.pair_validation is not None
    assert cohort.pair_validation.pair_issues


def test_control_missing_geo_core_version_is_excluded_from_independent_report():
    result = aggregate_discovery_metrics(
        observations=(
            _adapted(
                "unversioned-control",
                "q-c",
                BRANDED_CONTROL,
                "Acme",
                geo_core_version=None,
            ),
        ),
        fixed_question_sets=(_fixed_set(),),
        aliases={("brand-1", "alias-v1"): ALIAS},
    )

    assert result.cohorts == ()
    control_stats = {
        item.question_type: item for item in result.unassigned_by_type
    }[BRANDED_CONTROL]
    assert control_stats.valid == 0
    assert dict(control_stats.exclusions) == {"geo_core_version_missing": 1}


def test_duplicate_replay_counts_once_but_conflicting_observation_id_is_excluded():
    duplicate = _adapted("same", "q-u", UNPROMPTED_BASELINE, "Acme")
    conflict = replace(
        duplicate, observation=replace(duplicate.observation, answer="Other")
    )
    result = aggregate_discovery_metrics(
        observations=(duplicate, duplicate, conflict),
        fixed_question_sets=(_fixed_set(),),
        aliases={("brand-1", "alias-v1"): ALIAS},
    )

    assert result.cohorts == ()
    assert dict(result.unassigned_exclusions)["observation_id_conflict"] == 1


def test_identical_observation_reimported_in_another_batch_counts_once():
    first = _adapted("replay", "q-u", UNPROMPTED_BASELINE, "Acme", batch_id="batch-a")
    replay = _adapted("replay", "q-u", UNPROMPTED_BASELINE, "Acme", batch_id="batch-b")
    resample = _adapted(
        "resample", "q-u", UNPROMPTED_BASELINE, "Acme", batch_id="batch-b"
    )
    result = aggregate_discovery_metrics(
        observations=(first, replay, resample),
        fixed_question_sets=(_fixed_set(),),
        aliases={("brand-1", "alias-v1"): ALIAS},
    )

    assert result.cohorts[0].unprompted_natural_discovery.denominator == 2


def test_equal_ids_from_v2_and_sqlite_are_distinct_observations():
    sqlite = _adapted("same-local-id", "q-u", UNPROMPTED_BASELINE, "Acme")
    v2 = _adapted(
        "same-local-id",
        "q-u",
        UNPROMPTED_BASELINE,
        "Acme",
        source_kind="v2",
        source="feishu",
    )
    result = aggregate_discovery_metrics(
        observations=(sqlite, v2),
        fixed_question_sets=(_fixed_set(),),
        aliases={("brand-1", "alias-v1"): ALIAS},
    )

    metric = result.cohorts[0].unprompted_natural_discovery
    assert metric.denominator == 2
    assert metric.numerator == 2


def test_missing_source_and_literal_unknown_are_distinct_id_namespaces():
    missing_source = _adapted(
        "same-id", "q-u", UNPROMPTED_BASELINE, "Acme", source=None
    )
    unknown_source = _adapted(
        "same-id", "q-u", UNPROMPTED_BASELINE, "Acme", source="unknown"
    )
    result = aggregate_discovery_metrics(
        observations=(missing_source, unknown_source),
        fixed_question_sets=(_fixed_set(),),
        aliases={("brand-1", "alias-v1"): ALIAS},
    )

    metric = result.cohorts[0].unprompted_natural_discovery
    assert metric.denominator == 2
    assert metric.numerator == 2


def test_different_payloads_with_equal_ids_from_different_sources_are_not_conflicts():
    sqlite = _adapted("same-local-id", "q-u", UNPROMPTED_BASELINE, "Acme")
    v2 = _adapted(
        "same-local-id",
        "q-u",
        UNPROMPTED_BASELINE,
        "Other",
        source_kind="v2",
        source="feishu",
    )
    result = aggregate_discovery_metrics(
        observations=(sqlite, v2),
        fixed_question_sets=(_fixed_set(),),
        aliases={("brand-1", "alias-v1"): ALIAS},
    )

    metric = result.cohorts[0].unprompted_natural_discovery
    assert metric.denominator == 2
    assert metric.numerator == 1
    assert dict(result.unassigned_exclusions).get("observation_id_conflict", 0) == 0


def test_cross_platform_aggregation_requires_explicit_set_and_keeps_platform_breakdown():
    observations = (
        _adapted("a", "q-u", UNPROMPTED_BASELINE, "Acme", platform="DeepSeek"),
        _adapted("b", "q-u", UNPROMPTED_BASELINE, "Other", platform="Kimi"),
    )
    common = {
        "observations": observations,
        "fixed_question_sets": (FixedQuestionSet(
            brand_id="brand-1",
            version="core-v1",
            members=(
                _member(
                    "q-u",
                    UNPROMPTED_BASELINE,
                    pair_id="pair-1",
                    applicable_platforms=("DeepSeek", "Kimi"),
                ),
                _member("q-b", BRANDED_BASELINE),
                _member("q-c", BRANDED_CONTROL, pair_id="pair-1"),
            ),
        ),),
        "aliases": {("brand-1", "alias-v1"): ALIAS},
    }

    separate = aggregate_discovery_metrics(**common)
    combined = aggregate_discovery_metrics(
        **common, query=DiscoveryQuery(platforms=("DeepSeek", "Kimi"))
    )

    assert len(separate.cohorts) == 2
    assert len(combined.cohorts) == 1
    assert combined.cohorts[0].unprompted_natural_discovery.denominator == 2
    platform_breakdown = combined.cohorts[0].unprompted_natural_discovery.by_platform
    assert {row.key for row in platform_breakdown} == {"DeepSeek", "Kimi"}


def test_failure_and_unknown_metadata_are_reported_as_exclusions():
    result = aggregate_discovery_metrics(
        observations=(
            _adapted("failed", "q-u", UNPROMPTED_BASELINE, "Acme", status="failed"),
            _adapted(
                "status-unknown", "q-u", UNPROMPTED_BASELINE, "Acme", status="unknown"
            ),
            _adapted(
                "unknown", "q-u", UNPROMPTED_BASELINE, "Acme", fingerprint="unknown"
            ),
            _adapted(
                "reference-only", "q-u", UNPROMPTED_BASELINE, "Other\n【引用信源】Acme"
            ),
        ),
        fixed_question_sets=(_fixed_set(),),
        aliases={("brand-1", "alias-v1"): ALIAS},
        query=DiscoveryQuery(
            start_at=datetime(2026, 10, 28, tzinfo=UTC),
            end_at=datetime(2026, 10, 29, tzinfo=UTC),
        ),
    )

    metric = next(
        cohort.unprompted_natural_discovery
        for cohort in result.cohorts
        if cohort.effective_config_fingerprint == "unknown"
    )
    assert metric.denominator == 0
    assert dict(metric.exclusions)["config_fingerprint_unknown"] == 1
    unknown_config_cohort = next(
        cohort
        for cohort in result.cohorts
        if cohort.effective_config_fingerprint == "unknown"
    )
    for empty_metric in (
        unknown_config_cohort.combined_fixed_baseline,
        unknown_config_cohort.unprompted_natural_discovery,
        unknown_config_cohort.branded_baseline,
    ):
        assert empty_metric.denominator == 0
        assert empty_metric.rate is None
    failed_metric = next(
        cohort.unprompted_natural_discovery
        for cohort in result.cohorts
        if cohort.effective_config_fingerprint == FINGERPRINT
    )
    assert failed_metric.denominator == 1
    assert failed_metric.numerator == 0
    assert dict(failed_metric.exclusions)["status_failed"] == 1
    assert dict(failed_metric.exclusions)["status_unknown"] == 1
    failed_question = next(
        item for item in failed_metric.by_question if item.key == "q-u"
    )
    failed_platform = next(
        item for item in failed_metric.by_platform if item.key == "DeepSeek"
    )
    failed_type = next(
        item
        for item in failed_metric.by_question_type
        if item.key == UNPROMPTED_BASELINE
    )
    for breakdown in (failed_question, failed_platform, failed_type):
        assert dict(breakdown.exclusions)["status_failed"] == 1
        assert dict(breakdown.exclusions)["status_unknown"] == 1
    assert result.cohorts[0].observation_window == (
        datetime(2026, 10, 28, tzinfo=UTC),
        datetime(2026, 10, 29, tzinfo=UTC),
    )


def test_manifest_question_version_mismatch_is_not_silently_counted():
    observation = _adapted(
        "old-question", "q-u", UNPROMPTED_BASELINE, "Acme", question_version="q-v0"
    )
    result = aggregate_discovery_metrics(
        observations=(observation,),
        fixed_question_sets=(_fixed_set(),),
        aliases={("brand-1", "alias-v1"): ALIAS},
    )

    metric = result.cohorts[0].unprompted_natural_discovery
    assert metric.denominator == 0
    assert dict(metric.exclusions)["question_version_mismatch"] == 1


def test_time_window_requires_a_parseable_timestamp_and_uses_half_open_bounds():
    result = aggregate_discovery_metrics(
        observations=(
            _adapted(
                "no-time",
                "q-u",
                UNPROMPTED_BASELINE,
                "Acme",
                collected_at=None,
            ),
            _adapted(
                "at-end",
                "q-u",
                UNPROMPTED_BASELINE,
                "Acme",
                collected_at="2026-10-29T00:00:00Z",
            ),
        ),
        fixed_question_sets=(_fixed_set(),),
        aliases={("brand-1", "alias-v1"): ALIAS},
        query=DiscoveryQuery(
            start_at=datetime(2026, 10, 28, tzinfo=UTC),
            end_at=datetime(2026, 10, 29, tzinfo=UTC),
        ),
    )

    assert len(result.cohorts) == 1
    metric = result.cohorts[0].unprompted_natural_discovery
    assert metric.denominator == 0
    assert dict(metric.exclusions)["collected_at_missing_or_invalid"] == 1


def test_invalid_alias_version_and_adapter_issues_are_excluded():
    result = aggregate_discovery_metrics(
        observations=(
            _adapted(
                "alias", "q-u", UNPROMPTED_BASELINE, "Acme", alias_version="alias-v0"
            ),
            _adapted(
                "adapter",
                "q-u",
                UNPROMPTED_BASELINE,
                "Acme",
                issues=("pair_id_ambiguous",),
            ),
        ),
        fixed_question_sets=(_fixed_set(),),
        aliases={("brand-1", "alias-v1"): ALIAS},
    )

    exclusions = {
        reason: count
        for cohort in result.cohorts
        for reason, count in cohort.unprompted_natural_discovery.exclusions
    }
    assert exclusions["alias_set_missing"] == 1
    included = next(
        cohort for cohort in result.cohorts if cohort.alias_version == "alias-v1"
    )
    assert included.unprompted_natural_discovery.denominator == 1
    assert dict(included.adapter_diagnostics)["pair_id_ambiguous"] == 1


def test_explicit_mock_observations_are_excluded_from_real_sample_denominators():
    result = aggregate_discovery_metrics(
        observations=(
            _adapted("mock", "q-u", UNPROMPTED_BASELINE, "Acme", is_mock=True),
        ),
        fixed_question_sets=(_fixed_set(),),
        aliases={("brand-1", "alias-v1"): ALIAS},
    )

    metric = result.cohorts[0].unprompted_natural_discovery
    assert metric.denominator == 0
    assert dict(metric.exclusions)["observation_mock"] == 1


def test_configuration_channel_and_alias_changes_remain_separate_cohorts():
    result = aggregate_discovery_metrics(
        observations=(
            _adapted("one", "q-u", UNPROMPTED_BASELINE, "Acme"),
            _adapted("two", "q-u", UNPROMPTED_BASELINE, "Acme", channel="web"),
            _adapted(
                "three",
                "q-u",
                UNPROMPTED_BASELINE,
                "Acme",
                fingerprint="sha256:v1:" + "b" * 64,
            ),
            _adapted(
                "four", "q-u", UNPROMPTED_BASELINE, "Acme", alias_version="alias-v2"
            ),
        ),
        fixed_question_sets=(_fixed_set(),),
        aliases={
            ("brand-1", "alias-v1"): ALIAS,
            ("brand-1", "alias-v2"): BrandAliasSet("brand-1", "alias-v2", ("Acme",)),
        },
    )

    assert len(result.cohorts) == 4
    assert all(
        cohort.unprompted_natural_discovery.denominator == 1
        for cohort in result.cohorts
    )


def test_same_cohort_identity_is_stable_across_reporting_windows():
    observations = (
        _adapted(
            "window-one",
            "q-u",
            UNPROMPTED_BASELINE,
            "Acme",
            collected_at="2026-10-28T12:00:00+00:00",
        ),
        _adapted(
            "window-two",
            "q-u",
            UNPROMPTED_BASELINE,
            "Other",
            collected_at="2026-10-29T12:00:00+00:00",
        ),
    )
    common = {
        "observations": observations,
        "fixed_question_sets": (_fixed_set(),),
        "aliases": {("brand-1", "alias-v1"): ALIAS},
    }

    first = aggregate_discovery_metrics(
        **common,
        query=DiscoveryQuery(
            start_at=datetime(2026, 10, 28, tzinfo=UTC),
            end_at=datetime(2026, 10, 29, tzinfo=UTC),
        ),
    ).cohorts[0]
    second = aggregate_discovery_metrics(
        **common,
        query=DiscoveryQuery(
            start_at=datetime(2026, 10, 29, tzinfo=UTC),
            end_at=datetime(2026, 10, 30, tzinfo=UTC),
        ),
    ).cohorts[0]

    assert first.cohort_id == second.cohort_id
    assert first.observation_window != second.observation_window
    assert first.unprompted_natural_discovery.denominator == 1
    assert second.unprompted_natural_discovery.denominator == 1
    assert first.unprompted_natural_discovery.numerator == 1
    assert second.unprompted_natural_discovery.numerator == 0


def test_aggregation_is_deterministic_and_does_not_mutate_inputs():
    records = [
        _adapted("one", "q-u", UNPROMPTED_BASELINE, "Acme"),
        _adapted("two", "q-b", BRANDED_BASELINE, "Other"),
    ]
    before = tuple(records)
    kwargs = {
        "observations": records,
        "fixed_question_sets": (_fixed_set(),),
        "aliases": {("brand-1", "alias-v1"): ALIAS},
    }

    assert aggregate_discovery_metrics(**kwargs) == aggregate_discovery_metrics(
        **kwargs
    )
    assert tuple(records) == before


def test_completed_observations_with_empty_answer_body_are_excluded_and_auditable():
    observations = (
        _adapted("blank", "q-u", UNPROMPTED_BASELINE, " \t\n "),
        _adapted("citation-only", "q-b", BRANDED_BASELINE, "【引用信源】Acme"),
        _adapted("candidate-only", "q-b", BRANDED_BASELINE, "【候选信源】Acme"),
    )
    original_answers = tuple(item.observation.answer for item in observations)

    result = aggregate_discovery_metrics(
        observations=observations,
        fixed_question_sets=(_fixed_set(),),
        aliases={("brand-1", "alias-v1"): ALIAS},
    )

    assert tuple(item.observation.answer for item in observations) == original_answers
    (cohort,) = result.cohorts
    metrics = (
        cohort.combined_fixed_baseline,
        cohort.unprompted_natural_discovery,
        cohort.branded_baseline,
    )
    assert tuple(dict(metric.exclusions)["answer_empty"] for metric in metrics) == (
        3,
        1,
        2,
    )
    for metric in metrics:
        assert metric.numerator == 0
        assert metric.denominator == 0
        assert metric.rate is None

    combined = cohort.combined_fixed_baseline
    for breakdown in (
        combined.by_question,
        combined.by_platform,
        combined.by_question_type,
    ):
        assert sum(row.denominator for row in breakdown) == 0
        excluded_count = sum(
            dict(row.exclusions).get("answer_empty", 0) for row in breakdown
        )
        assert excluded_count == 3


def test_compare_aggregations_recomputes_weighted_rates_and_keeps_zero_denominators_null():
    fixed_sets = (_fixed_set(),)
    aliases = {("brand-1", "alias-v1"): ALIAS}

    def aggregate(prefix, api_answers, web_answer):
        observations = [
            _adapted(
                f"{prefix}-api-{index}",
                "q-u",
                UNPROMPTED_BASELINE,
                answer,
                channel="api",
            )
            for index, answer in enumerate(api_answers)
        ]
        observations.append(
            _adapted(
                f"{prefix}-web",
                "q-u",
                UNPROMPTED_BASELINE,
                web_answer,
                channel="web",
            )
        )
        return aggregate_discovery_metrics(
            observations=observations,
            fixed_question_sets=fixed_sets,
            aliases=aliases,
        )

    before = aggregate("before", ["Acme", "Other", "Other"], "Other")
    after = aggregate("after", ["Other", "Other", "Other"], "Acme")

    compared = compare_discovery_aggregations(before, after)

    natural = compared["metrics"]["unprompted_natural_discovery"]
    assert compared["status"] == "ready"
    assert {
        key: natural["before"][key] for key in ("numerator", "denominator", "rate")
    } == {"numerator": 1, "denominator": 4, "rate": 0.25}
    assert {
        key: natural["after"][key] for key in ("numerator", "denominator", "rate")
    } == {"numerator": 1, "denominator": 4, "rate": 0.25}
    assert natural["delta_percentage_points"] == 0
    assert len(compared["cohort_ids"]) == 2

    empty = aggregate_discovery_metrics(
        observations=(
            _adapted("empty-api", "q-u", UNPROMPTED_BASELINE, " ", channel="api"),
            _adapted("empty-web", "q-u", UNPROMPTED_BASELINE, " ", channel="web"),
        ),
        fixed_question_sets=fixed_sets,
        aliases=aliases,
    )
    zero = compare_discovery_aggregations(empty, empty)
    assert zero["status"] == "insufficient_data"
    assert zero["metrics"]["unprompted_natural_discovery"]["before"]["rate"] is None
    assert zero["metrics"]["unprompted_natural_discovery"]["delta_percentage_points"] is None


def test_compare_aggregations_reports_controls_and_pair_validation_separately():
    fixed_sets = (_fixed_set(),)
    exploration_queue = ExplorationQueue(
        brand_id="brand-1",
        queue_id="explore-v1",
        version="explore-v1",
        members=(_member("q-e", EXPLORATION),),
    )
    aliases = {("brand-1", "alias-v1"): ALIAS}

    def aggregate(prefix, control_answer):
        return aggregate_discovery_metrics(
            observations=(
                _adapted(f"{prefix}-baseline", "q-u", UNPROMPTED_BASELINE, "Other"),
                _adapted(f"{prefix}-control", "q-c", BRANDED_CONTROL, control_answer),
                _adapted(
                    f"{prefix}-exploration",
                    "q-e",
                    EXPLORATION,
                    "Acme",
                    geo_core_version=None,
                    queue_id="explore-v1",
                    queue_version="explore-v1",
                ),
            ),
            fixed_question_sets=fixed_sets,
            exploration_queues=(exploration_queue,),
            aliases=aliases,
        )

    compared = compare_discovery_aggregations(
        aggregate("before", "Other"), aggregate("after", "Acme")
    )

    controls = compared["independent_by_type"][BRANDED_CONTROL]
    assert controls["before"]["numerator"] == 0
    assert controls["before"]["denominator"] == 1
    assert controls["after"]["numerator"] == 1
    assert controls["after"]["denominator"] == 1
    assert controls["after"]["by_question"] == [
        {
            "key": "q-c",
            "numerator": 1,
            "denominator": 1,
            "exclusions": [],
        }
    ]
    assert controls["after"]["by_platform"] == [
        {
            "key": "DeepSeek",
            "numerator": 1,
            "denominator": 1,
            "exclusions": [],
        }
    ]
    assert EXPLORATION not in compared["independent_by_type"]
    assert len(compared["cohort_ids"]) == 1
    assert compared["cohorts"][0]["cohort_id"] == compared["cohort_ids"][0]
    assert "explore-v1" not in compared["cohort_ids"][0]
    assert compared["metrics"]["combined_fixed_baseline"]["before"]["denominator"] == 1
    assert compared["metrics"]["combined_fixed_baseline"]["after"]["denominator"] == 1
    cohort = compared["cohorts"][0]
    assert cohort["before"]["pair_validation"]["valid_pair_count"] == 1
    assert cohort["before"]["pair_validation"]["valid_pairs"] == [
        {
            "pair_id": "pair-1",
            "baseline_question_id": "q-u",
            "baseline_question_version": "q-v1",
            "control_question_id": "q-c",
            "control_question_version": "q-v1",
        }
    ]
    assert cohort["after"]["independent_by_type"][BRANDED_CONTROL]["denominator"] == 1

    invalid_pair_set = FixedQuestionSet(
        brand_id="brand-1",
        version="core-v1",
        members=(
            _member("q-u", UNPROMPTED_BASELINE, pair_id="pair-baseline"),
            _member("q-c", BRANDED_CONTROL, pair_id="pair-control"),
        ),
    )
    invalid = aggregate_discovery_metrics(
        observations=(
            _adapted("invalid-pair-baseline", "q-u", UNPROMPTED_BASELINE, "Other"),
            _adapted("invalid-pair-control", "q-c", BRANDED_CONTROL, "Acme"),
        ),
        fixed_question_sets=(invalid_pair_set,),
        aliases=aliases,
    )
    invalid_comparison = compare_discovery_aggregations(invalid, invalid)
    invalid_validation = invalid_comparison["cohorts"][0]["before"]["pair_validation"]
    assert invalid_comparison["independent_by_type"][BRANDED_CONTROL]["before"]["denominator"] == 1
    assert invalid_validation["valid_pair_count"] == 0
    assert invalid_validation["pair_issues"]


def test_compare_aggregations_rejects_cohort_set_mismatch():
    fixed_sets = (_fixed_set(),)
    aliases = {("brand-1", "alias-v1"): ALIAS}
    before = aggregate_discovery_metrics(
        observations=(
            _adapted("before-api", "q-u", UNPROMPTED_BASELINE, "Acme", channel="api"),
        ),
        fixed_question_sets=fixed_sets,
        aliases=aliases,
    )
    after = aggregate_discovery_metrics(
        observations=(
            _adapted("after-web", "q-u", UNPROMPTED_BASELINE, "Acme", channel="web"),
        ),
        fixed_question_sets=fixed_sets,
        aliases=aliases,
    )

    assert compare_discovery_aggregations(before, after) == {
        "status": "not_comparable",
        "reason_codes": ["cohort_set_mismatch"],
    }


def test_compare_aggregations_rejects_same_cohorts_with_swapped_position_configs():
    aggregation = aggregate_discovery_metrics(
        observations=(
            _adapted("position-q1", "q-u", UNPROMPTED_BASELINE, "Acme"),
        ),
        fixed_question_sets=(_fixed_set(),),
        aliases={("brand-1", "alias-v1"): ALIAS},
    )
    before_positions = {
        ("q1", "v1", UNPROMPTED_BASELINE, "DeepSeek", 0): (
            "api", "config-A", "alias-v1"
        ),
        ("q2", "v1", UNPROMPTED_BASELINE, "DeepSeek", 0): (
            "api", "config-B", "alias-v1"
        ),
    }
    after_positions = {
        ("q1", "v1", UNPROMPTED_BASELINE, "DeepSeek", 0): (
            "api", "config-B", "alias-v1"
        ),
        ("q2", "v1", UNPROMPTED_BASELINE, "DeepSeek", 0): (
            "api", "config-A", "alias-v1"
        ),
    }

    result = compare_discovery_aggregations(
        aggregation,
        aggregation,
        before_positions=before_positions,
        after_positions=after_positions,
    )

    assert result == {
        "status": "not_comparable",
        "reason_codes": ["position_configuration_mismatch"],
    }

"""发现指标领域分类和固定题集配对校验。"""

from dataclasses import replace

import pytest

from core.discovery_metrics import (
    BRANDED_BASELINE,
    BRANDED_CONTROL,
    EXPLORATION,
    UNPROMPTED_BASELINE,
    NormalizedObservation,
    PairMember,
    classify_observation,
    validate_control_pairs,
)

VALID_FINGERPRINT = "sha256:v1:" + "a" * 64


def observation(**changes: object) -> NormalizedObservation:
    values: dict[str, object] = {
        "observation_id": "obs-1",
        "brand_id": "brand-1",
        "question_id": "question-1",
        "question_version": "qv-1",
        "question_type": UNPROMPTED_BASELINE,
        "status": "completed",
        "answer": "回答正文包含赫璞HEPU。",
        "platform": "deepseek",
        "channel": "api",
        "geo_core_version": "1",
        "exploration_queue_id": "exploration-1",
        "exploration_queue_version": "1",
        "alias_version": "alias-1",
        "effective_config_fingerprint": VALID_FINGERPRINT,
        "pair_id": None,
    }
    values.update(changes)
    return NormalizedObservation(**values)  # type: ignore[arg-type]


def member(
    question_id: str,
    question_type: str,
    pair_id: str | None = "pair-1",
    *,
    brand_id: str | None = "brand-1",
    geo_core_version: str | None = "1",
    question_version: str | None = "qv-1",
    scenario: str = "consumer-needs",
    applicable_platforms: tuple[str, ...] = ("deepseek",),
) -> PairMember:
    return PairMember(
        brand_id=brand_id,
        geo_core_version=geo_core_version,
        question_id=question_id,
        question_version=question_version,
        question_type=question_type,
        scenario=scenario,
        applicable_platforms=applicable_platforms,
        pair_id=pair_id,
    )


def reasons(eligibility) -> set[str]:
    return set(eligibility.reasons)


def test_unprompted_baseline_is_eligible_and_reuses_answer_body():
    classified = classify_observation(
        observation(answer="赫璞HEPU 在正文中。\n【引用信源】\n- 赫璞HEPU")
    )

    assert classified.answer_body == "赫璞HEPU 在正文中。"
    assert classified.general_valid
    assert classified.baseline_metric.status == "eligible"
    assert classified.baseline_metric.reasons == ()
    assert classified.control_independent.status == "not_applicable"
    assert classified.exploration_independent.status == "not_applicable"


def test_branded_baseline_is_only_in_the_baseline_metric_scope():
    classified = classify_observation(observation(question_type=BRANDED_BASELINE))

    assert classified.baseline_metric.status == "eligible"
    assert classified.control_independent.status == "not_applicable"
    assert classified.exploration_independent.status == "not_applicable"


def test_pair_member_rejects_missing_scenario_and_invalid_platform_scope():
    with pytest.raises(ValueError, match="scenario"):
        member("q-1", UNPROMPTED_BASELINE, scenario=" ")

    with pytest.raises(ValueError, match="applicable_platforms"):
        member("q-1", UNPROMPTED_BASELINE, applicable_platforms=())

    with pytest.raises(ValueError, match="applicable_platforms"):
        member(
            "q-1",
            UNPROMPTED_BASELINE,
            applicable_platforms=("deepseek", "deepseek"),
        )


@pytest.mark.parametrize("status", ["completed", "success"])
def test_explicit_success_statuses_are_accepted(status: str):
    classified = classify_observation(observation(status=status))
    assert classified.general_valid
    assert classified.baseline_metric.status == "eligible"


@pytest.mark.parametrize(
    ("status", "expected_reason"),
    [
        (None, "status_missing"),
        ("", "status_missing"),
        ("unknown", "status_unknown"),
        ("mystery", "status_unknown"),
        ("failed", "status_failed"),
        ("partial", "status_partial"),
        ("timeout", "status_timeout"),
        ("cancelled", "status_cancelled"),
        ("interrupted", "status_interrupted"),
        ("dry-run", "status_not_completed"),
        ("completed ", "status_unknown"),
    ],
)
def test_non_success_statuses_have_specific_reasons(
    status: str | None, expected_reason: str
):
    classified = classify_observation(observation(status=status))
    assert not classified.general_valid
    assert expected_reason in classified.general_exclusion_reasons
    assert classified.baseline_metric.status == "ineligible"


@pytest.mark.parametrize(
    ("question_type", "expected_reason"),
    [
        (None, "question_type_missing"),
        ("", "question_type_invalid"),
        ("  ", "question_type_invalid"),
        ("unknown", "question_type_unknown"),
        ("other", "question_type_invalid"),
    ],
)
def test_unclassifiable_question_type_makes_all_scopes_ineligible(
    question_type: str | None, expected_reason: str
):
    classified = classify_observation(observation(question_type=question_type))

    assert classified.general_valid
    for scope in (
        classified.baseline_metric,
        classified.control_independent,
        classified.exploration_independent,
    ):
        assert scope.status == "ineligible"
        assert scope.reasons == (expected_reason,)


def test_general_exclusions_accumulate_and_are_sorted():
    classified = classify_observation(
        observation(
            observation_id=None,
            brand_id=None,
            question_id=None,
            platform=None,
            status=None,
            answer="  【候选信源】\n- empty body",
        )
    )

    assert not classified.general_valid
    assert classified.general_exclusion_reasons == tuple(
        sorted(
            {
                "answer_empty",
                "brand_id_missing",
                "observation_id_missing",
                "platform_missing",
                "question_id_missing",
                "status_missing",
            }
        )
    )
    assert reasons(classified.baseline_metric) >= set(
        classified.general_exclusion_reasons
    )


def test_scope_metadata_exclusions_accumulate():
    classified = classify_observation(
        observation(
            question_version=None,
            geo_core_version="unknown",
            alias_version=None,
            channel=None,
            effective_config_fingerprint=None,
        )
    )

    assert classified.general_valid
    assert classified.baseline_metric.status == "ineligible"
    assert set(classified.baseline_metric.reasons) == {
        "alias_version_missing",
        "channel_missing",
        "config_fingerprint_missing",
        "geo_core_version_unknown",
        "question_version_missing",
    }
    assert classified.control_independent.status == "not_applicable"
    assert classified.exploration_independent.status == "not_applicable"


@pytest.mark.parametrize(
    ("question_type", "type_reason"),
    [
        (None, "question_type_missing"),
        ("unknown", "question_type_unknown"),
        ("invalid", "question_type_invalid"),
    ],
)
def test_unclassifiable_type_preserves_only_shared_scope_reasons(
    question_type: str | None, type_reason: str
):
    classified = classify_observation(
        observation(
            question_type=question_type,
            alias_version=None,
            channel=None,
            effective_config_fingerprint=None,
            geo_core_version=None,
            exploration_queue_id=None,
            exploration_queue_version=None,
        )
    )
    expected = {
        type_reason,
        "alias_version_missing",
        "channel_missing",
        "config_fingerprint_missing",
    }

    for scope in (
        classified.baseline_metric,
        classified.control_independent,
        classified.exploration_independent,
    ):
        assert scope.status == "ineligible"
        assert set(scope.reasons) == expected
    assert "geo_core_version_missing" not in classified.exploration_independent.reasons
    assert "exploration_queue_missing" not in classified.baseline_metric.reasons


def test_unknown_question_version_has_a_distinct_reason():
    classified = classify_observation(observation(question_version="unknown"))
    assert "question_version_unknown" in reasons(classified.baseline_metric)
    assert "question_version_missing" not in reasons(classified.baseline_metric)


def test_missing_geo_core_version_has_a_distinct_reason():
    classified = classify_observation(observation(geo_core_version=None))
    assert "geo_core_version_missing" in reasons(classified.baseline_metric)


def test_exploration_uses_its_own_queue_without_geo_core():
    classified = classify_observation(
        observation(
            question_type=EXPLORATION,
            geo_core_version=None,
            exploration_queue_id="exploration-brand-1",
            exploration_queue_version="2",
        )
    )

    assert classified.exploration_independent.status == "eligible"
    assert classified.exploration_independent.reasons == ()
    assert classified.baseline_metric.status == "not_applicable"
    assert classified.control_independent.status == "not_applicable"


@pytest.mark.parametrize(
    ("queue_id", "queue_version", "expected"),
    [
        (None, "1", {"exploration_queue_missing"}),
        ("exploration-1", None, {"exploration_queue_version_missing"}),
        ("exploration-1", "unknown", {"exploration_queue_version_unknown"}),
    ],
)
def test_exploration_queue_requirements_are_explicit(
    queue_id: str | None, queue_version: str | None, expected: set[str]
):
    classified = classify_observation(
        observation(
            question_type=EXPLORATION,
            geo_core_version=None,
            exploration_queue_id=queue_id,
            exploration_queue_version=queue_version,
        )
    )
    assert classified.exploration_independent.status == "ineligible"
    assert expected <= reasons(classified.exploration_independent)


@pytest.mark.parametrize(
    ("fingerprint", "expected"),
    [
        (None, "config_fingerprint_missing"),
        ("unknown", "config_fingerprint_unknown"),
        ("sha256:v1:abc", "config_fingerprint_invalid"),
    ],
)
def test_config_fingerprint_must_be_known_and_canonical(
    fingerprint: str | None, expected: str
):
    classified = classify_observation(
        observation(effective_config_fingerprint=fingerprint)
    )
    assert expected in reasons(classified.baseline_metric)


def test_config_fingerprint_accepts_uppercase_hex():
    classified = classify_observation(
        observation(effective_config_fingerprint="sha256:v1:" + "A" * 64)
    )
    assert classified.baseline_metric.status == "eligible"


def test_alias_version_unknown_is_distinct_from_missing():
    classified = classify_observation(observation(alias_version="unknown"))
    assert "alias_version_unknown" in reasons(classified.baseline_metric)
    assert "alias_version_missing" not in reasons(classified.baseline_metric)


def test_control_independent_eligibility_does_not_depend_on_pair_validity():
    classified = classify_observation(
        observation(question_type=BRANDED_CONTROL, pair_id=None)
    )
    assert classified.control_independent.status == "eligible"
    assert classified.baseline_metric.status == "not_applicable"


def test_branded_control_requires_geo_core_version():
    classified = classify_observation(
        observation(question_type=BRANDED_CONTROL, geo_core_version=None)
    )

    assert classified.control_independent.status == "ineligible"
    assert classified.control_independent.reasons == ("geo_core_version_missing",)


def test_valid_pair_is_checked_from_manifest_even_without_observations():
    result = validate_control_pairs(
        [
            member("baseline-1", UNPROMPTED_BASELINE),
            member("control-1", BRANDED_CONTROL),
        ]
    )

    assert len(result.valid_pairs) == 1
    assert result.valid_pairs[0].pair_id == "pair-1"
    assert result.pair_issues == ()
    assert result.member_issues == ()


def test_unprompted_baseline_can_have_no_pair_id():
    result = validate_control_pairs([member("baseline-1", UNPROMPTED_BASELINE, None)])
    assert result == validate_control_pairs([])


def test_control_without_pair_id_is_a_member_issue():
    result = validate_control_pairs([member("control-1", BRANDED_CONTROL, None)])
    assert result.valid_pairs == ()
    assert result.pair_issues == ()
    assert result.member_issues[0].reasons == ("pair_id_missing",)


@pytest.mark.parametrize(
    ("field", "value", "question_type", "expected_reason"),
    [
        ("question_id", None, UNPROMPTED_BASELINE, "pair_question_id_missing"),
        (
            "question_version",
            None,
            UNPROMPTED_BASELINE,
            "pair_question_version_missing",
        ),
        ("question_id", None, "unsupported", "pair_question_id_missing"),
        (
            "question_version",
            None,
            "unsupported",
            "pair_question_version_missing",
        ),
    ],
)
def test_missing_member_identity_prevents_valid_pair(
    field: str, value: str | None, question_type: str, expected_reason: str
):
    baseline = replace(member("baseline-1", question_type), **{field: value})
    result = validate_control_pairs([baseline, member("control-1", BRANDED_CONTROL)])

    assert result.valid_pairs == ()
    assert any(
        issue.pair_id == "pair-1" and expected_reason in issue.reasons
        for issue in result.member_issues
    )
    if question_type == "unsupported":
        assert "pair_question_type_invalid" in result.pair_issues[0].reasons


def test_missing_pair_endpoint_is_reported():
    result = validate_control_pairs([member("baseline-1", UNPROMPTED_BASELINE)])
    assert result.valid_pairs == ()
    assert result.pair_issues[0].reasons == ("pair_endpoint_missing",)
    assert result.pair_issues[0].pair_id == "pair-1"


def test_multiple_distinct_endpoints_have_a_dedicated_reason():
    result = validate_control_pairs(
        [
            member("baseline-1", UNPROMPTED_BASELINE),
            member("baseline-2", UNPROMPTED_BASELINE),
            member("control-1", BRANDED_CONTROL),
        ]
    )
    assert result.valid_pairs == ()
    assert result.pair_issues[0].reasons == ("pair_duplicate_endpoint",)


def test_exact_duplicate_member_is_not_misreported_as_duplicate_endpoint():
    baseline = member("baseline-1", UNPROMPTED_BASELINE)
    result = validate_control_pairs(
        [baseline, baseline, member("control-1", BRANDED_CONTROL)]
    )

    assert result.valid_pairs == ()
    assert all(
        "pair_duplicate_endpoint" not in issue.reasons for issue in result.pair_issues
    )
    assert result.member_issues[0].reasons == ("pair_member_duplicate",)
    assert result.member_issues[0].occurrences == 2


def test_same_member_reused_across_pair_ids_invalidates_both_pairs():
    baseline = member("baseline-1", UNPROMPTED_BASELINE)
    second_pair_baseline = replace(baseline, pair_id="pair-2")
    controls = [
        member("control-1", BRANDED_CONTROL),
        member("control-2", BRANDED_CONTROL, "pair-2"),
    ]
    result = validate_control_pairs([baseline, second_pair_baseline, *controls])

    assert result.valid_pairs == ()
    reuse_issues = [
        i for i in result.member_issues if "pair_member_reused" in i.reasons
    ]
    assert {issue.pair_id for issue in reuse_issues} == {"pair-1", "pair-2"}
    assert all(issue.related_pair_ids == ("pair-1", "pair-2") for issue in reuse_issues)


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("brand_id", "brand-2", "pair_brand_mismatch"),
        ("geo_core_version", "2", "pair_geo_core_version_mismatch"),
    ],
)
def test_pair_id_is_checked_globally_for_brand_and_release_mismatch(
    field: str, value: str, reason: str
):
    control = member("control-1", BRANDED_CONTROL, **{field: value})
    result = validate_control_pairs(
        [member("baseline-1", UNPROMPTED_BASELINE), control]
    )

    assert result.valid_pairs == ()
    assert reason in result.pair_issues[0].reasons


def test_invalid_question_type_with_pair_id_is_reported():
    result = validate_control_pairs(
        [
            member("baseline-1", UNPROMPTED_BASELINE),
            member("control-1", "unsupported"),
        ]
    )
    assert result.valid_pairs == ()
    assert "pair_question_type_invalid" in result.pair_issues[0].reasons


def test_pair_reasons_can_coexist_and_are_sorted_stably():
    result = validate_control_pairs(
        [
            member("baseline-1", UNPROMPTED_BASELINE, brand_id=None),
            member("control-1", BRANDED_CONTROL, geo_core_version=None),
        ]
    )
    pair_reasons = result.pair_issues[0].reasons
    assert pair_reasons == tuple(sorted(pair_reasons))
    assert "pair_brand_mismatch" in pair_reasons
    assert "pair_geo_core_version_mismatch" in pair_reasons


def test_classification_is_deterministic_and_does_not_mutate_input():
    source = observation(
        question_version=None, alias_version="unknown", status="failed"
    )
    before = source

    first = classify_observation(source)
    second = classify_observation(source)

    assert source == before
    assert first == second
    assert first.general_exclusion_reasons == tuple(
        sorted(first.general_exclusion_reasons)
    )


def test_pair_validation_is_deterministic_and_does_not_mutate_input():
    members = [
        member("baseline-1", UNPROMPTED_BASELINE),
        member("control-1", BRANDED_CONTROL),
    ]
    before = members.copy()

    assert validate_control_pairs(members) == validate_control_pairs(members)
    assert members == before

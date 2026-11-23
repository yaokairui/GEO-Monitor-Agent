"""Release snapshots are consumed as immutable metric domain inputs."""

import hashlib
import json
from pathlib import Path

import pytest

from core.discovery_metric_aggregation import (
    aggregate_discovery_metrics_from_registry,
    discovery_metrics_inputs_from_registry,
)
from core.discovery_metrics import (
    BRANDED_CONTROL,
    EXPLORATION,
    UNPROMPTED_BASELINE,
    NormalizedObservation,
)
from core.discovery_metrics_adapters import (
    ObservationAdapterResult,
    ObservationProvenance,
)
from core.discovery_metrics_registry import (
    DiscoveryMetricsRegistryError,
    load_discovery_metrics_registry,
)

BRAND_IDS = ("hepu", "hongdetang", "mediste")
FINGERPRINT = "sha256:v1:" + "a" * 64
RELEASE_POINTERS = {
    "geo_core": "active_geo_core_version",
    "exploration_queue": "active_exploration_queue_version",
    "alias": "active_alias_version",
}


def _write_registry(tmp_path: Path, releases: dict[str, dict[str, object]]):
    release_root = tmp_path / "discovery_metrics_releases"
    brands = []
    for brand_id in BRAND_IDS:
        brand_record: dict[str, object] = {"brand_id": brand_id}
        for release_type, payload in releases.items():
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
            snapshot_path = release_root / brand_id / release_type / f"{version}.json"
            snapshot_path.parent.mkdir(parents=True, exist_ok=True)
            snapshot_path.write_bytes(raw)
            brand_record[RELEASE_POINTERS[release_type]] = {
                "version": version,
                "snapshot_sha256": hashlib.sha256(raw).hexdigest(),
            }
        for field in RELEASE_POINTERS.values():
            brand_record.setdefault(field, None)
        brands.append(brand_record)

    registry_path = tmp_path / "discovery_metrics_registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "registry_revision": "test-revision",
                "brands": brands,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return registry_path


def _member(
    question_id: str,
    question_type: str,
    *,
    pair_id: str | None = None,
    platforms: list[str] | None = None,
):
    return {
        "question_id": question_id,
        "question_version": "q-v1",
        "question_type": question_type,
        "scenario": "consumer-needs",
        "applicable_platforms": platforms or ["DeepSeek"],
        "pair_id": pair_id,
    }


def _alias_payload():
    return {
        "published_at": "2026-10-01T00:00:00+00:00",
        "aliases": [
            {
                "value": "HEPU",
                "source": "brand-approved",
                "review_status": "approved",
                "effective_at": "2026-09-01T00:00:00+00:00",
            }
        ],
    }


def _observation(
    *,
    observation_id: str,
    question_id: str,
    question_type: str,
    platform: str = "DeepSeek",
    geo_core_version: str | None = None,
    queue_id: str | None = None,
    queue_version: str | None = None,
) -> ObservationAdapterResult:
    normalized = NormalizedObservation(
        observation_id=observation_id,
        brand_id="hepu",
        question_id=question_id,
        question_version="q-v1",
        question_type=question_type,
        status="completed",
        answer="回答中提及 HEPU。",
        platform=platform,
        channel="api",
        geo_core_version=geo_core_version,
        exploration_queue_id=queue_id,
        exploration_queue_version=queue_version,
        alias_version="alias-v1",
        effective_config_fingerprint=FINGERPRINT,
    )
    return ObservationAdapterResult(
        normalized,
        ObservationProvenance(
            source_kind="sqlite_runtime",
            source="test",
            source_record_id=observation_id,
            external_id=None,
            local_observation_id=observation_id,
            batch_id="batch-1",
            job_id=None,
            collected_at_raw="2026-10-29T00:00:00+00:00",
            is_mock=False,
        ),
        (),
    )


def _complete_payloads():
    return {
        "geo_core": {
            "question_set_id": "geo-core",
            "members": [
                _member("q-u", UNPROMPTED_BASELINE, pair_id="pair-1"),
                _member("q-c", BRANDED_CONTROL, pair_id="pair-1"),
            ],
        },
        "exploration_queue": {
            "queue_id": "hepu-exploration",
            "members": [_member("q-e", EXPLORATION)],
        },
        "alias": _alias_payload(),
    }


def _add_history_release(tmp_path, version, question_id):
    envelope = {
        "schema_version": 1,
        "brand_id": "hepu",
        "release_type": "geo_core",
        "version": version,
        "snapshot": {
            "question_set_id": "geo-core",
            "members": [_member(question_id, UNPROMPTED_BASELINE)],
        },
    }
    encoded = json.dumps(
        envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    relative_path = f"hepu/geo_core/{version}.json"
    snapshot_path = tmp_path / "discovery_metrics_releases" / relative_path
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot_path.write_bytes(encoded)
    history_path = tmp_path / "discovery_metrics_release_history.json"
    history = {"schema_version": 1, "releases": []}
    if history_path.exists():
        history = json.loads(history_path.read_text(encoding="utf-8"))
    history["releases"].append(
        {
            "brand_id": "hepu",
            "release_type": "geo_core",
            "version": version,
            "path": relative_path,
            "snapshot_sha256": hashlib.sha256(encoded).hexdigest(),
        }
    )
    history_path.write_text(json.dumps(history), encoding="utf-8")


def test_validated_snapshots_map_to_domain_inputs_and_preserve_public_registry_shape(
    tmp_path,
):
    registry = load_discovery_metrics_registry(
        _write_registry(tmp_path, _complete_payloads())
    )

    inputs = discovery_metrics_inputs_from_registry(registry, brand_id="hepu")

    assert inputs.fixed_question_set.brand_id == "hepu"
    assert inputs.fixed_question_set.version == "geo_core-v1"
    baseline, control = inputs.fixed_question_set.members
    assert (baseline.question_id, baseline.question_version) == ("q-u", "q-v1")
    assert baseline.scenario == "consumer-needs"
    assert baseline.applicable_platforms == ("DeepSeek",)
    assert control.pair_id == "pair-1"
    assert inputs.exploration_queues[0].brand_id == "hepu"
    assert inputs.exploration_queues[0].version == "exploration_queue-v1"
    assert inputs.exploration_queues[0].members[0].geo_core_version is None
    assert inputs.aliases[("hepu", "alias-v1")].aliases == ("HEPU",)
    assert set(registry.to_dict()) == {
        "schema_version",
        "registry_revision",
        "status",
        "brands",
    }


def test_release_payload_accessor_returns_detached_manifest_data(tmp_path):
    registry = load_discovery_metrics_registry(
        _write_registry(tmp_path, _complete_payloads())
    )
    first_read = registry.release_snapshot("hepu", "geo_core")
    first_read["members"][0]["question_id"] = "tampered"

    second_read = registry.release_snapshot("hepu", "geo_core")

    assert second_read["members"][0]["question_id"] == "q-u"


def test_new_exploration_release_does_not_change_geo_core_snapshot_or_metrics(
    tmp_path,
):
    before_root = tmp_path / "before"
    after_root = tmp_path / "after"
    before_payloads = _complete_payloads()
    after_payloads = _complete_payloads()
    after_payloads["exploration_queue"] = {
        "queue_id": "hepu-exploration-v2",
        "members": [_member("q-e-v2", EXPLORATION)],
    }

    before_registry_path = _write_registry(before_root, before_payloads)
    after_registry_path = _write_registry(after_root, after_payloads)
    after_registry_data = json.loads(after_registry_path.read_text(encoding="utf-8"))
    exploration_envelope_path = (
        after_root
        / "discovery_metrics_releases"
        / "hepu"
        / "exploration_queue"
        / "exploration_queue-v1.json"
    )
    exploration_envelope = json.loads(
        exploration_envelope_path.read_text(encoding="utf-8")
    )
    exploration_envelope["version"] = "exploration_queue-v2"
    exploration_snapshot = json.dumps(
        exploration_envelope,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    exploration_v2_path = exploration_envelope_path.with_name(
        "exploration_queue-v2.json"
    )
    exploration_v2_path.write_bytes(exploration_snapshot)
    hepu_record = next(
        brand for brand in after_registry_data["brands"] if brand["brand_id"] == "hepu"
    )
    hepu_record["active_exploration_queue_version"] = {
        "version": "exploration_queue-v2",
        "snapshot_sha256": hashlib.sha256(exploration_snapshot).hexdigest(),
    }
    after_registry_path.write_text(
        json.dumps(after_registry_data, ensure_ascii=False),
        encoding="utf-8",
    )

    before_registry = load_discovery_metrics_registry(before_registry_path)
    after_registry = load_discovery_metrics_registry(after_registry_path)
    before_geo_core_path = (
        before_root
        / "discovery_metrics_releases"
        / "hepu"
        / "geo_core"
        / "geo_core-v1.json"
    )
    after_geo_core_path = (
        after_root
        / "discovery_metrics_releases"
        / "hepu"
        / "geo_core"
        / "geo_core-v1.json"
    )
    assert before_geo_core_path.read_bytes() == after_geo_core_path.read_bytes()

    before_inputs = discovery_metrics_inputs_from_registry(
        before_registry, brand_id="hepu"
    )
    after_inputs = discovery_metrics_inputs_from_registry(
        after_registry, brand_id="hepu"
    )
    assert before_inputs.fixed_question_set == after_inputs.fixed_question_set
    assert before_inputs.fixed_question_set.version == "geo_core-v1"
    assert tuple(
        (member.question_id, member.question_version)
        for member in before_inputs.fixed_question_set.members
    ) == tuple(
        (member.question_id, member.question_version)
        for member in after_inputs.fixed_question_set.members
    )
    assert before_inputs.exploration_queues[0].version == "exploration_queue-v1"
    assert after_inputs.exploration_queues[0].version == "exploration_queue-v2"
    assert (
        before_inputs.exploration_queues[0].members
        != after_inputs.exploration_queues[0].members
    )

    def aggregate(registry, exploration_question_id, queue_id, queue_version):
        return aggregate_discovery_metrics_from_registry(
            registry=registry,
            brand_id="hepu",
            observations=[
                _observation(
                    observation_id="fixed-observation",
                    question_id="q-u",
                    question_type=UNPROMPTED_BASELINE,
                    geo_core_version="geo_core-v1",
                ),
                _observation(
                    observation_id="exploration-observation",
                    question_id=exploration_question_id,
                    question_type=EXPLORATION,
                    queue_id=queue_id,
                    queue_version=queue_version,
                ),
            ],
        )

    before_result = aggregate(
        before_registry,
        "q-e",
        "hepu-exploration",
        "exploration_queue-v1",
    )
    after_result = aggregate(
        after_registry,
        "q-e-v2",
        "hepu-exploration-v2",
        "exploration_queue-v2",
    )
    before_fixed = next(
        cohort for cohort in before_result.cohorts if cohort.queue_id == "geo-core"
    )
    after_fixed = next(
        cohort for cohort in after_result.cohorts if cohort.queue_id == "geo-core"
    )
    assert before_fixed == after_fixed
    assert (
        after_fixed.combined_fixed_baseline.numerator,
        after_fixed.combined_fixed_baseline.denominator,
    ) == (1, 1)
    assert all(
        cohort.combined_fixed_baseline.denominator == 0
        for cohort in after_result.cohorts
        if cohort.queue_id == "hepu-exploration-v2"
    )


def test_exploration_snapshot_is_consumed_without_geo_core_release(tmp_path):
    registry = load_discovery_metrics_registry(
        _write_registry(
            tmp_path,
            {
                "exploration_queue": _complete_payloads()["exploration_queue"],
                "alias": _alias_payload(),
            },
        )
    )

    result = aggregate_discovery_metrics_from_registry(
        registry=registry,
        brand_id="hepu",
        observations=[
            _observation(
                observation_id="exploration-1",
                question_id="q-e",
                question_type=EXPLORATION,
                queue_id="hepu-exploration",
                queue_version="exploration_queue-v1",
            )
        ],
    )

    cohort = result.cohorts[0]
    exploration = next(
        stat for stat in cohort.independent_by_type if stat.question_type == EXPLORATION
    )
    assert exploration.valid == 1
    assert exploration.mentioned == 1
    assert cohort.combined_fixed_baseline.denominator == 0
    assert cohort.combined_fixed_baseline.rate is None


def test_fixed_observation_is_unassigned_when_only_exploration_is_published(tmp_path):
    registry = load_discovery_metrics_registry(
        _write_registry(
            tmp_path,
            {
                "exploration_queue": _complete_payloads()["exploration_queue"],
                "alias": _alias_payload(),
            },
        )
    )

    result = aggregate_discovery_metrics_from_registry(
        registry=registry,
        brand_id="hepu",
        observations=[
            _observation(
                observation_id="fixed-unpublished",
                question_id="q-u",
                question_type=UNPROMPTED_BASELINE,
                geo_core_version="unknown",
            )
        ],
    )

    assert result.cohorts == ()
    assert dict(result.unassigned_exclusions)["geo_core_not_published"] == 1


def test_registry_aggregation_excludes_observation_outside_member_platform_scope(
    tmp_path,
):
    registry_path = _write_registry(tmp_path, _complete_payloads())
    registry = load_discovery_metrics_registry(registry_path)
    snapshot_path = (
        tmp_path
        / "discovery_metrics_releases"
        / "hepu"
        / "geo_core"
        / "geo_core-v1.json"
    )
    snapshot_before = snapshot_path.read_bytes()
    public_registry_before = registry.to_dict()

    result = aggregate_discovery_metrics_from_registry(
        registry=registry,
        brand_id="hepu",
        observations=[
            _observation(
                observation_id="outside-platform",
                question_id="q-u",
                question_type=UNPROMPTED_BASELINE,
                platform="Kimi",
                geo_core_version="geo_core-v1",
            )
        ],
    )

    cohort = next(cohort for cohort in result.cohorts if cohort.queue_id == "geo-core")
    assert cohort.combined_fixed_baseline.denominator == 0
    assert cohort.combined_fixed_baseline.numerator == 0
    assert (
        dict(cohort.unprompted_natural_discovery.exclusions)[
            "question_platform_not_applicable"
        ]
        == 1
    )
    assert snapshot_path.read_bytes() == snapshot_before
    assert registry.to_dict() == public_registry_before


def test_unpublished_registry_does_not_return_invented_zero_metrics(tmp_path):
    registry = load_discovery_metrics_registry(_write_registry(tmp_path, {}))

    with pytest.raises(ValueError, match="no published discovery release"):
        aggregate_discovery_metrics_from_registry(
            registry=registry,
            brand_id="hepu",
            observations=[],
        )


def test_historical_and_active_question_sets_form_distinct_cohorts(tmp_path):
    registry_path = _write_registry(tmp_path, _complete_payloads())
    _add_history_release(tmp_path, "geo_core-v0", "q-old")
    registry = load_discovery_metrics_registry(registry_path)

    result = aggregate_discovery_metrics_from_registry(
        registry=registry,
        brand_id="hepu",
        observations=(
            _observation(
                observation_id="old-observation",
                question_id="q-old",
                question_type=UNPROMPTED_BASELINE,
                geo_core_version="geo_core-v0",
            ),
            _observation(
                observation_id="current-observation",
                question_id="q-u",
                question_type=UNPROMPTED_BASELINE,
                geo_core_version="geo_core-v1",
            ),
        ),
    )

    fixed = [
        cohort
        for cohort in result.cohorts
        if cohort.queue_id == "geo-core"
    ]
    assert {cohort.queue_version for cohort in fixed} == {"geo_core-v0", "geo_core-v1"}
    assert {cohort.combined_fixed_baseline.denominator for cohort in fixed} == {1}
    assert {member[0] for cohort in fixed for member in cohort.member_questions} >= {
        "q-old",
        "q-u",
    }


@pytest.mark.parametrize(
    ("release_type", "payload"),
    [
        (
            "geo_core",
            {
                "question_set_id": "geo-core",
                "members": [
                    {
                        **_member("q-u", UNPROMPTED_BASELINE),
                        "applicable_platforms": [],
                    }
                ],
            },
        ),
        (
            "geo_core",
            {
                "question_set_id": "geo-core",
                "members": [
                    {
                        key: value
                        for key, value in _member("q-u", UNPROMPTED_BASELINE).items()
                        if key != "scenario"
                    }
                ],
            },
        ),
        (
            "exploration_queue",
            {
                "queue_id": "queue-v1",
                "members": [_member("q-e", EXPLORATION, pair_id="pair-1")],
            },
        ),
        (
            "alias",
            {
                "published_at": "2026-10-01T00:00:00+00:00",
                "aliases": [
                    {
                        "value": "HEPU",
                        "source": "brand-approved",
                        "review_status": "pending",
                        "effective_at": "2026-09-01T00:00:00+00:00",
                    }
                ],
            },
        ),
        (
            "alias",
            {
                "published_at": "2026-10-01T00:00:00+00:00",
                "aliases": [
                    {
                        "value": "HEPU",
                        "source": "brand-approved",
                        "review_status": "approved",
                        "effective_at": "2026-10-02T00:00:00+00:00",
                    }
                ],
            },
        ),
    ],
)
def test_registry_rejects_invalid_release_type_payloads(
    tmp_path, release_type, payload
):
    registry_path = _write_registry(tmp_path, {release_type: payload})
    registry = load_discovery_metrics_registry(registry_path)

    with pytest.raises(DiscoveryMetricsRegistryError):
        registry.release_snapshot("hepu", release_type)

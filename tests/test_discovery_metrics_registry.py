import hashlib
import json
from dataclasses import FrozenInstanceError

import pytest

from core.discovery_metrics_registry import (
    DiscoveryMetricsRegistryError,
    load_discovery_metrics_registry,
)

BRAND_IDS = ("hepu", "hongdetang", "mediste")
RELEASE_TYPES = {
    "active_geo_core_version": "geo_core",
    "active_exploration_queue_version": "exploration_queue",
    "active_alias_version": "alias",
}


def _registry_payload():
    return {
        "schema_version": 1,
        "registry_revision": "1",
        "brands": [
            {
                "brand_id": brand_id,
                "active_geo_core_version": None,
                "active_exploration_queue_version": None,
                "active_alias_version": None,
            }
            for brand_id in BRAND_IDS
        ],
    }


def _write_registry(path, payload):
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _write_release(root, brand_id, release_type, version, snapshot=None):
    if snapshot is None:
        member = {
            "question_id": "stable-question",
            "question_version": "1",
            "question_type": (
                "exploration" if release_type == "exploration_queue" else "unprompted_baseline"
            ),
            "scenario": "consumer-needs",
            "applicable_platforms": ["DeepSeek"],
            "pair_id": None,
        }
        if release_type == "geo_core":
            snapshot = {"question_set_id": "geo-core", "members": [member]}
        elif release_type == "exploration_queue":
            snapshot = {"queue_id": "test-queue", "members": [member]}
        else:
            snapshot = {
                "published_at": "2026-10-30T00:00:00Z",
                "aliases": [
                    {
                        "value": "approved-alias",
                        "source": "approval-reference",
                        "review_status": "approved",
                        "effective_at": "2026-10-30T00:00:00Z",
                    }
                ],
            }
    document = {
        "schema_version": 1,
        "brand_id": brand_id,
        "release_type": release_type,
        "version": version,
        "snapshot": snapshot,
    }
    canonical = json.dumps(
        document, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    digest = hashlib.sha256(canonical).hexdigest()
    path = root / brand_id / release_type / f"{version}.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(canonical)
    return path, {"version": version, "snapshot_sha256": digest}


def test_loads_repository_registry_with_all_publications_explicitly_unpublished():
    registry = load_discovery_metrics_registry()

    assert registry.schema_version == 1
    assert registry.registry_revision == "1"
    assert tuple(brand.brand_id for brand in registry.brands) == BRAND_IDS
    assert registry.status == "not_published"
    assert all(
        brand.active_geo_core_version is None
        and brand.active_exploration_queue_version is None
        and brand.active_alias_version is None
        for brand in registry.brands
    )


def test_registry_values_are_immutable_and_payload_is_a_detached_copy(tmp_path):
    source = _write_registry(tmp_path / "registry.json", _registry_payload())
    registry = load_discovery_metrics_registry(source)
    payload = registry.to_dict()
    payload["brands"].clear()

    assert len(registry.brands) == len(BRAND_IDS)
    with pytest.raises(FrozenInstanceError):
        registry.registry_revision = "2"


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda payload: payload.update(schema_version=True), "schema_version"),
        (lambda payload: payload.update(schema_version=2), "schema_version"),
        (lambda payload: payload.update(registry_revision=" "), "registry_revision"),
        (lambda payload: payload["brands"].append(payload["brands"][0]), "duplicate"),
        (
            lambda payload: payload["brands"][0].update(brand_id="other"),
            "unknown brand",
        ),
        (
            lambda payload: payload["brands"][0].update(active_alias_version=3),
            "active_alias_version",
        ),
        (
            lambda payload: payload["brands"][0].update(
                active_geo_core_version="unknown"
            ),
            "active_geo_core_version",
        ),
        (lambda payload: payload.update(unexpected=True), "unexpected"),
    ],
)
def test_rejects_invalid_registry_contract(tmp_path, mutate, message):
    payload = _registry_payload()
    mutate(payload)
    source = _write_registry(tmp_path / "registry.json", payload)

    with pytest.raises(DiscoveryMetricsRegistryError, match=message):
        load_discovery_metrics_registry(source)


def test_missing_and_malformed_registry_fail_closed(tmp_path):
    with pytest.raises(DiscoveryMetricsRegistryError, match="cannot read"):
        load_discovery_metrics_registry(tmp_path / "missing.json")

    source = tmp_path / "registry.json"
    source.write_text("{invalid", encoding="utf-8")
    with pytest.raises(DiscoveryMetricsRegistryError, match="invalid JSON"):
        load_discovery_metrics_registry(source)


@pytest.mark.parametrize(("pointer_field", "release_type"), RELEASE_TYPES.items())
def test_active_version_requires_a_matching_release_snapshot(
    tmp_path, pointer_field, release_type
):
    payload = _registry_payload()
    payload["brands"][0][pointer_field] = {
        "version": "v1",
        "snapshot_sha256": "0" * 64,
    }
    source = _write_registry(tmp_path / "registry.json", payload)

    with pytest.raises(DiscoveryMetricsRegistryError, match="snapshot"):
        load_discovery_metrics_registry(source)


@pytest.mark.parametrize(("pointer_field", "release_type"), RELEASE_TYPES.items())
def test_matching_immutable_release_snapshot_is_accepted(
    tmp_path, pointer_field, release_type
):
    payload = _registry_payload()
    root = tmp_path / "discovery_metrics_releases"
    _, pointer = _write_release(root, "hepu", release_type, "v1")
    payload["brands"][0][pointer_field] = pointer
    source = _write_registry(tmp_path / "registry.json", payload)

    registry = load_discovery_metrics_registry(source)

    brand = next(item for item in registry.brands if item.brand_id == "hepu")
    assert getattr(brand, pointer_field).to_dict() == pointer
    assert registry.status == "versions_configured"


@pytest.mark.parametrize(
    ("release_changes", "message"),
    [
        ({"brand_id": "mediste"}, "brand"),
        ({"release_type": "alias"}, "type"),
        ({"version": "v2"}, "version"),
        ({"snapshot": {"entries": [{"id": "modified"}]}}, "digest"),
    ],
)
def test_release_identity_or_content_must_match_the_active_pointer(
    tmp_path, release_changes, message
):
    payload = _registry_payload()
    root = tmp_path / "discovery_metrics_releases"
    release_path, pointer = _write_release(root, "hepu", "geo_core", "v1")
    document = json.loads(release_path.read_text(encoding="utf-8"))
    document.update(release_changes)
    release_path.write_text(json.dumps(document), encoding="utf-8")
    payload["brands"][0]["active_geo_core_version"] = pointer
    source = _write_registry(tmp_path / "registry.json", payload)

    with pytest.raises(DiscoveryMetricsRegistryError, match="snapshot"):
        load_discovery_metrics_registry(source)


def test_non_null_version_string_is_not_a_published_pointer(tmp_path):
    payload = _registry_payload()
    payload["brands"][0]["active_geo_core_version"] = "v1"
    source = _write_registry(tmp_path / "registry.json", payload)

    with pytest.raises(DiscoveryMetricsRegistryError, match="active_geo_core_version"):
        load_discovery_metrics_registry(source)


def test_unknown_version_cannot_reference_a_release_snapshot(tmp_path):
    payload = _registry_payload()
    payload["brands"][0]["active_geo_core_version"] = {
        "version": "unknown",
        "snapshot_sha256": "0" * 64,
    }
    source = _write_registry(tmp_path / "registry.json", payload)

    with pytest.raises(DiscoveryMetricsRegistryError, match="version"):
        load_discovery_metrics_registry(source)


def test_release_version_cannot_escape_snapshot_directory(tmp_path):
    payload = _registry_payload()
    payload["brands"][0]["active_geo_core_version"] = {
        "version": "../v1",
        "snapshot_sha256": "0" * 64,
    }
    source = _write_registry(tmp_path / "registry.json", payload)

    with pytest.raises(DiscoveryMetricsRegistryError, match="version"):
        load_discovery_metrics_registry(source)


def test_registry_loader_does_not_modify_source_file(tmp_path):
    payload = _registry_payload()
    source = _write_registry(tmp_path / "registry.json", payload)
    original = source.read_bytes()

    load_discovery_metrics_registry(source)

    assert source.read_bytes() == original


def _history_member(question_id):
    return {
        "question_id": question_id,
        "question_version": "1",
        "question_type": "unprompted_baseline",
        "scenario": "consumer-needs",
        "applicable_platforms": ["DeepSeek"],
        "pair_id": None,
    }


def _write_catalog_release(root, version, question_id, *, path=None):
    envelope = {
        "schema_version": 1,
        "brand_id": "hepu",
        "release_type": "geo_core",
        "version": version,
        "snapshot": {
            "question_set_id": "geo-core",
            "members": [_history_member(question_id)],
        },
    }
    raw = json.dumps(
        envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    relative_path = path or f"hepu/geo_core/{version}.json"
    snapshot_path = root / "discovery_metrics_releases" / relative_path
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot_path.write_bytes(raw)
    return {
        "brand_id": "hepu",
        "release_type": "geo_core",
        "version": version,
        "path": relative_path,
        "snapshot_sha256": hashlib.sha256(raw).hexdigest(),
    }


def _activate_geo_core_release(tmp_path, members, *, version="geo-v1"):
    source = _write_registry(tmp_path / "registry.json", _registry_payload())
    envelope = {
        "schema_version": 1,
        "brand_id": "hepu",
        "release_type": "geo_core",
        "version": version,
        "snapshot": {"question_set_id": "geo-core", "members": members},
    }
    raw = json.dumps(
        envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    release_path = (
        tmp_path / "discovery_metrics_releases" / "hepu" / "geo_core" / f"{version}.json"
    )
    release_path.parent.mkdir(parents=True, exist_ok=True)
    release_path.write_bytes(raw)
    registry_data = json.loads(source.read_text(encoding="utf-8"))
    hepu = next(brand for brand in registry_data["brands"] if brand["brand_id"] == "hepu")
    hepu["active_geo_core_version"] = {
        "version": version,
        "snapshot_sha256": hashlib.sha256(raw).hexdigest(),
    }
    source.write_text(json.dumps(registry_data), encoding="utf-8")
    return source


def _activate_exploration_release(tmp_path, members, *, version="queue-v1"):
    source = _write_registry(tmp_path / "registry.json", _registry_payload())
    _, pointer = _write_release(
        tmp_path / "discovery_metrics_releases",
        "hepu",
        "exploration_queue",
        version,
        snapshot={"queue_id": "exploration-test", "members": members},
    )
    registry_data = json.loads(source.read_text(encoding="utf-8"))
    hepu = next(brand for brand in registry_data["brands"] if brand["brand_id"] == "hepu")
    hepu["active_exploration_queue_version"] = pointer
    source.write_text(json.dumps(registry_data), encoding="utf-8")
    return source


def _paired_members(*, baseline_id="baseline", control_id="control", pair_id="pair-1"):
    baseline = _history_member(baseline_id)
    baseline["pair_id"] = pair_id
    control = {
        **_history_member(control_id),
        "question_type": "branded_control",
        "pair_id": pair_id,
    }
    return [baseline, control]


def _load_active_geo_core(source):
    return load_discovery_metrics_registry(source).release_snapshot(
        "hepu", "geo_core"
    )


def _load_active_exploration(source):
    return load_discovery_metrics_registry(source).release_snapshot(
        "hepu", "exploration_queue"
    )


def _exploration_member(question_id, *, platforms=None, question_version="1"):
    return {
        "question_id": question_id,
        "question_version": question_version,
        "question_type": "exploration",
        "scenario": "consumer-needs",
        "applicable_platforms": platforms or ["DeepSeek"],
        "pair_id": None,
    }


@pytest.mark.parametrize(
    "platform", ["DeepSeek", "豆包", "Kimi", "元宝", "千问", "文心一言"]
)
def test_geo_core_accepts_each_supported_platform(tmp_path, platform):
    member = _history_member("question-1")
    member["applicable_platforms"] = [platform]

    source = _activate_geo_core_release(tmp_path, [member])

    assert _load_active_geo_core(source)["members"][0]["applicable_platforms"] == [
        platform
    ]


def test_geo_core_rejects_unsupported_platform(tmp_path):
    member = _history_member("question-1")
    member["applicable_platforms"] = ["Unsupported Chat"]
    source = _activate_geo_core_release(tmp_path, [member])

    with pytest.raises(DiscoveryMetricsRegistryError, match="unsupported platforms"):
        _load_active_geo_core(source)


def test_geo_core_rejects_platforms_that_duplicate_after_trimming(tmp_path):
    member = _history_member("question-1")
    member["applicable_platforms"] = ["DeepSeek", " DeepSeek "]
    source = _activate_geo_core_release(tmp_path, [member])

    with pytest.raises(DiscoveryMetricsRegistryError, match="unique known platform"):
        _load_active_geo_core(source)


def test_geo_core_rejects_duplicate_question_membership(tmp_path):
    members = [_history_member("question-1"), _history_member("question-1")]
    members[1]["question_version"] = "2"
    source = _activate_geo_core_release(tmp_path, members)

    with pytest.raises(DiscoveryMetricsRegistryError, match="duplicate question_id"):
        _load_active_geo_core(source)


def test_geo_core_accepts_complete_one_to_one_control_pair(tmp_path):
    source = _activate_geo_core_release(tmp_path, _paired_members())

    assert len(_load_active_geo_core(source)["members"]) == 2


def test_exploration_rejects_unsupported_platform(tmp_path):
    source = _activate_exploration_release(
        tmp_path,
        [_exploration_member("explore-1", platforms=["Unsupported Chat"])],
    )

    with pytest.raises(DiscoveryMetricsRegistryError, match="unsupported platforms"):
        _load_active_exploration(source)


def test_exploration_rejects_duplicate_platforms_after_trimming(tmp_path):
    source = _activate_exploration_release(
        tmp_path,
        [_exploration_member("explore-1", platforms=["DeepSeek", " DeepSeek "])],
    )

    with pytest.raises(DiscoveryMetricsRegistryError, match="unique known platform"):
        _load_active_exploration(source)


def test_exploration_rejects_duplicate_question_membership(tmp_path):
    source = _activate_exploration_release(
        tmp_path,
        [
            _exploration_member("explore-1"),
            _exploration_member("explore-1", question_version="2"),
        ],
    )

    with pytest.raises(DiscoveryMetricsRegistryError, match="duplicate question_id"):
        _load_active_exploration(source)


def test_exploration_accepts_distinct_question_membership(tmp_path):
    source = _activate_exploration_release(
        tmp_path,
        [_exploration_member("explore-1"), _exploration_member("explore-2")],
    )

    assert [
        member["question_id"] for member in _load_active_exploration(source)["members"]
    ] == ["explore-1", "explore-2"]


@pytest.mark.parametrize(
    "members",
    [
        [_paired_members()[1]],
        [_paired_members()[0]],
        _paired_members()
        + [{**_history_member("baseline-2"), "pair_id": "pair-1"}],
        _paired_members() + [_paired_members()[1] | {"question_id": "control-2"}],
        [
            _paired_members()[0],
            _paired_members()[1] | {"pair_id": "pair-2", "question_id": "control-2"},
        ],
    ],
    ids=[
        "control-without-baseline",
        "baseline-without-control",
        "duplicate-baseline-endpoint",
        "duplicate-control-endpoint",
        "mismatched-pair-ids",
    ],
)
def test_geo_core_rejects_incomplete_or_ambiguous_control_pairs(tmp_path, members):
    source = _activate_geo_core_release(tmp_path, members)

    with pytest.raises(DiscoveryMetricsRegistryError, match="invalid control pairing"):
        _load_active_geo_core(source)


@pytest.mark.parametrize(
    ("review_status", "effective_at", "message"),
    [
        ("pending", "2026-10-30T00:00:00Z", "must be approved"),
        ("approved", "2026-10-31T00:00:00Z", "later than published_at"),
    ],
)
def test_alias_release_still_rejects_unapproved_or_future_aliases(
    tmp_path, review_status, effective_at, message
):
    source = _write_registry(tmp_path / "registry.json", _registry_payload())
    alias_snapshot = {
        "published_at": "2026-10-30T00:00:00Z",
        "aliases": [
            {
                "value": "hepu",
                "source": "approval-reference",
                "review_status": review_status,
                "effective_at": effective_at,
            }
        ],
    }
    _, pointer = _write_release(
        tmp_path / "discovery_metrics_releases",
        "hepu",
        "alias",
        "alias-v1",
        snapshot=alias_snapshot,
    )
    registry_data = json.loads(source.read_text(encoding="utf-8"))
    hepu = next(brand for brand in registry_data["brands"] if brand["brand_id"] == "hepu")
    hepu["active_alias_version"] = pointer
    source.write_text(json.dumps(registry_data), encoding="utf-8")

    with pytest.raises(DiscoveryMetricsRegistryError, match=message):
        load_discovery_metrics_registry(source).release_snapshot("hepu", "alias")


def _write_history(root, releases):
    (root / "discovery_metrics_release_history.json").write_text(
        json.dumps({"schema_version": 1, "releases": releases}),
        encoding="utf-8",
    )


def test_history_catalog_and_active_pointer_share_exact_version_index(tmp_path):
    source = _write_registry(tmp_path / "registry.json", _registry_payload())
    old_release = _write_catalog_release(tmp_path, "geo-v1", "old-question")
    active_release = _write_catalog_release(tmp_path, "geo-v2", "new-question")
    registry_data = json.loads(source.read_text(encoding="utf-8"))
    hepu = next(brand for brand in registry_data["brands"] if brand["brand_id"] == "hepu")
    hepu["active_geo_core_version"] = {
        "version": "geo-v2",
        "snapshot_sha256": active_release["snapshot_sha256"],
    }
    source.write_text(json.dumps(registry_data), encoding="utf-8")
    _write_history(tmp_path, [old_release, active_release])

    registry = load_discovery_metrics_registry(source)

    assert registry.release_versions("hepu", "geo_core") == ("geo-v1", "geo-v2")
    assert registry.release_snapshot("hepu", "geo_core", "geo-v1")["members"][0][
        "question_id"
    ] == "old-question"
    assert registry.release_snapshot("hepu", "geo_core", "geo-v2")["members"][0][
        "question_id"
    ] == "new-question"
    assert registry.release_snapshot("hepu", "geo_core")["members"][0][
        "question_id"
    ] == "new-question"


def test_history_digest_conflict_with_active_pointer_fails_closed(tmp_path):
    source = _write_registry(tmp_path / "registry.json", _registry_payload())
    active_release = _write_catalog_release(tmp_path, "geo-v2", "active-question")
    registry_data = json.loads(source.read_text(encoding="utf-8"))
    hepu = next(brand for brand in registry_data["brands"] if brand["brand_id"] == "hepu")
    hepu["active_geo_core_version"] = {
        "version": "geo-v2",
        "snapshot_sha256": active_release["snapshot_sha256"],
    }
    source.write_text(json.dumps(registry_data), encoding="utf-8")
    conflict = _write_catalog_release(
        tmp_path,
        "geo-v2",
        "different-question",
        path="hepu/geo_core/revised/geo-v2.json",
    )
    _write_history(tmp_path, [conflict])

    with pytest.raises(DiscoveryMetricsRegistryError, match="conflicts"):
        load_discovery_metrics_registry(source)


def test_duplicate_history_identity_and_escaping_path_fail_closed(tmp_path):
    source = _write_registry(tmp_path / "registry.json", _registry_payload())
    release = _write_catalog_release(tmp_path, "geo-v1", "old-question")
    _write_history(tmp_path, [release, release])

    with pytest.raises(DiscoveryMetricsRegistryError, match="duplicate"):
        load_discovery_metrics_registry(source)

    _write_history(tmp_path, [{**release, "path": "../../outside.json"}])
    with pytest.raises(DiscoveryMetricsRegistryError, match="path"):
        load_discovery_metrics_registry(source)


def test_empty_history_catalog_and_null_active_pointers_are_unpublished(tmp_path):
    source = _write_registry(tmp_path / "registry.json", _registry_payload())
    _write_history(tmp_path, [])

    registry = load_discovery_metrics_registry(source)

    assert registry.status == "not_published"
    assert registry.release_versions("hepu", "geo_core") == ()

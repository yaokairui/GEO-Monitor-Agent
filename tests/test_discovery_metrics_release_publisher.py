import hashlib
import io
import json
from pathlib import Path

import pytest

import scripts.publish_discovery_metrics_release as publisher
from core.discovery_metrics_registry import load_discovery_metrics_registry

BRAND_IDS = ("hepu", "hongdetang", "mediste")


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


def _make_config(tmp_path, *, history=True):
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "discovery_metrics_registry.json").write_text(
        json.dumps(_registry_payload(), indent=2) + "\n", encoding="utf-8"
    )
    if history:
        (config_dir / "discovery_metrics_release_history.json").write_text(
            json.dumps({"schema_version": 1, "releases": []}, indent=2) + "\n",
            encoding="utf-8",
        )
    return config_dir


def _geo_core_manifest():
    return {
        "question_set_id": "geo-core",
        "members": [
            {
                "question_id": "question-1",
                "question_version": "1",
                "question_type": "unprompted_baseline",
                "scenario": "consumer-needs",
                "applicable_platforms": ["DeepSeek"],
                "pair_id": None,
            }
        ],
    }


def _alias_manifest():
    return {
        "published_at": "2026-10-30T00:00:00Z",
        "aliases": [
            {
                "value": "example-alias",
                "source": "approval-reference",
                "review_status": "approved",
                "effective_at": "2026-10-30T00:00:00Z",
            }
        ],
    }


def _write_manifest(tmp_path, payload, *, raw=None):
    path = tmp_path / "manifest.json"
    path.write_bytes(
        raw
        if raw is not None
        else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    )
    return path


def _plan(config_dir, manifest, *, release_type="geo_core", version="geo-v1"):
    return publisher.build_publish_plan(
        brand_id="hepu",
        release_type=release_type,
        version=version,
        manifest_path=manifest,
        config_dir=config_dir,
    )


def test_dry_run_validates_candidate_without_changing_config(tmp_path):
    config_dir = _make_config(tmp_path)
    manifest = _write_manifest(tmp_path, _geo_core_manifest())
    registry_path = config_dir / "discovery_metrics_registry.json"
    history_path = config_dir / "discovery_metrics_release_history.json"
    before = (registry_path.read_bytes(), history_path.read_bytes())
    stdout = io.StringIO()
    stderr = io.StringIO()

    result = publisher.main(
        [
            "--brand",
            "hepu",
            "--type",
            "geo_core",
            "--version",
            "geo-v1",
            "--manifest",
            str(manifest),
        ],
        config_dir=config_dir,
        stdout=stdout,
        stderr=stderr,
    )

    assert result == 0
    assert stderr.getvalue() == ""
    report = json.loads(stdout.getvalue())
    assert report["status"] == "dry_run_validated"
    assert report["written"] is False
    assert report["registry_validated"] is True
    assert report["item_count"] == 1
    assert (registry_path.read_bytes(), history_path.read_bytes()) == before
    assert not (config_dir / "discovery_metrics_releases").exists()
    assert not (config_dir / ".discovery_metrics_publish").exists()


def test_alias_dry_run_uses_alias_registry_schema(tmp_path):
    config_dir = _make_config(tmp_path)
    manifest = _write_manifest(tmp_path, _alias_manifest())

    plan = _plan(config_dir, manifest, release_type="alias", version="alias-v1")

    envelope = json.loads(plan.snapshot_bytes)
    assert envelope["snapshot"] == _alias_manifest()
    assert plan.snapshot_sha256 == hashlib.sha256(plan.snapshot_bytes).hexdigest()
    assert plan.item_count == 1


def test_canonical_digest_is_stable_and_semantic_values_are_normalized(tmp_path):
    config_dir = _make_config(tmp_path)
    manifest_payload = _geo_core_manifest()
    member = manifest_payload["members"][0]
    member["question_id"] = " question-1 "
    member["scenario"] = " consumer-needs "
    member["applicable_platforms"] = [" DeepSeek "]
    manifest = _write_manifest(tmp_path, manifest_payload)

    first = _plan(config_dir, manifest)
    second = _plan(config_dir, manifest)

    assert first.snapshot_bytes == second.snapshot_bytes
    assert first.snapshot_sha256 == second.snapshot_sha256
    assert first.payload["members"][0]["question_id"] == "question-1"
    assert first.payload["members"][0]["scenario"] == "consumer-needs"
    assert first.payload["members"][0]["applicable_platforms"] == ["DeepSeek"]


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (
            b'{"question_set_id":"geo-core","question_set_id":"geo-core","members":[]}',
            "duplicate JSON key",
        ),
        (b'{"question_set_id": NaN}', "invalid JSON constant"),
    ],
)
def test_manifest_parser_rejects_duplicate_keys_and_nonstandard_constants(
    tmp_path, raw, message
):
    config_dir = _make_config(tmp_path)
    manifest = _write_manifest(tmp_path, {}, raw=raw)

    with pytest.raises(publisher.ReleasePublisherError, match=message):
        _plan(config_dir, manifest)


@pytest.mark.parametrize(
    ("brand_id", "release_type", "version", "message"),
    [
        ("other", "geo_core", "geo-v1", "unsupported brand"),
        ("hepu", "exploration_queue", "queue-v1", "unsupported release type"),
        ("hepu", "geo_core", "../escape", "version is invalid"),
        ("hepu", "geo_core", "unknown", "version is invalid"),
    ],
)
def test_publish_args_reject_unknown_brand_type_and_version(
    brand_id, release_type, version, message
):
    with pytest.raises(publisher.ReleasePublisherError, match=message):
        publisher._validate_publish_args(brand_id, release_type, version)


def test_candidate_rejects_invalid_geo_core_semantics(tmp_path):
    config_dir = _make_config(tmp_path)
    payload = _geo_core_manifest()
    payload["members"][0]["applicable_platforms"] = ["Unsupported Platform"]
    manifest = _write_manifest(tmp_path, payload)

    with pytest.raises(
        publisher.DiscoveryMetricsRegistryError, match="unsupported platforms"
    ):
        _plan(config_dir, manifest)


def test_candidate_rejects_incomplete_control_pair(tmp_path):
    config_dir = _make_config(tmp_path)
    payload = {
        "question_set_id": "geo-core",
        "members": [
            {
                **_geo_core_manifest()["members"][0],
                "question_type": "branded_control",
                "pair_id": "pair-1",
            }
        ],
    }
    manifest = _write_manifest(tmp_path, payload)

    with pytest.raises(
        publisher.DiscoveryMetricsRegistryError, match="invalid control pairing"
    ):
        _plan(config_dir, manifest)


def test_publish_rejects_existing_snapshot_path_even_without_history_entry(tmp_path):
    config_dir = _make_config(tmp_path)
    existing = (
        config_dir / "discovery_metrics_releases" / "hepu" / "geo_core" / "geo-v1.json"
    )
    existing.parent.mkdir(parents=True)
    existing.write_text("{}", encoding="utf-8")
    manifest = _write_manifest(tmp_path, _geo_core_manifest())

    with pytest.raises(publisher.ReleasePublisherError, match="path already exists"):
        _plan(config_dir, manifest)


def test_cli_write_in_temporary_config_updates_release_history_and_pointer(tmp_path):
    config_dir = _make_config(tmp_path)
    manifest = _write_manifest(tmp_path, _geo_core_manifest())
    stdout = io.StringIO()
    stderr = io.StringIO()

    result = publisher.main(
        [
            "--brand",
            "hepu",
            "--type",
            "geo_core",
            "--version",
            "geo-v1",
            "--manifest",
            str(manifest),
            "--write",
        ],
        config_dir=config_dir,
        stdout=stdout,
        stderr=stderr,
    )

    assert result == 0
    assert stderr.getvalue() == ""
    assert json.loads(stdout.getvalue())["status"] == "published"
    registry = load_discovery_metrics_registry(
        config_dir / "discovery_metrics_registry.json"
    )
    assert registry.status == "versions_configured"
    assert (
        registry.release_snapshot("hepu", "geo_core")["members"][0]["question_id"]
        == "question-1"
    )
    history = json.loads(
        (config_dir / "discovery_metrics_release_history.json").read_text(
            encoding="utf-8"
        )
    )
    assert len(history["releases"]) == 1
    assert not (config_dir / ".discovery_metrics_publish" / "journal.json").exists()


def test_same_version_cannot_be_published_twice_even_with_same_digest(tmp_path):
    config_dir = _make_config(tmp_path)
    manifest = _write_manifest(tmp_path, _geo_core_manifest())
    first = _plan(config_dir, manifest)
    with publisher._exclusive_publish_lock(config_dir):
        publisher.publish_transaction(first)

    with pytest.raises(
        publisher.ReleasePublisherError, match="identity already exists"
    ):
        _plan(config_dir, manifest)


def test_replacement_failure_rolls_back_snapshot_history_and_registry(
    tmp_path, monkeypatch
):
    config_dir = _make_config(tmp_path)
    manifest = _write_manifest(tmp_path, _geo_core_manifest())
    plan = _plan(config_dir, manifest)
    registry_path = config_dir / "discovery_metrics_registry.json"
    history_path = config_dir / "discovery_metrics_release_history.json"
    original_registry = registry_path.read_bytes()
    original_history = history_path.read_bytes()
    real_install = publisher._install_replacement
    failed = False

    def fail_registry_once(stage_path, target, expected_old_bytes):
        nonlocal failed
        if target == registry_path and not failed:
            failed = True
            raise OSError("injected registry replacement failure")
        return real_install(stage_path, target, expected_old_bytes)

    monkeypatch.setattr(publisher, "_install_replacement", fail_registry_once)
    with (
        publisher._exclusive_publish_lock(config_dir),
        pytest.raises(publisher.ReleasePublisherError, match="rolled back"),
    ):
        publisher.publish_transaction(plan)

    assert registry_path.read_bytes() == original_registry
    assert history_path.read_bytes() == original_history
    assert not (
        config_dir / "discovery_metrics_releases" / "hepu" / "geo_core" / "geo-v1.json"
    ).exists()
    assert not (config_dir / ".discovery_metrics_publish" / "journal.json").exists()


def test_crash_after_snapshot_install_is_recovered_on_next_write(tmp_path, monkeypatch):
    class SimulatedCrash(BaseException):
        pass

    config_dir = _make_config(tmp_path)
    manifest = _write_manifest(tmp_path, _geo_core_manifest())
    plan = _plan(config_dir, manifest)
    real_write_journal = publisher._write_journal

    def crash_after_snapshot(journal_path, journal):
        if journal.get("last_step") == "snapshot":
            raise SimulatedCrash
        return real_write_journal(journal_path, journal)

    monkeypatch.setattr(publisher, "_write_journal", crash_after_snapshot)
    with publisher._exclusive_publish_lock(config_dir), pytest.raises(SimulatedCrash):
        publisher.publish_transaction(plan)
    snapshot = (
        config_dir / "discovery_metrics_releases" / "hepu" / "geo_core" / "geo-v1.json"
    )
    assert snapshot.exists()

    monkeypatch.setattr(publisher, "_write_journal", real_write_journal)
    with publisher._exclusive_publish_lock(config_dir):
        assert publisher.recover_pending_transaction(config_dir) is True

    assert not snapshot.exists()
    assert not (config_dir / ".discovery_metrics_publish" / "journal.json").exists()
    assert (
        json.loads(
            (config_dir / "discovery_metrics_release_history.json").read_text(
                encoding="utf-8"
            )
        )["releases"]
        == []
    )


def test_crash_after_journal_before_transaction_directory_is_recovered(
    tmp_path, monkeypatch
):
    class SimulatedCrash(BaseException):
        pass

    config_dir = _make_config(tmp_path)
    manifest = _write_manifest(tmp_path, _geo_core_manifest())
    plan = _plan(config_dir, manifest)
    real_write_journal = publisher._write_journal

    def crash_after_journal(journal_path, journal):
        real_write_journal(journal_path, journal)
        raise SimulatedCrash

    monkeypatch.setattr(publisher, "_write_journal", crash_after_journal)
    with publisher._exclusive_publish_lock(config_dir), pytest.raises(SimulatedCrash):
        publisher.publish_transaction(plan)

    state_dir = config_dir / ".discovery_metrics_publish"
    assert (state_dir / "journal.json").is_file()
    assert list((state_dir / "transactions").iterdir()) == []

    monkeypatch.setattr(publisher, "_write_journal", real_write_journal)
    with publisher._exclusive_publish_lock(config_dir):
        assert publisher.recover_pending_transaction(config_dir) is True
    assert not (state_dir / "journal.json").exists()
    assert not any((state_dir / "transactions").iterdir())


def test_crash_before_journal_leaves_safe_empty_transaction_directory(
    tmp_path, monkeypatch
):
    class SimulatedCrash(BaseException):
        pass

    config_dir = _make_config(tmp_path)
    manifest = _write_manifest(tmp_path, _geo_core_manifest())
    plan = _plan(config_dir, manifest)
    real_write_journal = publisher._write_journal

    def crash_before_journal(journal_path, journal):
        raise SimulatedCrash

    monkeypatch.setattr(publisher, "_write_journal", crash_before_journal)
    with publisher._exclusive_publish_lock(config_dir), pytest.raises(SimulatedCrash):
        publisher.publish_transaction(plan)

    state_dir = config_dir / ".discovery_metrics_publish"
    assert not (state_dir / "journal.json").exists()
    assert list((state_dir / "transactions").iterdir()) == []

    monkeypatch.setattr(publisher, "_write_journal", real_write_journal)
    with publisher._exclusive_publish_lock(config_dir):
        assert publisher.recover_pending_transaction(config_dir) is False
    assert not (state_dir / "transactions").exists()


def test_crash_during_staging_is_recovered_without_target_changes(
    tmp_path, monkeypatch
):
    class SimulatedCrash(BaseException):
        pass

    config_dir = _make_config(tmp_path)
    manifest = _write_manifest(tmp_path, _geo_core_manifest())
    plan = _plan(config_dir, manifest)
    registry_path = config_dir / "discovery_metrics_registry.json"
    history_path = config_dir / "discovery_metrics_release_history.json"
    before = (registry_path.read_bytes(), history_path.read_bytes())
    real_write_staged = publisher._write_staged_file
    writes = 0

    def crash_after_first_stage(path, content):
        nonlocal writes
        real_write_staged(path, content)
        writes += 1
        if writes == 1:
            raise SimulatedCrash

    monkeypatch.setattr(publisher, "_write_staged_file", crash_after_first_stage)
    with publisher._exclusive_publish_lock(config_dir), pytest.raises(SimulatedCrash):
        publisher.publish_transaction(plan)

    monkeypatch.setattr(publisher, "_write_staged_file", real_write_staged)
    with publisher._exclusive_publish_lock(config_dir):
        assert publisher.recover_pending_transaction(config_dir) is True

    assert (registry_path.read_bytes(), history_path.read_bytes()) == before
    assert not (
        config_dir / "discovery_metrics_releases" / "hepu" / "geo_core" / "geo-v1.json"
    ).exists()


def test_journal_schema_version_rejects_boolean(tmp_path):
    config_dir = _make_config(tmp_path)
    state_dir = config_dir / ".discovery_metrics_publish"
    state_dir.mkdir()
    journal_path = state_dir / "journal.json"
    journal_path.write_text(
        json.dumps(
            {
                "schema_version": True,
                "transaction_id": "0" * 32,
                "status": "prepared",
                "brand_id": "hepu",
                "release_type": "geo_core",
                "version": "geo-v1",
                "operations": [],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(publisher.ReleasePublisherError, match="journal is invalid"):
        publisher._read_journal(journal_path)


def _symlink_or_skip(link: Path, target: Path, *, target_is_directory=False):
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symbolic links are unavailable: {exc}")


def test_release_tree_rejects_symlinked_snapshot_parent(tmp_path):
    config_dir = _make_config(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    release_root = config_dir / "discovery_metrics_releases"
    release_root.mkdir()
    _symlink_or_skip(release_root / "hepu", outside, target_is_directory=True)
    manifest = _write_manifest(tmp_path, _geo_core_manifest())

    with pytest.raises(publisher.ReleasePublisherError, match="symbolic link"):
        _plan(config_dir, manifest)


def test_publisher_state_and_journal_symlinks_are_rejected(tmp_path):
    config_dir = _make_config(tmp_path)
    external_state = tmp_path / "external-state"
    external_state.mkdir()
    state_link = config_dir / ".discovery_metrics_publish"
    _symlink_or_skip(state_link, external_state, target_is_directory=True)
    with pytest.raises(publisher.ReleasePublisherError, match="symbolic link"):
        publisher._has_pending_transaction(config_dir)

    state_link.unlink()
    state_link.mkdir()
    external_journal = tmp_path / "external-journal.json"
    external_journal.write_text("{}", encoding="utf-8")
    _symlink_or_skip(state_link / "journal.json", external_journal)
    with (
        publisher._exclusive_publish_lock(config_dir),
        pytest.raises(publisher.ReleasePublisherError, match="symbolic link"),
    ):
        publisher.recover_pending_transaction(config_dir)


def test_recovery_removes_empty_transaction_directory_without_journal(tmp_path):
    config_dir = _make_config(tmp_path)
    transactions_dir = config_dir / ".discovery_metrics_publish" / "transactions"
    transactions_dir.mkdir(parents=True)

    with publisher._exclusive_publish_lock(config_dir):
        assert publisher.recover_pending_transaction(config_dir) is False

    assert not transactions_dir.exists()


def test_missing_history_file_is_created_only_by_temporary_write(tmp_path):
    config_dir = _make_config(tmp_path, history=False)
    manifest = _write_manifest(tmp_path, _geo_core_manifest())
    plan = _plan(config_dir, manifest)
    assert not (config_dir / "discovery_metrics_release_history.json").exists()

    with publisher._exclusive_publish_lock(config_dir):
        publisher.publish_transaction(plan)

    history = json.loads(
        (config_dir / "discovery_metrics_release_history.json").read_text(
            encoding="utf-8"
        )
    )
    assert len(history["releases"]) == 1

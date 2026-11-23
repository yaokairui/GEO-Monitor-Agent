"""Build and optionally publish an immutable GEO-Core or Alias release.

The CLI is read-only unless ``--write`` is supplied. A real write must run in
an offline maintenance window because registry consumers do not share the
publisher's process lock.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from core.discovery_metrics_registry import (
    BRAND_IDS,
    DiscoveryMetricsRegistryError,
    load_discovery_metrics_registry,
)

CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"
SUPPORTED_RELEASE_TYPES = frozenset({"geo_core", "alias"})
_VERSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_TRANSACTION_ID_RE = re.compile(r"[0-9a-f]{32}\Z")


class ReleasePublisherError(ValueError):
    """A candidate release is invalid or a publish transaction cannot proceed."""


@dataclass(frozen=True, slots=True)
class PublishPlan:
    config_dir: Path
    brand_id: str
    release_type: str
    version: str
    release_relative_path: str
    snapshot_bytes: bytes
    snapshot_sha256: str
    history_bytes: bytes
    registry_bytes: bytes
    original_history_bytes: bytes | None
    original_registry_bytes: bytes
    payload: dict[str, Any]
    item_count: int


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ReleasePublisherError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ReleasePublisherError(f"invalid JSON constant: {value}")


def _parse_json(raw: bytes, label: str) -> Any:
    try:
        return json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReleasePublisherError(f"{label} must be valid UTF-8 JSON") from exc


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _pretty_json(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _read_regular_file(path: Path, label: str) -> bytes:
    if path.is_symlink():
        raise ReleasePublisherError(f"{label} must not be a symbolic link")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ReleasePublisherError(f"cannot read {label}: {path}") from exc
    return raw


def _ensure_release_tree_has_no_symlinks(root: Path) -> None:
    if root.is_symlink():
        raise ReleasePublisherError("release directory must not be a symbolic link")
    if not root.exists():
        return
    if not root.is_dir():
        raise ReleasePublisherError("release directory must be a real directory")
    for current, directories, files in os.walk(root, followlinks=False):
        current_path = Path(current)
        for name in directories + files:
            child = current_path / name
            if child.is_symlink():
                raise ReleasePublisherError(
                    f"release directory contains a symbolic link: {child.relative_to(root)}"
                )


def _copy_release_tree(source: Path, target: Path) -> None:
    if not source.exists():
        return
    _ensure_release_tree_has_no_symlinks(source)
    shutil.copytree(source, target)


def _validate_complete_registry(registry_path: Path) -> Any:
    registry = load_discovery_metrics_registry(registry_path)
    for brand in registry.brands:
        for release_type in ("geo_core", "exploration_queue", "alias"):
            for version in registry.release_versions(brand.brand_id, release_type):
                if (
                    registry.release_snapshot(brand.brand_id, release_type, version)
                    is None
                ):
                    raise ReleasePublisherError(
                        "registry release index references a missing snapshot"
                    )
    return registry


def _validate_publish_args(brand_id: str, release_type: str, version: str) -> None:
    if not isinstance(brand_id, str) or brand_id not in BRAND_IDS:
        raise ReleasePublisherError(f"unsupported brand: {brand_id}")
    if not isinstance(release_type, str) or release_type not in SUPPORTED_RELEASE_TYPES:
        raise ReleasePublisherError(f"unsupported release type: {release_type}")
    if (
        not isinstance(version, str)
        or not _VERSION_RE.fullmatch(version)
        or version.casefold() == "unknown"
    ):
        raise ReleasePublisherError("version is invalid")


def _load_current_files(
    config_dir: Path,
) -> tuple[Path, Path, bytes, bytes | None, dict[str, Any], dict[str, Any], Any]:
    if config_dir.is_symlink() or not config_dir.is_dir():
        raise ReleasePublisherError("config directory must be a real directory")
    registry_path = config_dir / "discovery_metrics_registry.json"
    history_path = config_dir / "discovery_metrics_release_history.json"
    releases_path = config_dir / "discovery_metrics_releases"
    registry_bytes = _read_regular_file(registry_path, "registry")
    history_bytes = (
        _read_regular_file(history_path, "release history")
        if history_path.exists() or history_path.is_symlink()
        else None
    )
    _ensure_release_tree_has_no_symlinks(releases_path)
    registry = _validate_complete_registry(registry_path)
    registry_data = _parse_json(registry_bytes, "registry")
    if not isinstance(registry_data, dict):
        raise ReleasePublisherError("registry root must be an object")
    history_data = (
        _parse_json(history_bytes, "release history")
        if history_bytes is not None
        else {"schema_version": 1, "releases": []}
    )
    if (
        not isinstance(history_data, dict)
        or history_data.get("schema_version") != 1
        or not isinstance(history_data.get("releases"), list)
    ):
        raise ReleasePublisherError("release history has an invalid structure")
    return (
        registry_path,
        history_path,
        registry_bytes,
        history_bytes,
        registry_data,
        history_data,
        registry,
    )


def _candidate_documents(
    *,
    registry_data: dict[str, Any],
    history_data: dict[str, Any],
    brand_id: str,
    release_type: str,
    version: str,
    payload: dict[str, Any],
) -> tuple[bytes, str, bytes, bytes, str]:
    envelope = {
        "schema_version": 1,
        "brand_id": brand_id,
        "release_type": release_type,
        "version": version,
        "snapshot": payload,
    }
    snapshot_bytes = _canonical_json(envelope)
    digest = _sha256(snapshot_bytes)
    release_relative_path = f"{brand_id}/{release_type}/{version}.json"

    updated_registry = json.loads(json.dumps(registry_data))
    brand = next(
        (
            item
            for item in updated_registry.get("brands", [])
            if isinstance(item, dict) and item.get("brand_id") == brand_id
        ),
        None,
    )
    if brand is None:
        raise ReleasePublisherError(f"registry does not contain brand {brand_id}")
    brand[f"active_{release_type}_version"] = {
        "version": version,
        "snapshot_sha256": digest,
    }

    updated_history = json.loads(json.dumps(history_data))
    identity = (brand_id, release_type, version)
    for release in updated_history["releases"]:
        if (
            isinstance(release, dict)
            and (
                release.get("brand_id"),
                release.get("release_type"),
                release.get("version"),
            )
            == identity
        ):
            raise ReleasePublisherError(
                "release version identity already exists in history"
            )
    updated_history["releases"].append(
        {
            "brand_id": brand_id,
            "release_type": release_type,
            "version": version,
            "path": release_relative_path,
            "snapshot_sha256": digest,
        }
    )
    return (
        snapshot_bytes,
        digest,
        _pretty_json(updated_history),
        _pretty_json(updated_registry),
        release_relative_path,
    )


def _validate_candidate_bundle(
    *,
    config_dir: Path,
    snapshot_bytes: bytes,
    history_bytes: bytes,
    registry_bytes: bytes,
    release_relative_path: str,
    brand_id: str,
    release_type: str,
    version: str,
) -> dict[str, Any]:
    source_releases = config_dir / "discovery_metrics_releases"
    with tempfile.TemporaryDirectory(prefix="discovery-metrics-release-") as temp_root:
        candidate_config = Path(temp_root) / "config"
        candidate_config.mkdir()
        (candidate_config / "discovery_metrics_registry.json").write_bytes(
            registry_bytes
        )
        (candidate_config / "discovery_metrics_release_history.json").write_bytes(
            history_bytes
        )
        candidate_releases = candidate_config / "discovery_metrics_releases"
        _copy_release_tree(source_releases, candidate_releases)
        candidate_snapshot = candidate_releases / Path(release_relative_path)
        candidate_snapshot.parent.mkdir(parents=True, exist_ok=True)
        candidate_snapshot.write_bytes(snapshot_bytes)

        registry = _validate_complete_registry(
            candidate_config / "discovery_metrics_registry.json"
        )
        payload = registry.release_snapshot(brand_id, release_type, version)
        if payload is None:
            raise ReleasePublisherError("candidate release was not indexed by registry")
        return payload


def build_publish_plan(
    *,
    brand_id: str,
    release_type: str,
    version: str,
    manifest_path: Path | str,
    config_dir: Path | str = CONFIG_DIR,
) -> PublishPlan:
    """Create and validate a candidate without writing to the configured files."""
    _validate_publish_args(brand_id, release_type, version)
    config_dir = Path(config_dir)
    (
        _registry_path,
        _history_path,
        registry_bytes,
        original_history_bytes,
        registry_data,
        history_data,
        current_registry,
    ) = _load_current_files(config_dir)
    if version in current_registry.release_versions(brand_id, release_type):
        raise ReleasePublisherError("release version identity already exists")

    release_relative_path = f"{brand_id}/{release_type}/{version}.json"
    release_path = (
        config_dir / "discovery_metrics_releases" / Path(release_relative_path)
    )
    if release_path.is_symlink() or release_path.exists():
        raise ReleasePublisherError("release snapshot path already exists")
    state_dir = config_dir / ".discovery_metrics_publish"
    if state_dir.is_symlink():
        raise ReleasePublisherError(
            "publisher state directory must not be a symbolic link"
        )
    if (state_dir / "journal.json").exists():
        raise ReleasePublisherError(
            "an incomplete publish transaction exists; rerun with --write to recover"
        )

    manifest_bytes = _read_regular_file(Path(manifest_path), "manifest")
    payload = _parse_json(manifest_bytes, "manifest")
    if not isinstance(payload, dict):
        raise ReleasePublisherError("manifest root must be an object")

    selected_payload = payload
    candidate: tuple[bytes, str, bytes, bytes, str] | None = None
    for _ in range(2):
        candidate = _candidate_documents(
            registry_data=registry_data,
            history_data=history_data,
            brand_id=brand_id,
            release_type=release_type,
            version=version,
            payload=selected_payload,
        )
        normalized_payload = _validate_candidate_bundle(
            config_dir=config_dir,
            snapshot_bytes=candidate[0],
            history_bytes=candidate[2],
            registry_bytes=candidate[3],
            release_relative_path=candidate[4],
            brand_id=brand_id,
            release_type=release_type,
            version=version,
        )
        if normalized_payload == selected_payload:
            break
        selected_payload = normalized_payload
    else:
        raise ReleasePublisherError("manifest normalization did not stabilize")

    assert candidate is not None
    # Regenerate once using the normalized business payload, then require the
    # full Registry loader to return exactly the bytes' represented content.
    candidate = _candidate_documents(
        registry_data=registry_data,
        history_data=history_data,
        brand_id=brand_id,
        release_type=release_type,
        version=version,
        payload=selected_payload,
    )
    normalized_payload = _validate_candidate_bundle(
        config_dir=config_dir,
        snapshot_bytes=candidate[0],
        history_bytes=candidate[2],
        registry_bytes=candidate[3],
        release_relative_path=candidate[4],
        brand_id=brand_id,
        release_type=release_type,
        version=version,
    )
    if normalized_payload != selected_payload:
        raise ReleasePublisherError(
            "candidate payload changed during Registry validation"
        )

    item_count = len(
        selected_payload.get("members", selected_payload.get("aliases", []))
    )
    return PublishPlan(
        config_dir=config_dir,
        brand_id=brand_id,
        release_type=release_type,
        version=version,
        release_relative_path=candidate[4],
        snapshot_bytes=candidate[0],
        snapshot_sha256=candidate[1],
        history_bytes=candidate[2],
        registry_bytes=candidate[3],
        original_history_bytes=original_history_bytes,
        original_registry_bytes=registry_bytes,
        payload=selected_payload,
        item_count=item_count,
    )


def _fsync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_staged_file(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    _fsync_directory(path.parent)


def _atomic_replace_bytes(target: Path, content: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=".release-publish-", dir=target.parent, delete=False
        ) as stream:
            temporary_path = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, target)
        _fsync_directory(target.parent)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def _write_journal(path: Path, journal: dict[str, Any]) -> None:
    _atomic_replace_bytes(path, _pretty_json(journal))


@contextmanager
def _exclusive_publish_lock(config_dir: Path) -> Iterator[None]:
    state_dir = config_dir / ".discovery_metrics_publish"
    if state_dir.is_symlink():
        raise ReleasePublisherError(
            "publisher state directory must not be a symbolic link"
        )
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / "publisher.lock"
    if lock_path.is_symlink():
        raise ReleasePublisherError("publisher lock must not be a symbolic link")
    stream = lock_path.open("a+b")
    locked = False
    try:
        if os.name == "nt":
            import msvcrt

            stream.seek(0)
            if not stream.read(1):
                stream.seek(0)
                stream.write(b"\0")
                stream.flush()
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise ReleasePublisherError(
                    "another publisher transaction holds the lock"
                ) from exc
        else:
            import fcntl

            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise ReleasePublisherError(
                    "another publisher transaction holds the lock"
                ) from exc
        locked = True
        yield
    finally:
        if locked:
            if os.name == "nt":
                import msvcrt

                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        stream.close()


def _operation_targets(config_dir: Path, journal: dict[str, Any]) -> dict[str, Path]:
    brand_id = journal.get("brand_id")
    release_type = journal.get("release_type")
    version = journal.get("version")
    _validate_publish_args(brand_id, release_type, version)
    return {
        "snapshot": config_dir
        / "discovery_metrics_releases"
        / brand_id
        / release_type
        / f"{version}.json",
        "history": config_dir / "discovery_metrics_release_history.json",
        "registry": config_dir / "discovery_metrics_registry.json",
    }


def _read_journal(journal_path: Path) -> dict[str, Any]:
    raw = _read_regular_file(journal_path, "publisher transaction journal")
    journal = _parse_json(raw, "publisher transaction journal")
    if not isinstance(journal, dict):
        raise ReleasePublisherError("publisher transaction journal must be an object")
    transaction_id = journal.get("transaction_id")
    if (
        type(journal.get("schema_version")) is not int
        or journal["schema_version"] != 1
        or not isinstance(transaction_id, str)
        or not _TRANSACTION_ID_RE.fullmatch(transaction_id)
        or journal.get("status") not in {"prepared", "committed"}
    ):
        raise ReleasePublisherError("publisher transaction journal is invalid")
    _validate_publish_args(
        journal.get("brand_id"), journal.get("release_type"), journal.get("version")
    )
    operations = journal.get("operations")
    if not isinstance(operations, list) or len(operations) != 3:
        raise ReleasePublisherError(
            "publisher transaction journal operations are invalid"
        )
    expected_keys = ["snapshot", "history", "registry"]
    for operation, expected_key in zip(operations, expected_keys, strict=True):
        if (
            not isinstance(operation, dict)
            or operation.get("key") != expected_key
            or type(operation.get("old_exists")) is not bool
            or not isinstance(operation.get("new_sha256"), str)
            or not _SHA256_RE.fullmatch(operation["new_sha256"])
        ):
            raise ReleasePublisherError(
                "publisher transaction journal operation is invalid"
            )
        old_digest = operation.get("old_sha256")
        if operation["old_exists"]:
            if not isinstance(old_digest, str) or not _SHA256_RE.fullmatch(old_digest):
                raise ReleasePublisherError("publisher backup digest is invalid")
        elif old_digest is not None:
            raise ReleasePublisherError(
                "publisher journal has an unexpected old digest"
            )
        if operation.get("backup") != f"{expected_key}.backup":
            raise ReleasePublisherError("publisher backup path is invalid")
    return journal


def _validate_target_file(path: Path) -> bytes | None:
    if path.is_symlink():
        raise ReleasePublisherError(f"transaction target is a symbolic link: {path}")
    if not path.exists():
        return None
    if not path.is_file():
        raise ReleasePublisherError(f"transaction target is not a regular file: {path}")
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ReleasePublisherError(f"cannot read transaction target: {path}") from exc


def _cleanup_transaction(
    state_dir: Path, transaction_id: str, journal_path: Path
) -> None:
    transaction_dir = state_dir / "transactions" / transaction_id
    if transaction_dir.exists():
        if transaction_dir.is_symlink():
            raise ReleasePublisherError(
                "transaction directory must not be a symbolic link"
            )
        shutil.rmtree(transaction_dir)
    if journal_path.exists():
        journal_path.unlink()
    _fsync_directory(state_dir)


def _verify_committed(config_dir: Path, journal: dict[str, Any]) -> None:
    targets = _operation_targets(config_dir, journal)
    for operation in journal["operations"]:
        raw = _validate_target_file(targets[operation["key"]])
        if raw is None or _sha256(raw) != operation["new_sha256"]:
            raise ReleasePublisherError(
                "committed transaction files do not match the journal"
            )
    registry = _validate_complete_registry(
        config_dir / "discovery_metrics_registry.json"
    )
    payload = registry.release_snapshot(
        journal["brand_id"], journal["release_type"], journal["version"]
    )
    if payload is None:
        raise ReleasePublisherError("committed release is not readable from Registry")


def recover_pending_transaction(config_dir: Path | str) -> bool:
    """Recover a journaled transaction. Caller must hold the publisher lock."""
    config_dir = Path(config_dir)
    state_dir = config_dir / ".discovery_metrics_publish"
    journal_path = state_dir / "journal.json"
    transactions_dir = state_dir / "transactions"
    if (
        state_dir.is_symlink()
        or journal_path.is_symlink()
        or transactions_dir.is_symlink()
    ):
        raise ReleasePublisherError("publisher state paths must not be symbolic links")
    if not journal_path.exists():
        if transactions_dir.exists() and any(transactions_dir.iterdir()):
            raise ReleasePublisherError(
                "orphan publisher transaction data exists without a journal"
            )
        if transactions_dir.exists():
            transactions_dir.rmdir()
            _fsync_directory(state_dir)
        return False

    journal = _read_journal(journal_path)
    transaction_id = journal["transaction_id"]
    transaction_dir = transactions_dir / transaction_id
    if transaction_dir.is_symlink():
        raise ReleasePublisherError("transaction directory must not be a symbolic link")
    if journal["status"] == "committed":
        _verify_committed(config_dir, journal)
        _cleanup_transaction(state_dir, transaction_id, journal_path)
        return True

    targets = _operation_targets(config_dir, journal)
    for operation in reversed(journal["operations"]):
        key = operation["key"]
        target = targets[key]
        current = _validate_target_file(target)
        if operation["old_exists"]:
            old_digest = operation["old_sha256"]
            if current is not None and _sha256(current) == old_digest:
                continue
            if current is not None and _sha256(current) != operation["new_sha256"]:
                raise ReleasePublisherError(
                    f"cannot safely recover {key}: target changed outside this transaction"
                )
            backup_path = transaction_dir / operation["backup"]
            backup = _read_regular_file(backup_path, f"{key} transaction backup")
            if _sha256(backup) != old_digest:
                raise ReleasePublisherError(f"{key} transaction backup digest mismatch")
            _atomic_replace_bytes(target, backup)
        elif current is not None:
            if _sha256(current) != operation["new_sha256"]:
                raise ReleasePublisherError(
                    f"cannot safely recover {key}: unexpected target content"
                )
            target.unlink()
            _fsync_directory(target.parent)

    _validate_complete_registry(config_dir / "discovery_metrics_registry.json")
    _cleanup_transaction(state_dir, transaction_id, journal_path)
    return True


def _assert_plan_inputs_unchanged(plan: PublishPlan) -> None:
    config_dir = plan.config_dir
    registry_path = config_dir / "discovery_metrics_registry.json"
    history_path = config_dir / "discovery_metrics_release_history.json"
    current_registry = _validate_target_file(registry_path)
    if current_registry != plan.original_registry_bytes:
        raise ReleasePublisherError("registry changed after dry-run validation")
    current_history = _validate_target_file(history_path)
    if current_history != plan.original_history_bytes:
        raise ReleasePublisherError("release history changed after dry-run validation")
    _ensure_release_tree_has_no_symlinks(config_dir / "discovery_metrics_releases")
    release_path = (
        config_dir / "discovery_metrics_releases" / Path(plan.release_relative_path)
    )
    if release_path.is_symlink() or release_path.exists():
        raise ReleasePublisherError("release snapshot path already exists")


def _install_snapshot(stage_path: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink() or target.exists():
        raise ReleasePublisherError(
            "release snapshot path appeared before installation"
        )
    try:
        os.link(stage_path, target)
    except FileExistsError as exc:
        raise ReleasePublisherError("release snapshot path already exists") from exc
    stage_path.unlink()
    _fsync_directory(target.parent)


def _install_replacement(
    stage_path: Path, target: Path, expected_old_bytes: bytes | None
) -> None:
    current = _validate_target_file(target)
    if current != expected_old_bytes:
        raise ReleasePublisherError(
            f"target content changed before replacement: {target}"
        )
    os.replace(stage_path, target)
    _fsync_directory(target.parent)


def publish_transaction(plan: PublishPlan) -> None:
    """Install a validated candidate with a journal and crash recovery."""
    config_dir = plan.config_dir
    _assert_plan_inputs_unchanged(plan)
    state_dir = config_dir / ".discovery_metrics_publish"
    if state_dir.is_symlink():
        raise ReleasePublisherError(
            "publisher state directory must not be a symbolic link"
        )
    state_dir.mkdir(parents=True, exist_ok=True)
    transactions_dir = state_dir / "transactions"
    if transactions_dir.is_symlink():
        raise ReleasePublisherError(
            "publisher transactions directory must not be a symbolic link"
        )
    transactions_dir.mkdir(parents=True, exist_ok=True)
    journal_path = state_dir / "journal.json"
    if journal_path.is_symlink() or journal_path.exists():
        raise ReleasePublisherError("pending transaction must be recovered first")
    if any(transactions_dir.iterdir()):
        raise ReleasePublisherError("orphan transaction data prevents publishing")

    transaction_id = uuid.uuid4().hex
    transaction_dir = transactions_dir / transaction_id
    target_snapshot = (
        config_dir / "discovery_metrics_releases" / Path(plan.release_relative_path)
    )
    target_history = config_dir / "discovery_metrics_release_history.json"
    target_registry = config_dir / "discovery_metrics_registry.json"
    staged = {
        "snapshot": transaction_dir / "snapshot.staged",
        "history": transaction_dir / "history.staged",
        "registry": transaction_dir / "registry.staged",
    }
    contents = {
        "snapshot": plan.snapshot_bytes,
        "history": plan.history_bytes,
        "registry": plan.registry_bytes,
    }
    targets = {
        "snapshot": target_snapshot,
        "history": target_history,
        "registry": target_registry,
    }
    backups = {
        "snapshot": None,
        "history": plan.original_history_bytes,
        "registry": plan.original_registry_bytes,
    }
    operations = []
    for key in ("snapshot", "history", "registry"):
        old_bytes = backups[key]
        operations.append(
            {
                "key": key,
                "backup": f"{key}.backup",
                "old_exists": old_bytes is not None,
                "old_sha256": _sha256(old_bytes) if old_bytes is not None else None,
                "new_sha256": _sha256(contents[key]),
            }
        )
    journal = {
        "schema_version": 1,
        "transaction_id": transaction_id,
        "status": "prepared",
        "brand_id": plan.brand_id,
        "release_type": plan.release_type,
        "version": plan.version,
        "operations": operations,
    }
    try:
        _assert_plan_inputs_unchanged(plan)
        # The recovery contract must exist durably before any transaction data
        # is staged, so a process crash can always identify the transaction.
        _write_journal(journal_path, journal)
        transaction_dir.mkdir()
        for key, path in staged.items():
            _write_staged_file(path, contents[key])
        for key, backup in backups.items():
            if backup is not None:
                _write_staged_file(transaction_dir / f"{key}.backup", backup)

        _install_snapshot(staged["snapshot"], targets["snapshot"])
        journal["last_step"] = "snapshot"
        _write_journal(journal_path, journal)

        _install_replacement(staged["history"], targets["history"], backups["history"])
        journal["last_step"] = "history"
        _write_journal(journal_path, journal)

        _install_replacement(
            staged["registry"], targets["registry"], backups["registry"]
        )
        journal["last_step"] = "registry"
        _write_journal(journal_path, journal)

        _verify_committed_files(plan, journal)
        journal["status"] = "committed"
        journal["last_step"] = "committed"
        _write_journal(journal_path, journal)
        try:
            _cleanup_transaction(state_dir, transaction_id, journal_path)
        except OSError:
            # The committed journal lets the next --write invocation safely
            # verify this release and finish cleanup.
            print("发布已验证；事务清理将在下次 --write 时完成。", file=sys.stderr)
    except Exception as exc:
        journal_path = state_dir / "journal.json"
        if journal_path.exists():
            try:
                current_journal = _read_journal(journal_path)
                recover_pending_transaction(config_dir)
                if current_journal["status"] == "committed":
                    return
            except Exception as recovery_error:
                raise ReleasePublisherError(
                    f"publish failed ({exc}); recovery also failed ({recovery_error}); "
                    "journal and backups were retained"
                ) from recovery_error
        elif transaction_dir.exists():
            shutil.rmtree(transaction_dir)
        raise ReleasePublisherError(
            f"publish transaction failed and was rolled back: {exc}"
        ) from exc


def _verify_committed_files(plan: PublishPlan, journal: dict[str, Any]) -> None:
    config_dir = plan.config_dir
    targets = _operation_targets(config_dir, journal)
    for operation in journal["operations"]:
        raw = _validate_target_file(targets[operation["key"]])
        if raw is None or _sha256(raw) != operation["new_sha256"]:
            raise ReleasePublisherError(
                "installed files do not match the transaction journal"
            )
    registry = _validate_complete_registry(
        config_dir / "discovery_metrics_registry.json"
    )
    payload = registry.release_snapshot(plan.brand_id, plan.release_type, plan.version)
    if payload != plan.payload:
        raise ReleasePublisherError(
            "installed release payload differs from the validated candidate"
        )


def _has_pending_transaction(config_dir: Path) -> bool:
    state_dir = config_dir / ".discovery_metrics_publish"
    if state_dir.is_symlink():
        raise ReleasePublisherError(
            "publisher state directory must not be a symbolic link"
        )
    journal_path = state_dir / "journal.json"
    if journal_path.is_symlink():
        raise ReleasePublisherError("publisher journal must not be a symbolic link")
    if journal_path.exists():
        return True
    transactions_dir = state_dir / "transactions"
    if transactions_dir.is_symlink():
        raise ReleasePublisherError(
            "publisher transactions path must not be a symbolic link"
        )
    return transactions_dir.exists() and any(transactions_dir.iterdir())


def _print_report(plan: PublishPlan, stream: TextIO, *, written: bool) -> None:
    report = {
        "status": "published" if written else "dry_run_validated",
        "brand_id": plan.brand_id,
        "release_type": plan.release_type,
        "version": plan.version,
        "snapshot_sha256": plan.snapshot_sha256,
        "item_count": plan.item_count,
        "registry_validated": True,
        "written": written,
    }
    stream.write(json.dumps(report, ensure_ascii=False, sort_keys=True) + "\n")


def main(
    argv: list[str] | None = None,
    *,
    config_dir: Path | str = CONFIG_DIR,
    stdout: TextIO = sys.stdout,
    stderr: TextIO = sys.stderr,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--brand", required=True, help="registry brand_id")
    parser.add_argument(
        "--type", required=True, choices=sorted(SUPPORTED_RELEASE_TYPES)
    )
    parser.add_argument("--version", required=True, help="immutable release version")
    parser.add_argument("--manifest", required=True, help="reviewed JSON payload")
    parser.add_argument(
        "--write",
        action="store_true",
        help="publish after complete validation (requires an offline maintenance window)",
    )
    args = parser.parse_args(argv)
    config_dir = Path(config_dir)
    try:
        if args.write:
            with _exclusive_publish_lock(config_dir):
                recover_pending_transaction(config_dir)
                plan = build_publish_plan(
                    brand_id=args.brand,
                    release_type=args.type,
                    version=args.version,
                    manifest_path=args.manifest,
                    config_dir=config_dir,
                )
                publish_transaction(plan)
                _print_report(plan, stdout, written=True)
        else:
            if _has_pending_transaction(config_dir):
                raise ReleasePublisherError(
                    "pending transaction data exists; no files changed; rerun with --write to recover"
                )
            plan = build_publish_plan(
                brand_id=args.brand,
                release_type=args.type,
                version=args.version,
                manifest_path=args.manifest,
                config_dir=config_dir,
            )
            _print_report(plan, stdout, written=False)
        return 0
    except (ReleasePublisherError, DiscoveryMetricsRegistryError, OSError) as exc:
        stderr.write(f"release publisher: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

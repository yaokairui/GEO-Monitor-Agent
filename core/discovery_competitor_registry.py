"""Isolated, read-only registry for approved competitor-set releases."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"
REGISTRY_PATH = CONFIG_DIR / "discovery_competitor_registry.json"
HISTORY_PATH = CONFIG_DIR / "discovery_competitor_release_history.json"
RELEASE_ROOT = CONFIG_DIR / "discovery_competitor_releases"

_REGISTRY_FIELDS = frozenset({"schema_version", "brands"})
_BRAND_FIELDS = frozenset({"brand_id", "active_version", "snapshot_sha256"})
_HISTORY_FIELDS = frozenset({"schema_version", "releases"})
_RELEASE_FIELDS = frozenset(
    {"brand_id", "version", "path", "snapshot_sha256"}
)
_SNAPSHOT_FIELDS = frozenset(
    {
        "schema_version",
        "brand_id",
        "version",
        "approval_status",
        "approved_by",
        "approved_at",
        "approval_reference",
        "competitors",
    }
)
_COMPETITOR_FIELDS = frozenset({"brand_id", "alias_version"})
_VERSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")


class DiscoveryCompetitorRegistryError(ValueError):
    """A competitor registry or one of its immutable releases is invalid."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class CompetitorRelation:
    brand_id: str
    alias_version: str


@dataclass(frozen=True, slots=True)
class CompetitorSet:
    brand_id: str
    version: str
    snapshot_sha256: str
    approved_by: str
    approved_at: str
    approval_reference: str
    competitors: tuple[CompetitorRelation, ...]


@dataclass(frozen=True, slots=True)
class _ReleaseRecord:
    brand_id: str
    version: str
    path: str
    snapshot_sha256: str


@dataclass(frozen=True, slots=True)
class _ActivePointer:
    version: str
    snapshot_sha256: str


@dataclass(frozen=True, slots=True)
class DiscoveryCompetitorRegistry:
    _pointers: tuple[tuple[str, _ActivePointer], ...]
    _releases: tuple[CompetitorSet, ...]

    def competitor_set(
        self, brand_id: str, version: str | None = None
    ) -> CompetitorSet | None:
        if version is None:
            pointer = next(
                (value for key, value in self._pointers if key == brand_id), None
            )
            if pointer is None:
                return None
            version = pointer.version
        return next(
            (
                item
                for item in self._releases
                if item.brand_id == brand_id and item.version == version
            ),
            None,
        )

    def versions(self, brand_id: str) -> tuple[str, ...]:
        return tuple(
            item.version for item in self._releases if item.brand_id == brand_id
        )


def _fail(code: str, message: str) -> DiscoveryCompetitorRegistryError:
    return DiscoveryCompetitorRegistryError(code, message)


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _fail("duplicate_json_key", "competitor registry has duplicate JSON keys")
        result[key] = value
    return result


def _read_json(path: Path, code: str) -> object:
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise _fail(code, "competitor registry file is missing or unreadable") from exc
    try:
        return json.loads(content, object_pairs_hook=_reject_duplicate_keys)
    except json.JSONDecodeError as exc:
        raise _fail("invalid_json", "competitor registry contains invalid JSON") from exc


def _check_fields(value: dict[str, Any], expected: frozenset[str], context: str) -> None:
    missing = expected - value.keys()
    unexpected = value.keys() - expected
    if missing or unexpected:
        raise _fail(
            "invalid_schema",
            f"{context} fields do not match the competitor registry schema",
        )


def _required_text(value: object, context: str) -> str:
    if not isinstance(value, str) or not value.strip() or value.strip() == "unknown":
        raise _fail("invalid_schema", f"{context} must be known non-empty text")
    return value.strip()


def _version(value: object, context: str) -> str:
    text = _required_text(value, context)
    if not _VERSION_RE.fullmatch(text) or text.casefold() == "unknown":
        raise _fail("invalid_version", f"{context} is not a supported version")
    return text


def _digest(value: object, context: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise _fail("invalid_digest", f"{context} must be a lowercase SHA-256 digest")
    return value


def _canonical_digest(value: object) -> str:
    try:
        canonical = json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise _fail("invalid_snapshot", "competitor snapshot cannot be canonicalized") from exc
    return hashlib.sha256(canonical).hexdigest()


def _safe_snapshot_path(release_root: Path, relative_path: object) -> Path:
    if not isinstance(relative_path, str) or not relative_path:
        raise _fail("invalid_path", "competitor snapshot path is invalid")
    posix_path = PurePosixPath(relative_path)
    if (
        "\\" in relative_path
        or ":" in relative_path
        or posix_path.is_absolute()
        or any(part in {"", ".", ".."} for part in posix_path.parts)
        or posix_path.as_posix() != relative_path
    ):
        raise _fail("invalid_path", "competitor snapshot path is invalid")
    try:
        root = release_root.resolve()
        path = release_root.joinpath(*posix_path.parts).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise _fail("snapshot_unavailable", "competitor snapshot is missing or unreadable") from exc
    if not path.is_relative_to(root):
        raise _fail("invalid_path", "competitor snapshot path escapes its release directory")
    return path


def _parse_registry(data: object) -> dict[str, _ActivePointer | None]:
    if not isinstance(data, dict):
        raise _fail("invalid_schema", "competitor registry root must be an object")
    _check_fields(data, _REGISTRY_FIELDS, "competitor registry")
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise _fail("invalid_schema", "competitor registry schema_version must be integer 1")
    raw_brands = data["brands"]
    if not isinstance(raw_brands, list):
        raise _fail("invalid_schema", "competitor registry brands must be an array")

    pointers: dict[str, _ActivePointer | None] = {}
    for index, raw in enumerate(raw_brands):
        context = f"competitor registry brands[{index}]"
        if not isinstance(raw, dict):
            raise _fail("invalid_schema", f"{context} must be an object")
        _check_fields(raw, _BRAND_FIELDS, context)
        brand_id = _required_text(raw["brand_id"], f"{context}.brand_id")
        if brand_id in pointers:
            raise _fail("duplicate_brand", "competitor registry contains a duplicate brand")
        version = raw["active_version"]
        digest = raw["snapshot_sha256"]
        if version is None and digest is None:
            pointers[brand_id] = None
            continue
        if version is None or digest is None:
            raise _fail("invalid_pointer", f"{context} active pointer is incomplete")
        pointers[brand_id] = _ActivePointer(
            _version(version, f"{context}.active_version"),
            _digest(digest, f"{context}.snapshot_sha256"),
        )
    return pointers


def _load_releases(
    data: object, release_root: Path
) -> dict[tuple[str, str], CompetitorSet]:
    if not isinstance(data, dict):
        raise _fail("invalid_history", "competitor release history root must be an object")
    _check_fields(data, _HISTORY_FIELDS, "competitor release history")
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise _fail("invalid_history", "competitor release history schema_version must be integer 1")
    raw_releases = data["releases"]
    if not isinstance(raw_releases, list):
        raise _fail("invalid_history", "competitor release history releases must be an array")

    releases: dict[tuple[str, str], CompetitorSet] = {}
    for index, raw in enumerate(raw_releases):
        context = f"competitor release history releases[{index}]"
        if not isinstance(raw, dict):
            raise _fail("invalid_history", f"{context} must be an object")
        _check_fields(raw, _RELEASE_FIELDS, context)
        brand_id = _required_text(raw["brand_id"], f"{context}.brand_id")
        version = _version(raw["version"], f"{context}.version")
        digest = _digest(raw["snapshot_sha256"], f"{context}.snapshot_sha256")
        identity = (brand_id, version)
        if identity in releases:
            raise _fail("duplicate_release", "competitor history contains a duplicate version")
        path = _safe_snapshot_path(release_root, raw["path"])
        snapshot = _read_json(path, "snapshot_unavailable")
        if not isinstance(snapshot, dict):
            raise _fail("invalid_snapshot", "competitor snapshot root must be an object")
        _check_fields(snapshot, _SNAPSHOT_FIELDS, "competitor snapshot")
        if type(snapshot["schema_version"]) is not int or snapshot["schema_version"] != 1:
            raise _fail("invalid_snapshot", "competitor snapshot schema_version must be integer 1")
        if snapshot["brand_id"] != brand_id or snapshot["version"] != version:
            raise _fail("identity_mismatch", "competitor snapshot identity does not match history")
        if snapshot["approval_status"] != "approved":
            raise _fail("not_approved", "competitor snapshot is not approved")
        approved_by = _required_text(snapshot["approved_by"], "competitor snapshot.approved_by")
        approved_at = _required_text(
            snapshot["approved_at"], "competitor snapshot.approved_at"
        )
        try:
            parsed_approved_at = datetime.fromisoformat(
                approved_at[:-1] + "+00:00" if approved_at.endswith("Z") else approved_at
            )
        except ValueError as exc:
            raise _fail("invalid_approval", "competitor snapshot approved_at must be ISO 8601") from exc
        if parsed_approved_at.tzinfo is None or parsed_approved_at.utcoffset() is None:
            raise _fail("invalid_approval", "competitor snapshot approved_at must include a timezone")
        approval_reference = _required_text(
            snapshot["approval_reference"], "competitor snapshot.approval_reference"
        )
        competitors_raw = snapshot["competitors"]
        if not isinstance(competitors_raw, list):
            raise _fail("invalid_snapshot", "competitor snapshot competitors must be an array")
        competitors: list[CompetitorRelation] = []
        seen_competitors: set[str] = set()
        for competitor_index, item in enumerate(competitors_raw):
            item_context = f"competitor snapshot competitors[{competitor_index}]"
            if not isinstance(item, dict):
                raise _fail("invalid_snapshot", f"{item_context} must be an object")
            _check_fields(item, _COMPETITOR_FIELDS, item_context)
            competitor_id = _required_text(item["brand_id"], f"{item_context}.brand_id")
            alias_version = _version(item["alias_version"], f"{item_context}.alias_version")
            if competitor_id == brand_id or competitor_id in seen_competitors:
                raise _fail("duplicate_competitor", "competitor set contains an invalid or duplicate identity")
            seen_competitors.add(competitor_id)
            competitors.append(CompetitorRelation(competitor_id, alias_version))

        actual_digest = _canonical_digest(snapshot)
        if actual_digest != digest:
            raise _fail("digest_mismatch", "competitor snapshot digest does not match history")
        releases[identity] = CompetitorSet(
            brand_id=brand_id,
            version=version,
            snapshot_sha256=actual_digest,
            approved_by=approved_by,
            approved_at=approved_at,
            approval_reference=approval_reference,
            competitors=tuple(competitors),
        )
    return releases


def load_discovery_competitor_registry(
    path: str | Path | None = None,
    *,
    history_path: str | Path | None = None,
    release_root: str | Path | None = None,
) -> DiscoveryCompetitorRegistry:
    """Load the isolated competitor registry without writes or external I/O."""
    registry_path = Path(path) if path is not None else REGISTRY_PATH
    resolved_history = Path(history_path) if history_path is not None else (
        registry_path.parent / "discovery_competitor_release_history.json"
    )
    resolved_releases = Path(release_root) if release_root is not None else (
        registry_path.parent / "discovery_competitor_releases"
    )

    pointers = _parse_registry(_read_json(registry_path, "registry_unavailable"))
    releases = _load_releases(
        _read_json(resolved_history, "history_unavailable"), resolved_releases
    )
    for brand_id, pointer in pointers.items():
        if pointer is None:
            continue
        release = releases.get((brand_id, pointer.version))
        if release is None or release.snapshot_sha256 != pointer.snapshot_sha256:
            raise _fail("pointer_unresolved", "competitor active pointer does not match a published snapshot")

    return DiscoveryCompetitorRegistry(
        _pointers=tuple(sorted((key, value) for key, value in pointers.items() if value)),
        _releases=tuple(
            releases[key] for key in sorted(releases)
        ),
    )

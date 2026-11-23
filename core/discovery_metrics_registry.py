"""Strict, read-only access to the discovery metrics registry."""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from collectors import SUPPORTED_PLATFORMS
from core.discovery_metrics import PairMember, validate_control_pairs

REGISTRY_PATH = (
    Path(__file__).resolve().parents[1] / "config" / "discovery_metrics_registry.json"
)
BRAND_IDS = frozenset({"hongdetang", "hepu", "mediste"})
_REGISTRY_FIELDS = frozenset({"schema_version", "registry_revision", "brands"})
_BRAND_FIELDS = frozenset(
    {
        "brand_id",
        "active_geo_core_version",
        "active_exploration_queue_version",
        "active_alias_version",
    }
)
_VERSION_RELEASE_TYPES = {
    "active_geo_core_version": "geo_core",
    "active_exploration_queue_version": "exploration_queue",
    "active_alias_version": "alias",
}
_VERSION_FIELDS = tuple(_VERSION_RELEASE_TYPES)
_POINTER_FIELDS = frozenset({"version", "snapshot_sha256"})
_SNAPSHOT_FIELDS = frozenset(
    {"schema_version", "brand_id", "release_type", "version", "snapshot"}
)
_HISTORY_FIELDS = frozenset({"schema_version", "releases"})
_HISTORY_RELEASE_FIELDS = frozenset(
    {"brand_id", "release_type", "version", "path", "snapshot_sha256"}
)
_RELEASE_TYPES = frozenset({"geo_core", "exploration_queue", "alias"})
_VERSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")


class DiscoveryMetricsRegistryError(ValueError):
    """The versioned discovery registry is missing or violates its contract."""


@dataclass(frozen=True, slots=True)
class DiscoveryMetricsReleasePointer:
    version: str
    snapshot_sha256: str

    def to_dict(self) -> dict[str, str]:
        return {"version": self.version, "snapshot_sha256": self.snapshot_sha256}


@dataclass(frozen=True, slots=True)
class DiscoveryMetricsRegistryBrand:
    brand_id: str
    active_geo_core_version: DiscoveryMetricsReleasePointer | None
    active_exploration_queue_version: DiscoveryMetricsReleasePointer | None
    active_alias_version: DiscoveryMetricsReleasePointer | None

    def to_dict(self) -> dict[str, dict[str, str] | None | str]:
        return {
            "brand_id": self.brand_id,
            "active_geo_core_version": (
                self.active_geo_core_version.to_dict()
                if self.active_geo_core_version
                else None
            ),
            "active_exploration_queue_version": (
                self.active_exploration_queue_version.to_dict()
                if self.active_exploration_queue_version
                else None
            ),
            "active_alias_version": (
                self.active_alias_version.to_dict()
                if self.active_alias_version
                else None
            ),
        }


@dataclass(frozen=True, slots=True)
class _ReleaseSnapshot:
    brand_id: str
    release_type: str
    version: str
    snapshot_sha256: str
    payload: dict[str, Any]


@dataclass(frozen=True, slots=True)
class DiscoveryMetricsRegistry:
    schema_version: int
    registry_revision: str
    brands: tuple[DiscoveryMetricsRegistryBrand, ...]
    _release_snapshots: tuple[_ReleaseSnapshot, ...] = field(
        default=(), repr=False, compare=False
    )

    def release_snapshot(
        self, brand_id: str, release_type: str, version: str | None = None
    ) -> dict[str, Any] | None:
        """Return a detached payload for an exact or active release version."""
        if version is None:
            brand = next((item for item in self.brands if item.brand_id == brand_id), None)
            if brand is None:
                return None
            pointer = _active_pointer(brand, release_type)
            if pointer is None:
                return None
            version = pointer.version
        for release in self._release_snapshots:
            if (
                release.brand_id == brand_id
                and release.release_type == release_type
                and release.version == version
            ):
                return deepcopy(
                    _validate_release_payload(
                        release.payload,
                        release.brand_id,
                        release.release_type,
                        release.version,
                    )
                )
        return None

    def release_versions(
        self, brand_id: str, release_type: str
    ) -> tuple[str, ...]:
        """List verified versions for a brand and release type."""
        return tuple(
            release.version
            for release in self._release_snapshots
            if release.brand_id == brand_id and release.release_type == release_type
        )

    @property
    def status(self) -> str:
        if all(
            getattr(brand, field) is None
            for brand in self.brands
            for field in _VERSION_FIELDS
        ):
            return "not_published"
        return "versions_configured"

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "registry_revision": self.registry_revision,
            "status": self.status,
            "brands": [brand.to_dict() for brand in self.brands],
        }


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DiscoveryMetricsRegistryError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _check_fields(
    value: dict[str, Any], expected: frozenset[str], context: str
) -> None:
    missing = expected - value.keys()
    unexpected = value.keys() - expected
    if missing:
        raise DiscoveryMetricsRegistryError(
            f"{context} missing required fields: {', '.join(sorted(missing))}"
        )
    if unexpected:
        raise DiscoveryMetricsRegistryError(
            f"{context} has unexpected fields: {', '.join(sorted(unexpected))}"
        )


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _active_pointer(
    brand: DiscoveryMetricsRegistryBrand, release_type: str
) -> DiscoveryMetricsReleasePointer | None:
    field_name = next(
        (field for field, kind in _VERSION_RELEASE_TYPES.items() if kind == release_type),
        None,
    )
    if field_name is None:
        raise DiscoveryMetricsRegistryError("unsupported release type")
    return getattr(brand, field_name)


def _known_text(value: object, context: str) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or value.strip().casefold() == "unknown"
    ):
        raise DiscoveryMetricsRegistryError(
            f"{context} must be a known non-empty string"
        )
    return value.strip()


def _timestamp(value: object, context: str) -> datetime:
    if not isinstance(value, str):
        raise DiscoveryMetricsRegistryError(
            f"{context} must be a timezone-aware timestamp"
        )
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise DiscoveryMetricsRegistryError(
            f"{context} must be a timezone-aware timestamp"
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise DiscoveryMetricsRegistryError(f"{context} must include a timezone")
    return parsed


_MEMBER_FIELDS = frozenset(
    {
        "question_id",
        "question_version",
        "question_type",
        "scenario",
        "applicable_platforms",
        "pair_id",
    }
)


def _validate_members(
    value: object,
    release_type: str,
) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not value:
        raise DiscoveryMetricsRegistryError("release members must be a non-empty array")
    allowed_types = (
        {"unprompted_baseline", "branded_baseline", "branded_control"}
        if release_type == "geo_core"
        else {"exploration"}
    )
    validated: list[dict[str, Any]] = []
    for index, raw_member in enumerate(value):
        context = f"release members[{index}]"
        if not isinstance(raw_member, dict):
            raise DiscoveryMetricsRegistryError(f"{context} must be an object")
        _check_fields(raw_member, _MEMBER_FIELDS, context)
        member = dict(raw_member)
        for name in ("question_id", "question_version", "scenario"):
            member[name] = _known_text(member[name], f"{context}.{name}")
        question_type = member["question_type"]
        if not isinstance(question_type, str) or question_type not in allowed_types:
            raise DiscoveryMetricsRegistryError(
                f"{context}.question_type is invalid for {release_type}"
            )
        platforms = member["applicable_platforms"]
        if (
            not isinstance(platforms, list)
            or not platforms
            or any(
                not isinstance(platform, str)
                or not platform.strip()
                or platform.strip().casefold() == "unknown"
                for platform in platforms
            )
            or len({platform.strip() for platform in platforms}) != len(platforms)
        ):
            raise DiscoveryMetricsRegistryError(
                f"{context}.applicable_platforms must contain unique known platform names"
            )
        normalized_platforms = [platform.strip() for platform in platforms]
        unsupported_platforms = sorted(
            set(normalized_platforms) - set(SUPPORTED_PLATFORMS)
        )
        if unsupported_platforms:
            raise DiscoveryMetricsRegistryError(
                f"{context}.applicable_platforms contains unsupported platforms: "
                f"{', '.join(unsupported_platforms)}"
            )
        member["applicable_platforms"] = normalized_platforms
        pair_id = member["pair_id"]
        if pair_id is not None:
            member["pair_id"] = _known_text(pair_id, f"{context}.pair_id")
        if (
            release_type == "geo_core"
            and question_type == "branded_control"
            and not pair_id
        ):
            raise DiscoveryMetricsRegistryError(
                f"{context}.pair_id is required for branded_control"
            )
        if release_type == "exploration_queue" and pair_id is not None:
            raise DiscoveryMetricsRegistryError(
                f"{context}.pair_id must be null for exploration members"
            )
        validated.append(member)
    question_ids = [member["question_id"] for member in validated]
    if len(set(question_ids)) != len(question_ids):
        raise DiscoveryMetricsRegistryError(
            "release members must not contain duplicate question_id values"
        )
    return validated


def _validate_aliases(payload: dict[str, Any]) -> None:
    _check_fields(payload, frozenset({"published_at", "aliases"}), "alias snapshot")
    published_at = _timestamp(payload["published_at"], "alias snapshot.published_at")
    aliases = payload["aliases"]
    if not isinstance(aliases, list) or not aliases:
        raise DiscoveryMetricsRegistryError(
            "alias snapshot.aliases must be a non-empty array"
        )
    seen: set[str] = set()
    for index, alias in enumerate(aliases):
        context = f"alias snapshot.aliases[{index}]"
        if not isinstance(alias, dict):
            raise DiscoveryMetricsRegistryError(f"{context} must be an object")
        _check_fields(
            alias,
            frozenset({"value", "source", "review_status", "effective_at"}),
            context,
        )
        value = _known_text(alias["value"], f"{context}.value")
        _known_text(alias["source"], f"{context}.source")
        if alias["review_status"] != "approved":
            raise DiscoveryMetricsRegistryError(
                f"{context}.review_status must be approved"
            )
        effective_at = _timestamp(alias["effective_at"], f"{context}.effective_at")
        if effective_at > published_at:
            raise DiscoveryMetricsRegistryError(
                f"{context}.effective_at must not be later than published_at"
            )
        identity = value.casefold()
        if identity in seen:
            raise DiscoveryMetricsRegistryError(
                "alias snapshot contains duplicate aliases"
            )
        seen.add(identity)


def _validate_release_payload(
    payload: object, brand_id: str, release_type: str, version: str
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise DiscoveryMetricsRegistryError(
            "release snapshot content must be an object"
        )
    normalized = dict(payload)
    if release_type == "geo_core":
        _check_fields(
            normalized, frozenset({"question_set_id", "members"}), "geo_core snapshot"
        )
        if normalized["question_set_id"] != "geo-core":
            raise DiscoveryMetricsRegistryError(
                "geo_core snapshot question_set_id must be geo-core"
            )
        normalized["members"] = _validate_members(normalized["members"], release_type)
        pair_members = tuple(
            PairMember(
                brand_id=brand_id,
                geo_core_version=version,
                question_id=member["question_id"],
                question_version=member["question_version"],
                question_type=member["question_type"],
                scenario=member["scenario"],
                applicable_platforms=tuple(member["applicable_platforms"]),
                pair_id=member["pair_id"],
            )
            for member in normalized["members"]
        )
        pair_validation = validate_control_pairs(pair_members)
        if pair_validation.pair_issues or pair_validation.member_issues:
            raise DiscoveryMetricsRegistryError(
                "geo_core snapshot contains invalid control pairing"
            )
    elif release_type == "exploration_queue":
        _check_fields(
            normalized, frozenset({"queue_id", "members"}), "exploration snapshot"
        )
        normalized["queue_id"] = _known_text(
            normalized["queue_id"], "exploration snapshot.queue_id"
        )
        normalized["members"] = _validate_members(normalized["members"], release_type)
    elif release_type == "alias":
        _validate_aliases(normalized)
    else:
        raise DiscoveryMetricsRegistryError("unsupported release type")
    return normalized


def _load_release_snapshot(
    registry_path: Path,
    brand_id: str,
    release_type: str,
    version: str,
    expected_digest: str,
    relative_path: str | None = None,
) -> tuple[dict[str, Any], str]:
    release_root = registry_path.parent / "discovery_metrics_releases"
    if relative_path is None:
        relative_path = f"{brand_id}/{release_type}/{version}.json"
    posix_path = PurePosixPath(relative_path)
    if "\\" in relative_path or ":" in relative_path:
        raise DiscoveryMetricsRegistryError("release snapshot path is invalid")
    path_parts = posix_path.parts
    if posix_path.is_absolute() or any(
        part in {"", ".", ".."} for part in path_parts
    ) or posix_path.as_posix() != relative_path:
        raise DiscoveryMetricsRegistryError("release snapshot path is invalid")
    snapshot_path = release_root.joinpath(*path_parts)
    try:
        resolved_root = release_root.resolve()
        resolved_path = snapshot_path.resolve(strict=True)
        if not resolved_path.is_relative_to(resolved_root):
            raise DiscoveryMetricsRegistryError(
                "release snapshot path escapes its release directory"
            )
        content = resolved_path.read_text(encoding="utf-8")
    except DiscoveryMetricsRegistryError:
        raise
    except (OSError, UnicodeDecodeError) as exc:
        raise DiscoveryMetricsRegistryError(
            "referenced release snapshot is missing or unreadable"
        ) from exc
    try:
        snapshot = json.loads(content, object_pairs_hook=_reject_duplicate_keys)
    except json.JSONDecodeError as exc:
        raise DiscoveryMetricsRegistryError(
            "referenced release snapshot contains invalid JSON"
        ) from exc
    if not isinstance(snapshot, dict):
        raise DiscoveryMetricsRegistryError("release snapshot must be an object")
    _check_fields(snapshot, _SNAPSHOT_FIELDS, "release snapshot")
    if type(snapshot["schema_version"]) is not int or snapshot["schema_version"] != 1:
        raise DiscoveryMetricsRegistryError(
            "release snapshot schema_version must be integer 1"
        )
    if snapshot["brand_id"] != brand_id:
        raise DiscoveryMetricsRegistryError(
            "release snapshot brand does not match pointer"
        )
    if snapshot["release_type"] != release_type:
        raise DiscoveryMetricsRegistryError(
            "release snapshot type does not match pointer"
        )
    if snapshot["version"] != version:
        raise DiscoveryMetricsRegistryError(
            "release snapshot version does not match pointer"
        )
    actual_digest = hashlib.sha256(_canonical_json(snapshot)).hexdigest()
    if actual_digest != expected_digest:
        raise DiscoveryMetricsRegistryError(
            "release snapshot digest does not match pointer"
        )
    return snapshot["snapshot"], actual_digest


def _register_release_snapshot(
    release_snapshots: dict[tuple[str, str, str], _ReleaseSnapshot],
    *,
    brand_id: str,
    release_type: str,
    version: str,
    digest: str,
    payload: dict[str, Any],
) -> None:
    identity = (brand_id, release_type, version)
    current = release_snapshots.get(identity)
    if current is not None:
        if current.snapshot_sha256 != digest:
            raise DiscoveryMetricsRegistryError(
                "release history conflicts with an existing version identity"
            )
        return
    release_snapshots[identity] = _ReleaseSnapshot(
        brand_id=brand_id,
        release_type=release_type,
        version=version,
        snapshot_sha256=digest,
        payload=payload,
    )


def _version(
    value: object,
    field: str,
    brand_id: str,
    registry_path: Path,
    release_snapshots: dict[tuple[str, str, str], _ReleaseSnapshot],
) -> DiscoveryMetricsReleasePointer | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise DiscoveryMetricsRegistryError(
            f"{brand_id}.{field} must be null or a release snapshot pointer"
        )
    _check_fields(value, _POINTER_FIELDS, f"{brand_id}.{field}")
    version = value["version"]
    digest = value["snapshot_sha256"]
    if (
        not isinstance(version, str)
        or not _VERSION_RE.fullmatch(version)
        or version.casefold() == "unknown"
    ):
        raise DiscoveryMetricsRegistryError(f"{brand_id}.{field}.version is invalid")
    if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
        raise DiscoveryMetricsRegistryError(
            f"{brand_id}.{field}.snapshot_sha256 must be a lowercase SHA-256 digest"
        )
    release_type = _VERSION_RELEASE_TYPES[field]
    payload, actual_digest = _load_release_snapshot(
        registry_path,
        brand_id,
        release_type,
        version,
        digest,
    )
    _register_release_snapshot(
        release_snapshots,
        brand_id=brand_id,
        release_type=release_type,
        version=version,
        digest=actual_digest,
        payload=payload,
    )
    return DiscoveryMetricsReleasePointer(version, digest)


def _load_release_history(
    registry_path: Path,
    release_snapshots: dict[tuple[str, str, str], _ReleaseSnapshot],
) -> None:
    history_path = registry_path.parent / "discovery_metrics_release_history.json"
    try:
        content = history_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        # Existing callers using a custom registry remain active-only; production
        # ships an explicit empty history catalog next to the registry.
        return
    except OSError as exc:
        raise DiscoveryMetricsRegistryError(
            "cannot read discovery metrics release history"
        ) from exc
    except UnicodeDecodeError as exc:
        raise DiscoveryMetricsRegistryError(
            "discovery metrics release history must be UTF-8"
        ) from exc
    try:
        data = json.loads(content, object_pairs_hook=_reject_duplicate_keys)
    except json.JSONDecodeError as exc:
        raise DiscoveryMetricsRegistryError(
            "discovery metrics release history contains invalid JSON"
        ) from exc
    if not isinstance(data, dict):
        raise DiscoveryMetricsRegistryError("release history root must be an object")
    _check_fields(data, _HISTORY_FIELDS, "release history")
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise DiscoveryMetricsRegistryError(
            "release history schema_version must be integer 1"
        )
    releases = data["releases"]
    if not isinstance(releases, list):
        raise DiscoveryMetricsRegistryError("release history releases must be an array")
    seen: set[tuple[str, str, str]] = set()
    for index, raw_release in enumerate(releases):
        context = f"release history releases[{index}]"
        if not isinstance(raw_release, dict):
            raise DiscoveryMetricsRegistryError(f"{context} must be an object")
        _check_fields(raw_release, _HISTORY_RELEASE_FIELDS, context)
        brand_id = raw_release["brand_id"]
        release_type = raw_release["release_type"]
        version = raw_release["version"]
        digest = raw_release["snapshot_sha256"]
        relative_path = raw_release["path"]
        if not isinstance(brand_id, str) or brand_id not in BRAND_IDS:
            raise DiscoveryMetricsRegistryError(f"{context}.brand_id is invalid")
        if not isinstance(release_type, str) or release_type not in _RELEASE_TYPES:
            raise DiscoveryMetricsRegistryError(f"{context}.release_type is invalid")
        if (
            not isinstance(version, str)
            or not _VERSION_RE.fullmatch(version)
            or version.casefold() == "unknown"
        ):
            raise DiscoveryMetricsRegistryError(f"{context}.version is invalid")
        if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
            raise DiscoveryMetricsRegistryError(f"{context}.snapshot_sha256 is invalid")
        if not isinstance(relative_path, str) or not relative_path.strip():
            raise DiscoveryMetricsRegistryError(f"{context}.path is invalid")
        identity = (brand_id, release_type, version)
        if identity in seen:
            raise DiscoveryMetricsRegistryError(
                "release history contains a duplicate version identity"
            )
        seen.add(identity)
        payload, actual_digest = _load_release_snapshot(
            registry_path,
            brand_id,
            release_type,
            version,
            digest,
            relative_path=relative_path,
        )
        _register_release_snapshot(
            release_snapshots,
            brand_id=brand_id,
            release_type=release_type,
            version=version,
            digest=actual_digest,
            payload=payload,
        )


def _parse_registry(data: object, registry_path: Path) -> DiscoveryMetricsRegistry:
    if not isinstance(data, dict):
        raise DiscoveryMetricsRegistryError("registry root must be an object")
    _check_fields(data, _REGISTRY_FIELDS, "registry")

    schema_version = data["schema_version"]
    if type(schema_version) is not int or schema_version != 1:
        raise DiscoveryMetricsRegistryError("schema_version must be integer 1")
    revision = data["registry_revision"]
    if (
        not isinstance(revision, str)
        or not revision.strip()
        or revision != revision.strip()
        or revision.casefold() == "unknown"
    ):
        raise DiscoveryMetricsRegistryError(
            "registry_revision must be a known non-empty string"
        )

    raw_brands = data["brands"]
    if not isinstance(raw_brands, list):
        raise DiscoveryMetricsRegistryError("brands must be an array")
    brands: list[DiscoveryMetricsRegistryBrand] = []
    release_snapshots: dict[tuple[str, str, str], _ReleaseSnapshot] = {}
    seen: set[str] = set()
    for index, raw_brand in enumerate(raw_brands):
        context = f"brands[{index}]"
        if not isinstance(raw_brand, dict):
            raise DiscoveryMetricsRegistryError(f"{context} must be an object")
        _check_fields(raw_brand, _BRAND_FIELDS, context)
        brand_id = raw_brand["brand_id"]
        if not isinstance(brand_id, str) or brand_id not in BRAND_IDS:
            raise DiscoveryMetricsRegistryError(f"{context} has unknown brand ID")
        if brand_id in seen:
            raise DiscoveryMetricsRegistryError(f"duplicate brand ID: {brand_id}")
        seen.add(brand_id)
        brands.append(
            DiscoveryMetricsRegistryBrand(
                brand_id=brand_id,
                active_geo_core_version=_version(
                    raw_brand["active_geo_core_version"],
                    "active_geo_core_version",
                    brand_id,
                    registry_path,
                    release_snapshots,
                ),
                active_exploration_queue_version=_version(
                    raw_brand["active_exploration_queue_version"],
                    "active_exploration_queue_version",
                    brand_id,
                    registry_path,
                    release_snapshots,
                ),
                active_alias_version=_version(
                    raw_brand["active_alias_version"],
                    "active_alias_version",
                    brand_id,
                    registry_path,
                    release_snapshots,
                ),
            )
        )
    if seen != BRAND_IDS:
        missing = ", ".join(sorted(BRAND_IDS - seen))
        raise DiscoveryMetricsRegistryError(
            f"registry must include every known brand; missing: {missing}"
        )
    _load_release_history(registry_path, release_snapshots)
    brands.sort(key=lambda brand: brand.brand_id)
    return DiscoveryMetricsRegistry(
        schema_version=schema_version,
        registry_revision=revision,
        brands=tuple(brands),
        _release_snapshots=tuple(
            release_snapshots[key] for key in sorted(release_snapshots)
        ),
    )


def load_discovery_metrics_registry(
    path: Path | str | None = None,
) -> DiscoveryMetricsRegistry:
    """Load and validate the registry without writing files or opening databases."""
    registry_path = Path(path) if path is not None else REGISTRY_PATH
    try:
        content = registry_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DiscoveryMetricsRegistryError(
            "cannot read discovery metrics registry"
        ) from exc
    except UnicodeDecodeError as exc:
        raise DiscoveryMetricsRegistryError(
            "discovery metrics registry must be UTF-8"
        ) from exc
    try:
        data = json.loads(content, object_pairs_hook=_reject_duplicate_keys)
    except json.JSONDecodeError as exc:
        raise DiscoveryMetricsRegistryError(
            "discovery metrics registry contains invalid JSON"
        ) from exc
    return _parse_registry(data, registry_path)

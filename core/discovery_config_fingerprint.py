"""Stable fingerprints for the proven effective capture configuration fields."""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Mapping

UNKNOWN_CONFIG_FINGERPRINT = "unknown"


# Channel and platform are separate comparison dimensions. Requested options,
# credentials and runtime metadata are not evidence of effective configuration.
def fingerprint_effective_config(capture_settings: Mapping[str, object] | None) -> str:
    """Return a versioned SHA-256 fingerprint, or unknown if evidence is incomplete.

    Only proven model, collector implementation and effective mode values are
    fingerprinted. Request values, channel, credentials and volatile fields are
    excluded. Missing or malformed evidence cannot form a comparable queue and
    therefore returns the shared unknown sentinel.
    """
    if not isinstance(capture_settings, Mapping):
        return UNKNOWN_CONFIG_FINGERPRINT

    model = capture_settings.get("effective_model")
    implementation_id = capture_settings.get("collector_implementation_id")
    deep_mode = capture_settings.get("effective_deep_mode")
    web_search = capture_settings.get("effective_web_search")
    if (
        not isinstance(model, str)
        or not model.strip()
        or not isinstance(implementation_id, str)
        or not implementation_id.strip()
        or type(deep_mode) is not bool
        or type(web_search) is not bool
    ):
        return UNKNOWN_CONFIG_FINGERPRINT

    canonical = {
        "effective_model": unicodedata.normalize("NFC", model.strip()),
        "collector_implementation_id": unicodedata.normalize(
            "NFC", implementation_id.strip()
        ),
        "effective_deep_mode": deep_mode,
        "effective_web_search": web_search,
    }
    serialized = json.dumps(
        canonical,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    digest = hashlib.sha256(serialized).hexdigest()
    return f"sha256:v1:{digest}"

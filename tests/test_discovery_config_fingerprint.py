from hashlib import sha256

import pytest

from core.discovery_config_fingerprint import (
    UNKNOWN_CONFIG_FINGERPRINT,
    fingerprint_effective_config,
)


def settings(**overrides):
    result = {
        "effective_model": "kimi-k3",
        "collector_implementation_id": "kimi-api/v1",
        "effective_deep_mode": False,
        "effective_web_search": True,
    }
    result.update(overrides)
    return result


def test_fingerprint_is_stable_for_same_effective_configuration():
    first = fingerprint_effective_config(settings())
    second = fingerprint_effective_config(
        {
            "effective_web_search": True,
            "effective_model": "kimi-k3",
            "collector_implementation_id": "kimi-api/v1",
            "effective_deep_mode": False,
        }
    )

    assert first == second
    assert first.startswith("sha256:v1:")


@pytest.mark.parametrize(
    "change",
    [
        {"effective_model": "kimi-k2"},
        {"collector_implementation_id": "kimi-api/v2"},
        {"effective_deep_mode": True},
        {"effective_web_search": False},
    ],
)
def test_fingerprint_changes_when_an_effective_value_changes(change):
    assert fingerprint_effective_config(settings()) != fingerprint_effective_config(
        settings(**change)
    )


def test_fingerprint_normalizes_unicode_strings_to_nfc():
    composed = fingerprint_effective_config(settings(effective_model="café"))
    decomposed = fingerprint_effective_config(settings(effective_model="cafe\u0301"))

    assert composed == decomposed


def test_requested_options_channel_secrets_and_runtime_fields_do_not_affect_fingerprint():
    first = fingerprint_effective_config(settings())
    second = fingerprint_effective_config(
        settings(
            channel="api",
            model="requested-model",
            requested_deep_mode=True,
            requested_web_search=False,
            api_key="never-hash-this",
            collected_at="2026-10-28T12:00:00Z",
        )
    )

    assert first == second
    assert "never-hash-this" not in first


@pytest.mark.parametrize(
    "config",
    [
        None,
        {},
        {
            "effective_model": "kimi-k3",
            "effective_deep_mode": False,
            "effective_web_search": True,
        },
        {
            "effective_model": "kimi-k3",
            "effective_deep_mode": None,
            "effective_web_search": True,
            "collector_implementation_id": "kimi-api/v1",
        },
        {
            "effective_model": "kimi-k3",
            "effective_deep_mode": False,
            "effective_web_search": 1,
            "collector_implementation_id": "kimi-api/v1",
        },
        {
            "effective_model": " ",
            "effective_deep_mode": False,
            "effective_web_search": True,
            "collector_implementation_id": "kimi-api/v1",
        },
        {
            "effective_model": "kimi-k3",
            "effective_deep_mode": False,
            "effective_web_search": True,
            "collector_implementation_id": " ",
        },
    ],
)
def test_missing_or_unproven_effective_values_are_unknown(config):
    assert fingerprint_effective_config(config) == UNKNOWN_CONFIG_FINGERPRINT


def test_fingerprint_uses_sha256_v1_over_sorted_compact_utf8_json():
    canonical = (
        b'{"collector_implementation_id":"kimi-api/v1","effective_deep_mode":false,'
        b'"effective_model":"kimi-k3","effective_web_search":true}'
    )
    expected = "sha256:v1:" + sha256(canonical).hexdigest()

    assert fingerprint_effective_config(settings()) == expected

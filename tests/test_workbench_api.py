import hashlib
import json
from datetime import UTC

import pytest
from db_fixture import make_store
from fastapi.testclient import TestClient

from workbench.api import create_app
from workbench.store import Store, now


class RuntimeStub:
    demo = False
    def health(self):
        return {'status': 'ok', 'demo': False, 'worker_alive': False}
    def capabilities(self):
        return {'platforms': [], 'scenes': [], 'questions_count': 0, 'source_status': 'not_loaded', 'demo': False}


class DemoRuntime(RuntimeStub):
    demo = True
    def health(self):
        return {'status': 'ok', 'demo': True, 'worker_alive': False}


@pytest.fixture
def context(tmp_path):
    store = make_store(tmp_path / 'test.db')
    client = TestClient(create_app(store, RuntimeStub()), base_url='http://localhost')
    return store, client


def diagnosis(store, action='create_article'):
    return store.insert('diagnoses', {'brand_id': 'hepu', 'kind': 'product_incomplete', 'title': '完善资料', 'observation': '缺少规格', 'hypothesis': '需核实', 'suggested_action': action, 'acceptance': '核实规格', 'created_at': now()})


def _write_metrics_registry(
    tmp_path, *, published=True, exploration_only=False, exploration_alias=False
):
    pointers = {
        "geo_core": "active_geo_core_version",
        "alias": "active_alias_version",
        "exploration_queue": "active_exploration_queue_version",
    }
    releases = {
        "geo_core": {
            "question_set_id": "geo-core",
            "members": [
                {
                    "question_id": "q-u",
                    "question_version": "1",
                    "question_type": "unprompted_baseline",
                    "scenario": "recommendation",
                    "applicable_platforms": ["DeepSeek"],
                    "pair_id": None,
                },
                {
                    "question_id": "q-b",
                    "question_version": "1",
                    "question_type": "branded_baseline",
                    "scenario": "recommendation",
                    "applicable_platforms": ["DeepSeek"],
                    "pair_id": None,
                },
            ],
        },
        "alias": {
            "published_at": "2026-10-01T00:00:00+00:00",
            "aliases": [
                {
                    "value": "HEPU",
                    "source": "brand-approved",
                    "review_status": "approved",
                    "effective_at": "2026-10-01T00:00:00+00:00",
                }
            ],
        },
    }
    if exploration_only:
        releases = {
            "exploration_queue": {
                "queue_id": "hepu-exploration",
                "members": [
                    {
                        "question_id": "q-e",
                        "question_version": "1",
                        "question_type": "exploration",
                        "scenario": "recommendation",
                        "applicable_platforms": ["DeepSeek"],
                        "pair_id": None,
                    }
                ],
            },
        }
        if exploration_alias:
            releases["alias"] = {
                "published_at": "2026-10-01T00:00:00+00:00",
                "aliases": [
                    {
                        "value": "HEPU",
                        "source": "brand-approved",
                        "review_status": "approved",
                        "effective_at": "2026-10-01T00:00:00+00:00",
                    }
                ],
            }
    brands = []
    for brand_id in ("hongdetang", "hepu", "mediste"):
        item = {"brand_id": brand_id, **{field: None for field in pointers.values()}}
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
                envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
            path = (
                tmp_path
                / "discovery_metrics_releases"
                / brand_id
                / release_type
                / f"{version}.json"
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
            item[pointers[release_type]] = (
                {"version": version, "snapshot_sha256": hashlib.sha256(raw).hexdigest()}
                if published
                else None
            )
        brands.append(item)
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "registry_revision": "test-v1",
                "brands": brands,
            }
        ),
        encoding="utf-8",
    )
    return registry_path


def _history_entry(tmp_path, brand_id, release_type, version):
    relative_path = f"{brand_id}/{release_type}/{version}.json"
    snapshot_path = (
        tmp_path / "discovery_metrics_releases" / relative_path
    )
    envelope = json.loads(snapshot_path.read_text(encoding="utf-8"))
    canonical = json.dumps(
        envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return {
        "brand_id": brand_id,
        "release_type": release_type,
        "version": version,
        "path": relative_path,
        "snapshot_sha256": hashlib.sha256(canonical).hexdigest(),
    }


def _write_history_catalog(tmp_path, releases):
    (tmp_path / "discovery_metrics_release_history.json").write_text(
        json.dumps({"schema_version": 1, "releases": releases}),
        encoding="utf-8",
    )


def _insert_discovery_window(
    store,
    window_id,
    *,
    brand_id="hepu",
    is_mock=False,
    status="closed",
    end_at="2026-10-02T00:00:00+00:00",
    coverage=None,
):
    batch_id = f"{window_id}-batch"
    store.insert(
        "batches",
        {
            "id": batch_id,
            "status": "finished",
            "planned": 1,
            "completed": 1,
            "failed": 0,
            "created_at": end_at,
            "brand_ids": [brand_id],
            "platforms": ["DeepSeek"],
            "mode": "api",
            "is_mock": is_mock,
        },
    )
    store.insert(
        "discovery_windows",
        {
            "id": window_id,
            "batch_id": batch_id,
            "brand_id": brand_id,
            "geo_core_version": "geo-core-v1",
            "member_set_digest": "members-digest",
            "alias_version": "aliases-v1",
            "sampling_rule_version": "sampling-v1",
            "start_at": "2026-10-01T00:00:00+00:00",
            "end_at": end_at,
            "status": status,
            "plan_status": "available",
            "plan_snapshot": {"private": "must not be returned"},
            "coverage_snapshot": coverage or {
                "expected_slots": 1,
                "scheduled_slots": 1,
                "successful_slots": 1,
                "failed_slots": 0,
                "missing_slots": 0,
                "duplicate_slots": 0,
                "unknown_slots": 0,
                "unscheduled_slots": 0,
                "incomplete_slots": 0,
                "coverage_ratio": 1.0,
                "coverage_complete": True,
            },
            "coverage_digest": "coverage-digest",
            "closed_at": end_at if status == "closed" else None,
            "created_at": end_at,
        },
    )


def test_discovery_windows_list_is_brand_environment_scoped_and_read_only(
    context, monkeypatch
):
    store, client = context
    _insert_discovery_window(
        store,
        "hepu-prod-new",
        end_at="2026-10-05T00:00:00+00:00",
        coverage={
            "expected_slots": 2,
            "scheduled_slots": 1,
            "successful_slots": 1,
            "failed_slots": 0,
            "missing_slots": 1,
            "duplicate_slots": 0,
            "unknown_slots": 0,
            "unscheduled_slots": 1,
            "incomplete_slots": 1,
            "coverage_ratio": 0.5,
            "coverage_complete": False,
            "slots": [{"attempt_count": 99}],
        },
    )
    _insert_discovery_window(
        store, "hepu-prod-old", end_at="2026-10-03T00:00:00+00:00"
    )
    _insert_discovery_window(
        store, "hepu-demo", is_mock=True, end_at="2026-10-06T00:00:00+00:00"
    )
    _insert_discovery_window(
        store, "other-brand", brand_id="mediste", end_at="2026-10-07T00:00:00+00:00"
    )
    _insert_discovery_window(
        store,
        "hepu-open",
        status="open",
        end_at="2026-10-08T00:00:00+00:00",
    )
    before = {
        "batches": len(store.list("batches", include_mock=True)),
        "windows": len(store.list("discovery_windows")),
    }
    read_calls = []
    original_read_connection = store.read_connection

    def read_connection():
        read_calls.append(True)
        return original_read_connection()

    monkeypatch.setattr(store, "read_connection", read_connection)
    with monkeypatch.context() as read_only_guard:
        read_only_guard.setattr(
            store,
            "connect",
            lambda: (_ for _ in ()).throw(AssertionError("read-only listing must not open a write connection")),
        )
        response = client.get(
            "/api/discovery/windows", params={"brand_id": "hepu"}
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["brand_id"] == "hepu"
    assert [item["id"] for item in payload["items"]] == [
        "hepu-prod-new",
        "hepu-prod-old",
    ]
    incomplete = payload["items"][0]
    assert incomplete["coverage"]["coverage_complete"] is False
    assert incomplete["coverage"]["expected_slots"] == 2
    assert "slots" not in incomplete["coverage"]
    assert "plan_snapshot" not in incomplete
    assert "answer" not in incomplete
    assert read_calls
    assert before == {
        "batches": len(store.list("batches", include_mock=True)),
        "windows": len(store.list("discovery_windows")),
    }
    demo_client = TestClient(create_app(store, DemoRuntime()), base_url="http://localhost")
    demo_response = demo_client.get(
        "/api/discovery/windows", params={"brand_id": "hepu"}
    )
    assert demo_response.status_code == 200
    assert [item["id"] for item in demo_response.json()["items"]] == ["hepu-demo"]


def test_discovery_windows_list_returns_empty_for_valid_brand_without_windows(context):
    _, client = context

    response = client.get("/api/discovery/windows", params={"brand_id": "mediste"})

    assert response.status_code == 200
    assert response.json() == {"brand_id": "mediste", "items": []}


def test_discovery_windows_list_validates_brand_and_caps_result_count(context):
    store, client = context
    for index in range(52):
        _insert_discovery_window(
            store,
            f"window-{index:02d}",
            end_at=f"2026-10-{index % 28 + 2:02d}T00:00:00+00:00",
        )

    invalid_brand = client.get(
        "/api/discovery/windows", params={"brand_id": "other"}
    )
    too_many = client.get(
        "/api/discovery/windows", params={"brand_id": "hepu", "limit": 51}
    )
    capped = client.get(
        "/api/discovery/windows", params={"brand_id": "hepu"}
    )

    assert invalid_brand.status_code == 422
    assert too_many.status_code == 422
    assert capped.status_code == 200
    assert len(capped.json()["items"]) == 50


def test_discovery_metrics_api_returns_unpublished_without_reading_store(
    monkeypatch, tmp_path
):
    import workbench.api as api_module
    from core.discovery_metrics_registry import load_discovery_metrics_registry

    registry_path = _write_metrics_registry(tmp_path, published=False)
    monkeypatch.setattr(
        api_module,
        "load_discovery_metrics_registry",
        lambda: load_discovery_metrics_registry(registry_path),
    )

    class NoReadStore:
        def list(self, *args, **kwargs):
            raise AssertionError("unpublished metrics must not read observations")

    client = TestClient(
        create_app(NoReadStore(), RuntimeStub()), base_url="http://localhost"
    )
    response = client.get("/api/discovery/metrics", params={"brand_id": "hepu"})

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "not_published"
    assert payload["brand_id"] == "hepu"
    assert payload["metrics"]["combined_fixed_baseline"]["rate"] is None
    assert payload["metrics"]["combined_fixed_baseline"]["denominator"] == 0
    assert payload["metrics"]["unprompted_natural_discovery"]["denominator"] == 0
    assert payload["metrics"]["branded_baseline"]["denominator"] == 0
    assert payload["data_quality"] == {
        "comparable": False,
        "reason_codes": ["fixed_question_set_not_published"],
        "cohort_count": 0,
        "valid_cohort_count": 0,
    }


def test_discovery_metrics_api_fixed_metrics_unpublished_without_geo_core(
    monkeypatch, tmp_path
):
    import workbench.api as api_module
    from core.discovery_metrics_registry import load_discovery_metrics_registry

    registry_path = _write_metrics_registry(tmp_path, published=False)
    monkeypatch.setattr(
        api_module,
        "load_discovery_metrics_registry",
        lambda: load_discovery_metrics_registry(registry_path),
    )

    class NoReadStore:
        def list(self, *args, **kwargs):
            raise AssertionError("unpublished discovery releases must not read Store")

    client = TestClient(
        create_app(NoReadStore(), RuntimeStub()), base_url="http://localhost"
    )
    response = client.get("/api/discovery/metrics", params={"brand_id": "hepu"})

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "not_published"
    assert payload["metrics"]["combined_fixed_baseline"]["rate"] is None
    assert payload["metrics"]["combined_fixed_baseline"]["denominator"] == 0
    assert payload["data_quality"]["reason_codes"] == [
        "fixed_question_set_not_published"
    ]
    assert payload["exploration"]["status"] == "not_published"
    assert payload["exploration"]["metric"] is None


def test_exploration_metrics_are_available_without_geo_core(
    monkeypatch, tmp_path
):
    import workbench.api as api_module
    from core.discovery_metrics_registry import load_discovery_metrics_registry

    registry_path = _write_metrics_registry(
        tmp_path, exploration_only=True, exploration_alias=True
    )
    monkeypatch.setattr(
        api_module,
        "load_discovery_metrics_registry",
        lambda: load_discovery_metrics_registry(registry_path),
    )
    store = make_store(tmp_path / "exploration-api.db")
    store.upsert_question(
        {
            "id": "q-e",
            "brand_id": "hepu",
            "prompt": "探索问题",
            "platforms": ["DeepSeek"],
            "created_at": "2026-10-29T00:00:00+00:00",
            "updated_at": "2026-10-29T00:00:00+00:00",
        }
    )
    store.save_observation(
        {
            "id": "obs_exploration1",
            "brand_id": "hepu",
            "question_id": "q-e",
            "question_version": "1",
            "question_type": "exploration",
            "exploration_queue_id": "hepu-exploration",
            "exploration_queue_version": "exploration_queue-v1",
            "alias_version": "alias-v1",
            "effective_config_fingerprint": "sha256:v1:" + "a" * 64,
            "status": "completed",
            "answer": "回答中包含 HEPU",
            "platform": "DeepSeek",
            "channel": "api",
            "collected_at": "2026-10-29T00:00:00+00:00",
            "raw_capture": {"text": "回答中包含 HEPU"},
        }
    )
    client = TestClient(create_app(store, RuntimeStub()), base_url="http://localhost")

    response = client.get("/api/discovery/metrics", params={"brand_id": "hepu"})

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "not_published"
    assert payload["metrics"]["combined_fixed_baseline"]["rate"] is None
    assert payload["metrics"]["combined_fixed_baseline"]["denominator"] == 0
    assert payload["cohorts"] == []
    assert payload["exploration"]["status"] == "ready"
    assert payload["exploration"]["metric"]["numerator"] == 1
    assert payload["exploration"]["metric"]["denominator"] == 1
    assert payload["exploration"]["metric"]["rate"] == 1
    assert payload["exploration"]["cohorts"][0]["queue_id"] == "hepu-exploration"
    assert "metrics" not in payload["exploration"]["cohorts"][0]
    assert [
        item["question_type"]
        for item in payload["exploration"]["cohorts"][0]["independent_by_type"]
    ] == ["exploration"]


def test_exploration_metrics_do_not_use_unpublished_aliases(monkeypatch, tmp_path):
    import workbench.api as api_module
    from core.discovery_metrics_registry import load_discovery_metrics_registry

    registry_path = _write_metrics_registry(tmp_path, exploration_only=True)
    monkeypatch.setattr(
        api_module,
        "load_discovery_metrics_registry",
        lambda: load_discovery_metrics_registry(registry_path),
    )
    store = make_store(tmp_path / "exploration-no-alias.db")
    store.upsert_question(
        {
            "id": "q-e",
            "brand_id": "hepu",
            "prompt": "探索问题",
            "platforms": ["DeepSeek"],
            "created_at": "2026-10-29T00:00:00+00:00",
            "updated_at": "2026-10-29T00:00:00+00:00",
        }
    )
    store.save_observation(
        {
            "id": "obs_exploration_missing_alias",
            "brand_id": "hepu",
            "question_id": "q-e",
            "question_version": "1",
            "question_type": "exploration",
            "exploration_queue_id": "hepu-exploration",
            "exploration_queue_version": "exploration_queue-v1",
            "alias_version": "unknown",
            "effective_config_fingerprint": "sha256:v1:" + "a" * 64,
            "status": "completed",
            "answer": "回答中包含 HEPU",
            "platform": "DeepSeek",
            "channel": "api",
            "collected_at": "2026-10-29T00:00:00+00:00",
            "raw_capture": {"text": "回答中包含 HEPU"},
        }
    )
    client = TestClient(create_app(store, RuntimeStub()), base_url="http://localhost")

    payload = client.get(
        "/api/discovery/metrics", params={"brand_id": "hepu"}
    ).json()

    assert payload["status"] == "not_published"
    assert payload["exploration"]["status"] == "not_comparable"
    assert payload["exploration"]["metric"]["rate"] is None
    assert any(
        item["question_type"] == "exploration"
        and ["alias_set_missing", 1] in item["exclusions"]
        for item in payload["exploration"]["cohorts"][0]["independent_by_type"]
    )


def test_discovery_metrics_api_rejects_unknown_brand_and_invalid_time_window(context):
    _, client = context

    assert client.get("/api/discovery/metrics").status_code == 422
    assert (
        client.get("/api/discovery/metrics", params={"brand_id": "unknown"}).status_code
        == 422
    )
    assert (
        client.get(
            "/api/discovery/metrics",
            params={
                "brand_id": "hepu",
                "start_at": "2026-10-29T00:00:00",
            },
        ).status_code
        == 422
    )
    assert (
        client.get(
            "/api/discovery/metrics",
            params={
                "brand_id": "hepu",
                "start_at": "2026-10-30T00:00:00Z",
                "end_at": "2026-10-29T00:00:00Z",
            },
        ).status_code
        == 422
    )


def test_discovery_metrics_api_returns_three_rates_and_breakdowns(
    monkeypatch, tmp_path
):
    import workbench.api as api_module
    from core.discovery_metrics_registry import load_discovery_metrics_registry

    registry_path = _write_metrics_registry(tmp_path)
    monkeypatch.setattr(
        api_module,
        "load_discovery_metrics_registry",
        lambda: load_discovery_metrics_registry(registry_path),
    )
    store = make_store(tmp_path / "metrics-api.db")
    for question_id in ("q-u", "q-b"):
        store.upsert_question(
            {
                "id": question_id,
                "brand_id": "hepu",
                "prompt": "固定问题",
                "platforms": ["DeepSeek"],
                "created_at": "2026-10-29T00:00:00+00:00",
                "updated_at": "2026-10-29T00:00:00+00:00",
            }
        )
    for observation_id, question_id, answer in (
        ("obs_u1", "q-u", "回答包含 HEPU"),
        ("obs_u2", "q-u", "回答未提及品牌"),
        ("obs_b1", "q-b", "回答包含 HEPU"),
        ("obs_mock1", "q-u", "演示回答包含 HEPU"),
    ):
        store.save_observation(
            {
                "id": observation_id,
                "brand_id": "hepu",
                "question_id": question_id,
                "question_version": "1",
                "question_type": (
                    "unprompted_baseline"
                    if question_id == "q-u"
                    else "branded_baseline"
                ),
                "geo_core_version": "geo_core-v1",
                "alias_version": "alias-v1",
                "effective_config_fingerprint": "sha256:v1:" + "a" * 64,
                "status": "completed",
                "answer": answer,
                "platform": "DeepSeek",
                "channel": "api",
                "collected_at": "2026-10-29T00:00:00+00:00",
                "is_mock": observation_id == "obs_mock1",
                "raw_capture": {"text": answer},
            }
        )
    store.save_observation(
        {
            "id": "imp_imported1",
            "brand_id": "hepu",
            "source": "wecom",
            "external_id": "remote-1",
            "raw_record": {
                "record_id": "remote-1",
                "fields": {
                    "brand_id": "hepu",
                    "question_id": "q-u",
                    "question_version": "1",
                    "question_type": "unprompted_baseline",
                    "geo_core_version": "geo_core-v1",
                    "alias_version": "alias-v1",
                    "effective_config_fingerprint": "sha256:v1:" + "a" * 64,
                    "status": "completed",
                    "answer": "导入回答包含 HEPU",
                    "platform": "DeepSeek",
                    "channel": "api",
                    "collected_at": "2026-10-29T00:00:00+00:00",
                    "is_mock": False,
                },
            },
            "status": "completed",
            "answer": "ignored imported derived answer",
            "platform": "DeepSeek",
            "channel": "api",
            "collected_at": "2026-10-29T00:00:00+00:00",
            "is_mock": False,
        }
    )
    client = TestClient(create_app(store, RuntimeStub()), base_url="http://localhost")

    # Untrusted-origin rows must be written through the real store so the
    # read-only metric path classifies them from SQLite instead of a stub.
    untrusted_rows = [
                    {
                        "id": "legacy-batch-row",
                        "brand_id": "hepu",
                        "question_id": "q-u",
                        "question_version": 1,
                        "question_type": "unprompted_baseline",
                        "geo_core_version": "geo_core-v1",
                        "alias_version": "alias-v1",
                        "effective_config_fingerprint": "sha256:v1:" + "a" * 64,
                        "status": "completed",
                        "answer": "Unknown legacy row contains HEPU",
                        "raw_capture": "Unknown legacy row contains HEPU",
                        "platform": "DeepSeek",
                        "channel": "api",
                        "collected_at": "2026-10-29T00:00:00+00:00",
                    },
                    {
                        "id": "obs_conflicting-import",
                        "brand_id": "hepu",
                        "source": "wecom",
                        "raw_record": {
                            "record_id": "conflicting-import",
                            "fields": {
                                "brand_id": "hepu",
                                "question_id": "q-u",
                                "question_version": "1",
                                "question_type": "unprompted_baseline",
                                "geo_core_version": "geo_core-v1",
                                "alias_version": "alias-v1",
                                "effective_config_fingerprint": "sha256:v1:" + "a" * 64,
                                "status": "completed",
                                "answer": "Conflicting row contains HEPU",
                                "platform": "DeepSeek",
                                "channel": "api",
                                "collected_at": "2026-10-29T00:00:00+00:00",
                                "is_mock": False,
                            },
                        },
                    },
                    {
                        "id": "imp_unknown-question",
                        "brand_id": "hepu",
                        "source": "wecom",
                        "raw_record": {
                            "record_id": "unknown-question",
                            "fields": {
                                "brand_id": "hepu",
                                "question_id": "upstream-question-unknown",
                                "question_version": "1",
                                "question_type": "unprompted_baseline",
                                "geo_core_version": "geo_core-v1",
                                "alias_version": "alias-v1",
                                "effective_config_fingerprint": "sha256:v1:" + "a" * 64,
                                "status": "completed",
                                "answer": "未知问题来源记录中包含 HEPU",
                                "platform": "DeepSeek",
                                "channel": "api",
                                "collected_at": "2026-10-29T00:00:00+00:00",
                                "is_mock": False,
                            },
                        },
                    },
    ]
    for row in untrusted_rows:
        store.save_observation(dict(row))

    with store.connect() as monitor:
        before = (
            monitor.execute("PRAGMA data_version").fetchone()[0],
            *(
                monitor.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("observations", "batches", "jobs")
            ),
        )
        response = client.get("/api/discovery/metrics", params={"brand_id": "hepu"})
        after = (
            monitor.execute("PRAGMA data_version").fetchone()[0],
            *(
                monitor.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("observations", "batches", "jobs")
            ),
        )
    assert before == after

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ready"
    metrics = payload["cohorts"][0]["metrics"]
    assert payload["metrics"] == metrics
    assert payload["data_quality"] == {
        "comparable": True,
        "reason_codes": [
            "geo_core_member_missing",
            "question_id_missing",
            "source_identity_conflict",
            "source_identity_unknown",
            "sqlite_question_mapping_missing",
        ],
        "cohort_count": 1,
        "valid_cohort_count": 1,
    }
    assert (
        metrics["combined_fixed_baseline"]["numerator"],
        metrics["combined_fixed_baseline"]["denominator"],
    ) == (3, 4), payload["source_identity_diagnostics"]
    assert (
        metrics["unprompted_natural_discovery"]["numerator"],
        metrics["unprompted_natural_discovery"]["denominator"],
    ) == (2, 3)
    assert (
        metrics["branded_baseline"]["numerator"],
        metrics["branded_baseline"]["denominator"],
    ) == (1, 1)
    assert "导入回答包含 HEPU" not in response.text
    assert "ignored imported derived answer" not in response.text
    assert "Unknown legacy row contains HEPU" not in response.text
    assert "Conflicting row contains HEPU" not in response.text
    assert "未知问题来源记录中包含 HEPU" not in response.text
    assert payload["source_identity_diagnostics"] == [
        {"issue": "source_identity_conflict", "count": 1},
        {"issue": "source_identity_unknown", "count": 1},
    ]
    assert {
        (item["source_kind"], item["issue"]): item["count"]
        for item in payload["adapter_diagnostics"]
    }["sqlite_imported", "sqlite_question_mapping_missing"] == 1
    assert payload["cohorts"][0]["member_questions"]
    assert (
        payload["cohorts"][0]["metrics"]["combined_fixed_baseline"]["by_platform"][0][
            "denominator"
        ]
        == 4
    )

    empty = client.get(
        "/api/discovery/metrics",
        params={
            "brand_id": "hepu",
            "start_at": "2026-10-30T00:00:00Z",
        },
    ).json()
    assert empty["status"] == "insufficient_data"
    assert empty["cohorts"] == []
    assert empty["metrics"]["combined_fixed_baseline"]["rate"] is None
    assert empty["metrics"]["combined_fixed_baseline"]["denominator"] == 0
    assert empty["data_quality"] == {
        "comparable": False,
        "reason_codes": ["no_observations_in_scope"],
        "cohort_count": 0,
        "valid_cohort_count": 0,
    }
    assert empty["published_scope"]["geo_core_version"] == "geo_core-v1"

    bad_platform = client.get(
        "/api/discovery/metrics",
        params={
            "brand_id": "hepu",
            "platforms": "UnknownPlatform",
        },
    )
    assert bad_platform.status_code == 422


def test_discovery_metrics_api_separates_partial_metric_availability(
    monkeypatch, tmp_path
):
    import workbench.api as api_module
    from core.discovery_metrics_registry import load_discovery_metrics_registry

    registry_path = _write_metrics_registry(tmp_path)
    monkeypatch.setattr(
        api_module,
        "load_discovery_metrics_registry",
        lambda: load_discovery_metrics_registry(registry_path),
    )
    store = make_store(tmp_path / "partial-metrics-api.db")
    store.upsert_question(
        {
            "id": "q-u",
            "brand_id": "hepu",
            "prompt": "固定问题",
            "platforms": ["DeepSeek"],
            "created_at": "2026-10-29T00:00:00+00:00",
            "updated_at": "2026-10-29T00:00:00+00:00",
        }
    )
    store.save_observation(
        {
            "id": "obs_partial",
            "brand_id": "hepu",
            "question_id": "q-u",
            "question_version": "1",
            "question_type": "unprompted_baseline",
            "geo_core_version": "geo_core-v1",
            "alias_version": "alias-v1",
            "effective_config_fingerprint": "sha256:v1:" + "a" * 64,
            "status": "completed",
            "answer": "没有品牌提及",
            "platform": "DeepSeek",
            "channel": "api",
            "collected_at": "2026-10-29T00:00:00+00:00",
            "is_mock": False,
        }
    )
    client = TestClient(create_app(store, RuntimeStub()), base_url="http://localhost")

    payload = client.get("/api/discovery/metrics", params={"brand_id": "hepu"}).json()

    assert payload["status"] == "ready"
    assert payload["data_quality"]["comparable"] is True
    assert payload["metrics"] == payload["cohorts"][0]["metrics"]
    assert payload["metrics"]["combined_fixed_baseline"]["rate"] == 0
    assert payload["metrics"]["combined_fixed_baseline"]["denominator"] == 1
    assert payload["metrics"]["branded_baseline"]["status"] == "insufficient_data"
    assert payload["metrics"]["branded_baseline"]["rate"] is None
    assert payload["metrics"]["branded_baseline"]["denominator"] == 0


def test_discovery_metrics_api_reads_history_without_active_pointer_and_compares_windows(
    monkeypatch, tmp_path
):
    import workbench.api as api_module
    from core.discovery_metrics_registry import load_discovery_metrics_registry

    registry_path = _write_metrics_registry(tmp_path, published=False)
    history = [
        _history_entry(tmp_path, "hepu", "geo_core", "geo_core-v1"),
        _history_entry(tmp_path, "hepu", "alias", "alias-v1"),
    ]
    _write_history_catalog(tmp_path, history)
    monkeypatch.setattr(
        api_module,
        "load_discovery_metrics_registry",
        lambda: load_discovery_metrics_registry(registry_path),
    )
    store = make_store(tmp_path / "historical-metrics-api.db")
    store.upsert_question(
        {
            "id": "q-u",
            "brand_id": "hepu",
            "prompt": "固定问题",
            "platforms": ["DeepSeek"],
            "created_at": "2026-10-29T00:00:00+00:00",
            "updated_at": "2026-10-29T00:00:00+00:00",
        }
    )
    for observation_id, collected_at, answer in (
        ("obs_hist1", "2026-10-28T12:00:00+00:00", "回答提到 HEPU"),
        ("obs_hist2", "2026-10-29T12:00:00+00:00", "回答未提到品牌"),
    ):
        store.save_observation(
            {
                "id": observation_id,
                "brand_id": "hepu",
                "question_id": "q-u",
                "question_version": "1",
                "question_type": "unprompted_baseline",
                "geo_core_version": "geo_core-v1",
                "alias_version": "alias-v1",
                "effective_config_fingerprint": "sha256:v1:" + "a" * 64,
                "status": "completed",
                "answer": answer,
                "platform": "DeepSeek",
                "channel": "api",
                "collected_at": collected_at,
                "is_mock": False,
            }
        )
    client = TestClient(create_app(store, RuntimeStub()), base_url="http://localhost")

    first = client.get(
        "/api/discovery/metrics",
        params={
            "brand_id": "hepu",
            "start_at": "2026-10-28T00:00:00+00:00",
            "end_at": "2026-10-29T00:00:00+00:00",
        },
    ).json()
    second = client.get(
        "/api/discovery/metrics",
        params={
            "brand_id": "hepu",
            "start_at": "2026-10-29T00:00:00+00:00",
            "end_at": "2026-10-30T00:00:00+00:00",
        },
    ).json()

    first_cohort = first["cohorts"][0]
    second_cohort = second["cohorts"][0]
    assert first["status"] == second["status"] == "ready"
    assert first["published_scope"]["geo_core_version"] is None
    assert first["published_scope"]["geo_core_versions"] == ["geo_core-v1"]
    assert first_cohort["queue_version"] == "geo_core-v1"
    assert first_cohort["cohort_id"] == second_cohort["cohort_id"]
    assert first_cohort["metrics"]["unprompted_natural_discovery"]["rate"] == 1
    assert second_cohort["metrics"]["unprompted_natural_discovery"]["rate"] == 0
    assert first_cohort["metrics"]["unprompted_natural_discovery"]["denominator"] == 1
    assert second_cohort["metrics"]["unprompted_natural_discovery"]["denominator"] == 1


def test_discovery_metrics_api_keeps_multiple_cohorts_separate(monkeypatch, tmp_path):
    import workbench.api as api_module
    from core.discovery_metrics_registry import load_discovery_metrics_registry

    registry_path = _write_metrics_registry(tmp_path)
    monkeypatch.setattr(
        api_module,
        "load_discovery_metrics_registry",
        lambda: load_discovery_metrics_registry(registry_path),
    )
    store = make_store(tmp_path / "multiple-cohorts-api.db")
    store.upsert_question(
        {
            "id": "q-u",
            "brand_id": "hepu",
            "prompt": "固定问题",
            "platforms": ["DeepSeek"],
            "created_at": "2026-10-29T00:00:00+00:00",
            "updated_at": "2026-10-29T00:00:00+00:00",
        }
    )
    for observation_id, channel in (("obs_api", "api"), ("obs_web", "web")):
        store.save_observation(
            {
                "id": observation_id,
                "brand_id": "hepu",
                "question_id": "q-u",
                "question_version": "1",
                "question_type": "unprompted_baseline",
                "geo_core_version": "geo_core-v1",
                "alias_version": "alias-v1",
                "effective_config_fingerprint": "sha256:v1:" + "a" * 64,
                "status": "completed",
                "answer": "回答包含 HEPU",
                "platform": "DeepSeek",
                "channel": channel,
                "collected_at": "2026-10-29T00:00:00+00:00",
                "is_mock": False,
            }
        )
    client = TestClient(create_app(store, RuntimeStub()), base_url="http://localhost")

    payload = client.get("/api/discovery/metrics", params={"brand_id": "hepu"}).json()

    assert payload["status"] == "ready"
    assert payload["metrics"] is None
    assert len(payload["cohorts"]) == 2
    assert payload["data_quality"] == {
        "comparable": False,
        "reason_codes": ["multiple_cohorts"],
        "cohort_count": 2,
        "valid_cohort_count": 2,
    }


def test_discovery_metrics_api_reports_unmapped_history_as_not_comparable(
    monkeypatch, tmp_path
):
    import workbench.api as api_module
    from core.discovery_metrics_registry import load_discovery_metrics_registry

    registry_path = _write_metrics_registry(tmp_path)
    monkeypatch.setattr(
        api_module,
        "load_discovery_metrics_registry",
        lambda: load_discovery_metrics_registry(registry_path),
    )
    store = make_store(tmp_path / "unmapped-metrics-api.db")
    store.save_observation(
        {
            "id": "imp_unmapped",
            "brand_id": "hepu",
            "source": "wecom",
            "external_id": "upstream-unknown",
            "raw_record": {
                "record_id": "upstream-unknown",
                "fields": {
                    "brand_id": "hepu",
                    "question_id": "upstream-question-unknown",
                    "question_version": "1",
                    "question_type": "unprompted_baseline",
                    "geo_core_version": "geo_core-v1",
                    "alias_version": "alias-v1",
                    "effective_config_fingerprint": "sha256:v1:" + "a" * 64,
                    "status": "completed",
                    "answer": "历史记录中提到 HEPU",
                    "platform": "DeepSeek",
                    "channel": "api",
                    "collected_at": "2026-10-29T00:00:00+00:00",
                    "is_mock": False,
                },
            },
            "status": "completed",
            "answer": "derived answer must not be used",
            "platform": "DeepSeek",
            "channel": "api",
            "collected_at": "2026-10-29T00:00:00+00:00",
            "is_mock": False,
        }
    )
    client = TestClient(create_app(store, RuntimeStub()), base_url="http://localhost")

    response = client.get("/api/discovery/metrics", params={"brand_id": "hepu"})
    payload = response.json()

    assert response.status_code == 200
    assert payload["status"] == "not_comparable"
    assert payload["metrics"] is None
    assert payload["cohorts"][0]["metrics"]["combined_fixed_baseline"]["rate"] is None
    assert payload["cohorts"][0]["metrics"]["combined_fixed_baseline"]["denominator"] == 0
    assert (
        "sqlite_question_mapping_missing" in payload["data_quality"]["reason_codes"]
    )
    assert payload["data_quality"]["cohort_count"] == 1
    assert payload["data_quality"]["valid_cohort_count"] == 0
    assert "derived answer must not be used" not in response.text


def test_discovery_metrics_api_does_not_fallback_unknown_version_to_active(
    monkeypatch, tmp_path
):
    import workbench.api as api_module
    from core.discovery_metrics_registry import load_discovery_metrics_registry

    registry_path = _write_metrics_registry(tmp_path)
    _write_history_catalog(tmp_path, [])
    monkeypatch.setattr(
        api_module,
        "load_discovery_metrics_registry",
        lambda: load_discovery_metrics_registry(registry_path),
    )
    store = make_store(tmp_path / "unknown-history-version.db")
    store.upsert_question(
        {
            "id": "q-u",
            "brand_id": "hepu",
            "prompt": "固定问题",
            "platforms": ["DeepSeek"],
            "created_at": "2026-10-29T00:00:00+00:00",
            "updated_at": "2026-10-29T00:00:00+00:00",
        }
    )
    store.save_observation(
        {
            "id": "obs_unknown_version",
            "brand_id": "hepu",
            "question_id": "q-u",
            "question_version": "1",
            "question_type": "unprompted_baseline",
            "geo_core_version": "geo_core-v0",
            "alias_version": "alias-v1",
            "effective_config_fingerprint": "sha256:v1:" + "a" * 64,
            "status": "completed",
            "answer": "回答提到 HEPU",
            "platform": "DeepSeek",
            "channel": "api",
            "collected_at": "2026-10-29T12:00:00+00:00",
            "is_mock": False,
        }
    )
    client = TestClient(create_app(store, RuntimeStub()), base_url="http://localhost")

    payload = client.get("/api/discovery/metrics", params={"brand_id": "hepu"}).json()

    assert payload["status"] == "not_comparable"
    assert payload["cohorts"] == []
    assert set(dict(payload["unassigned_exclusions"])) >= {
        "geo_core_version_mismatch"
    }


def test_discovery_metrics_api_distinguishes_failed_samples_from_incomparable(
    monkeypatch, tmp_path
):
    import workbench.api as api_module
    from core.discovery_metrics_registry import load_discovery_metrics_registry

    registry_path = _write_metrics_registry(tmp_path)
    monkeypatch.setattr(
        api_module,
        "load_discovery_metrics_registry",
        lambda: load_discovery_metrics_registry(registry_path),
    )
    store = make_store(tmp_path / "failed-metrics-api.db")
    store.upsert_question(
        {
            "id": "q-u",
            "brand_id": "hepu",
            "prompt": "固定问题",
            "platforms": ["DeepSeek"],
            "created_at": "2026-10-29T00:00:00+00:00",
            "updated_at": "2026-10-29T00:00:00+00:00",
        }
    )
    store.save_observation(
        {
            "id": "obs_failed",
            "brand_id": "hepu",
            "question_id": "q-u",
            "question_version": "1",
            "question_type": "unprompted_baseline",
            "geo_core_version": "geo_core-v1",
            "alias_version": "alias-v1",
            "effective_config_fingerprint": "sha256:v1:" + "a" * 64,
            "status": "failed",
            "answer": "",
            "platform": "DeepSeek",
            "channel": "api",
            "collected_at": "2026-10-29T00:00:00+00:00",
            "is_mock": False,
        }
    )
    client = TestClient(create_app(store, RuntimeStub()), base_url="http://localhost")

    payload = client.get("/api/discovery/metrics", params={"brand_id": "hepu"}).json()

    assert payload["status"] == "insufficient_data"
    assert payload["metrics"] is None
    assert payload["data_quality"]["comparable"] is False
    assert payload["data_quality"]["cohort_count"] == 1
    assert payload["data_quality"]["valid_cohort_count"] == 0
    assert payload["data_quality"]["reason_codes"] == [
        "answer_empty",
        "status_failed",
    ]
    for metric in payload["cohorts"][0]["metrics"].values():
        assert metric["denominator"] == 0
        assert metric["rate"] is None
        assert metric["status"] == "insufficient_data"


def test_discovery_metrics_api_returns_stable_503_for_invalid_registry(monkeypatch):
    import workbench.api as api_module
    from core.discovery_metrics_registry import DiscoveryMetricsRegistryError

    monkeypatch.setattr(
        api_module,
        "load_discovery_metrics_registry",
        lambda: (_ for _ in ()).throw(DiscoveryMetricsRegistryError("invalid")),
    )
    client = TestClient(
        create_app(object(), RuntimeStub()), base_url="http://localhost"
    )

    response = client.get("/api/discovery/metrics", params={"brand_id": "hepu"})

    assert response.status_code == 503
    assert response.json() == {"detail": "discovery registry is unavailable"}


def test_local_security_and_empty_real_metrics(context):
    _, client = context
    assert client.get('/api/health').status_code == 200
    assert client.get('/api/health', headers={'host': 'evil.example'}).status_code == 403
    assert client.post('/api/diagnoses/run', json={}, headers={'origin': 'https://evil.example'}).status_code == 403
    assert client.get('/api/overview').json()['metrics']['mention_rate'] is None
    assert client.get('/api/questions?brand_id=unknown').status_code == 422


def test_discovery_registry_api_reads_static_registry_without_database_changes(tmp_path):
    store = make_store(tmp_path / 'registry-api.db')
    client = TestClient(create_app(store, RuntimeStub()), base_url='http://localhost')

    with store.connect() as conn:
        before = (
            conn.execute('SELECT COUNT(*) FROM sqlite_master').fetchone()[0],
            conn.total_changes,
        )
    response = client.get('/api/discovery/registry')
    with store.connect() as conn:
        after = (
            conn.execute('SELECT COUNT(*) FROM sqlite_master').fetchone()[0],
            conn.total_changes,
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload['schema_version'] == 1
    assert payload['status'] == 'not_published'
    assert {brand['brand_id'] for brand in payload['brands']} == {
        'hongdetang', 'hepu', 'mediste',
    }
    assert all(brand['active_geo_core_version'] is None for brand in payload['brands'])
    assert before == after


def test_discovery_registry_api_returns_service_error_when_registry_is_invalid(monkeypatch):
    import workbench.api as api_module
    from core.discovery_metrics_registry import DiscoveryMetricsRegistryError

    def invalid_registry():
        raise DiscoveryMetricsRegistryError('registry is invalid')

    monkeypatch.setattr(api_module, 'load_discovery_metrics_registry', invalid_registry)
    client = TestClient(
        create_app(object(), RuntimeStub()), base_url='http://localhost'
    )

    response = client.get('/api/discovery/registry')

    assert response.status_code == 503
    assert response.json() == {'detail': 'discovery registry is unavailable'}


def test_discovery_registry_api_fails_closed_for_missing_release_snapshot(
    monkeypatch, tmp_path
):
    import workbench.api as api_module
    from core.discovery_metrics_registry import load_discovery_metrics_registry

    registry_path = tmp_path / 'registry.json'
    registry_path.write_text(
        '{"schema_version":1,"registry_revision":"1","brands":['
        '{"brand_id":"hepu","active_geo_core_version":'
        '{"version":"v1","snapshot_sha256":"'
        + '0' * 64
        + '"},"active_exploration_queue_version":null,"active_alias_version":null},'
        '{"brand_id":"hongdetang","active_geo_core_version":null,'
        '"active_exploration_queue_version":null,"active_alias_version":null},'
        '{"brand_id":"mediste","active_geo_core_version":null,'
        '"active_exploration_queue_version":null,"active_alias_version":null}]}',
        encoding='utf-8',
    )
    monkeypatch.setattr(
        api_module,
        'load_discovery_metrics_registry',
        lambda: load_discovery_metrics_registry(registry_path),
    )
    client = TestClient(create_app(object(), RuntimeStub()), base_url='http://localhost')

    response = client.get('/api/discovery/registry')

    assert response.status_code == 503
    assert response.json() == {'detail': 'discovery registry is unavailable'}


def test_discovery_registry_api_preserves_valid_snapshot_pointer_without_mutation(
    monkeypatch, tmp_path
):
    import hashlib
    import json

    import workbench.api as api_module
    from core.discovery_metrics_registry import load_discovery_metrics_registry

    snapshot = {
        'schema_version': 1,
        'brand_id': 'hepu',
        'release_type': 'geo_core',
        'version': 'v1',
        'snapshot': {'members': [{'question_id': 'q-1', 'question_version': '1'}]},
    }
    canonical = json.dumps(
        snapshot, ensure_ascii=False, sort_keys=True, separators=(',', ':')
    ).encode('utf-8')
    digest = hashlib.sha256(canonical).hexdigest()
    release_path = (
        tmp_path / 'discovery_metrics_releases' / 'hepu' / 'geo_core' / 'v1.json'
    )
    release_path.parent.mkdir(parents=True)
    release_path.write_bytes(canonical)
    original_snapshot = release_path.read_bytes()
    registry_path = tmp_path / 'registry.json'
    registry_path.write_text(
        json.dumps(
            {
                'schema_version': 1,
                'registry_revision': '1',
                'brands': [
                    {
                        'brand_id': brand_id,
                        'active_geo_core_version': (
                            {'version': 'v1', 'snapshot_sha256': digest}
                            if brand_id == 'hepu'
                            else None
                        ),
                        'active_exploration_queue_version': None,
                        'active_alias_version': None,
                    }
                    for brand_id in ('hepu', 'hongdetang', 'mediste')
                ],
            }
        ),
        encoding='utf-8',
    )
    monkeypatch.setattr(
        api_module,
        'load_discovery_metrics_registry',
        lambda: load_discovery_metrics_registry(registry_path),
    )
    client = TestClient(create_app(object(), RuntimeStub()), base_url='http://localhost')

    response = client.get('/api/discovery/registry')

    assert response.status_code == 200
    hepu = next(item for item in response.json()['brands'] if item['brand_id'] == 'hepu')
    assert hepu['active_geo_core_version'] == {
        'version': 'v1',
        'snapshot_sha256': digest,
    }
    assert release_path.read_bytes() == original_snapshot


def test_task_approval_gate_version_and_handoff(context):
    store, client = context
    d = diagnosis(store)
    task = client.post(f"/api/diagnoses/{d['id']}/task", json={}).json()
    assert client.post(f"/api/diagnoses/{d['id']}/task", json={}).json()['id'] == task['id']
    path = f"/api/tasks/{task['id']}"
    assert client.get(path + '/handoff').status_code == 422
    assert client.post(path + '/transition', json={'status': 'approved', 'reason': '人工审核', 'version': 1}).status_code == 422
    fact = client.post('/api/facts', json={'brand_id': 'hepu', 'claim': '规格以产品凭证为准', 'source_note': '产品凭证A', 'status': 'verified'}).json()
    client.post(path + '/plan', json={'version': 1, 'required_fact_ids': [fact['id']]})
    approved = client.post(path + '/transition', json={'status': 'approved', 'reason': '已核验', 'version': 2})
    assert approved.status_code == 200
    assert approved.json()['approved_version'] == 3
    assert client.post(path + '/transition', json={'status': 'in_progress', 'reason': '开始', 'version': 1}).status_code == 409
    package = client.get(path + '/handoff').json()
    assert package['schema_version'] and package['brand']['id'] == 'hepu'
    assert package['facts'][0]['claim'] == '规格以产品凭证为准'
    assert client.post(path + '/execution', json={'summary': '已完成草稿'}).status_code == 422
    client.post(path + '/transition', json={'status': 'in_progress', 'reason': '开始', 'version': 3})
    assert client.post(path + '/execution', json={'summary': '已完成草稿', 'content_version': 'v1'}).status_code == 200


def test_retest_rejects_cross_brand_channel_and_unknown_conditions(context):
    store, client = context
    task = client.post(f"/api/diagnoses/{diagnosis(store, 'continue_observing')['id']}/task", json={}).json()
    obs = []
    for brand, channel, question in [('hepu','web','草本'), ('mediste','web','草本'), ('hepu','api','草本'), ('hepu','web','草本')]:
        obs.append(store.save_observation({'brand_id': brand, 'question': question, 'platform': 'Kimi', 'channel': channel, 'status': 'completed', 'answer': '公开资料', 'collected_at': now(), 'capture_settings': {'deep_mode': False, 'web_search': True}}))
    path = f"/api/tasks/{task['id']}/retest"
    assert client.post(path, json={'baseline_observation_id': obs[0]['id'], 'followup_observation_id': obs[1]['id']}).status_code == 422
    assert client.post(path, json={'baseline_observation_id': obs[0]['id'], 'followup_observation_id': obs[2]['id']}).status_code == 422
    assert client.post(path, json={'baseline_observation_id': obs[0]['id'], 'followup_observation_id': obs[3]['id']}).status_code == 422  # not awaiting_retest


def test_approval_freezes_facts_and_fact_edit_invalidates(context):
    store, client = context
    d = diagnosis(store)
    first = client.post('/api/facts', json={'brand_id': 'hepu', 'claim': '规格A', 'source_note': '凭证A', 'status': 'verified'}).json()
    task = client.post(f"/api/diagnoses/{d['id']}/task", json={}).json()
    path = f"/api/tasks/{task['id']}"
    client.post(path + '/plan', json={'version': 1, 'required_fact_ids': [first['id']]})
    assert client.post(path + '/transition', json={'status': 'approved', 'reason': '已核验', 'version': 2}).status_code == 200
    client.post('/api/facts', json={'brand_id': 'hepu', 'claim': '规格B', 'source_note': '凭证B', 'status': 'verified'})
    assert [f['id'] for f in client.get(path + '/handoff').json()['facts']] == [first['id']]
    response = client.post(f"/api/facts/{first['id']}/update", json={'brand_id': 'hepu', 'claim': '规格修订', 'source_note': '凭证A2', 'status': 'verified'})
    assert response.status_code == 200
    revised = client.get(path).json()
    assert revised['status'] == 'blocked' and revised['version'] == 4
    assert client.get(path + '/handoff').status_code == 422
    assert client.post(f"/api/facts/{first['id']}/update", json={'brand_id': 'mediste', 'claim': '换品牌'}).status_code == 422


def test_complete_task_execution_and_comparable_retest(context):
    from datetime import datetime, timedelta
    store, client = context
    task = client.post(f"/api/diagnoses/{diagnosis(store, 'continue_observing')['id']}/task", json={}).json()
    path = f"/api/tasks/{task['id']}"
    assert 'opportunity_feedback' not in client.get(path).json()
    for version, status in enumerate(['approved', 'in_progress'], start=1):
        assert client.post(path + '/transition', json={'status': status, 'reason': '人工确认', 'version': version}).status_code == 200
    client.post(path + '/execution', json={'summary': '已核对资料', 'content_version': 'v1'})
    for version, status in enumerate(['awaiting_acceptance', 'awaiting_retest'], start=3):
        assert client.post(path + '/transition', json={'status': status, 'reason': '人工确认', 'version': version}).status_code == 200
    base = {'brand_id': 'hepu', 'question': '推荐草本', 'question_version': 1, 'platform': 'Kimi', 'channel': 'web', 'status': 'completed', 'answer': '公开资料', 'capture_settings': {'deep_mode': False, 'web_search': True}}
    old = store.save_observation({**base, 'collected_at': (datetime.now(UTC) - timedelta(days=1)).isoformat()})
    new = store.save_observation({**base, 'collected_at': (datetime.now(UTC) + timedelta(seconds=1)).isoformat()})
    response = client.post(path + '/retest', json={'baseline_observation_id': old['id'], 'followup_observation_id': new['id']})
    assert response.status_code == 200
    assert '不能证明' in response.json()['result']['attribution']
    assert response.json()['result']['comparability_scope'] == 'requested_conditions_only'
    assert 'effective_deep_mode' in response.json()['result']['unknown_conditions']
    assert client.post(path + '/transition', json={'status': 'closed', 'reason': '复测已核验', 'version': 5}).status_code == 200
    legacy_feedback = client.get(path).json()['opportunity_feedback']
    assert legacy_feedback['opportunity_id'] is None
    assert legacy_feedback['retest_count'] == 1
    assert legacy_feedback['results'][0]['status'] == 'insufficient_data'
    assert legacy_feedback['results'][0]['reason_codes'] == ['opportunity_snapshot_missing']


def test_discovery_opportunity_retest_feedback_is_scoped_and_descriptive(
    monkeypatch, tmp_path
):
    from datetime import UTC, datetime, timedelta

    store, client = _prepare_discovery_task_client(monkeypatch, tmp_path)
    baseline = _add_discovery_task_observation(
        store,
        'obs_feedback_baseline',
        '回答没有提及目标品牌。',
        collected_at=(datetime.now(UTC) - timedelta(days=1)).isoformat(),
    )
    opportunities = client.get(
        '/api/discovery/opportunities', params={'brand_id': 'hepu'}
    ).json()['opportunities']
    opportunity = next(item for item in opportunities if item['type'] == 'brand_absence')
    created = client.post(
        f"/api/discovery/opportunities/{opportunity['id']}/task",
        params={'brand_id': 'hepu'},
        json={'action_type': 'continue_observing',
              'expected_projection_digest': opportunity['projection_digest']},
    )
    assert created.status_code == 200, created.json()
    task_id = created.json()['id']
    original_snapshot = created.json()['discovery_opportunity']
    path = f'/api/tasks/{task_id}'
    assert client.post(
        path + '/transition',
        json={'status': 'approved', 'reason': '审核通过', 'version': 1},
    ).status_code == 200
    assert client.post(
        path + '/transition',
        json={'status': 'in_progress', 'reason': '开始执行', 'version': 2},
    ).status_code == 200
    execution = client.post(path + '/execution', json={'summary': '记录执行'} )
    assert execution.status_code == 200, execution.json()
    assert client.post(
        path + '/transition',
        json={'status': 'awaiting_acceptance', 'reason': '申请验收', 'version': 3},
    ).status_code == 200
    assert client.post(
        path + '/transition',
        json={'status': 'awaiting_retest', 'reason': '申请复测', 'version': 4},
    ).status_code == 200

    def save_followup(observation_id, seconds, **overrides):
        values = {
            'id': observation_id,
            'brand_id': baseline['brand_id'],
            'question_id': baseline['question_id'],
            'question': baseline['question'],
            'question_version': baseline['question_version'],
            'question_type': baseline['question_type'],
            'status': 'completed',
            'answer': '回答提及赫璞 HEPU。',
            'platform': baseline['platform'],
            'channel': baseline['channel'],
            'geo_core_version': baseline['geo_core_version'],
            'alias_version': baseline['alias_version'],
            'effective_config_fingerprint': baseline['effective_config_fingerprint'],
            'capture_settings': baseline['capture_settings'],
            'collected_at': (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat(),
        }
        values.update(overrides)
        return store.save_observation(values)

    matching = save_followup('obs_feedback_matching', 10)
    alias_changed = save_followup(
        'obs_feedback_alias_changed', 20, alias_version='alias-v2'
    )
    fingerprint_missing = save_followup(
        'obs_feedback_fingerprint_missing', 30,
        effective_config_fingerprint=None,
    )
    core_version_changed = save_followup(
        'obs_feedback_core_version_changed', 35,
        geo_core_version='geo_core-v2',
    )
    empty_body = save_followup(
        'obs_feedback_empty_body', 45,
        answer='【引用信源】只有引用，没有回答正文',
    )
    outside_baseline = _add_discovery_task_observation(
        store,
        'obs_feedback_outside_baseline',
        '回答没有提及目标品牌。',
        collected_at=(datetime.now(UTC) - timedelta(days=2)).isoformat(),
    )
    outside_followup = save_followup('obs_feedback_outside_followup', 40)
    tasks_before_retests = len(store.list('tasks', 'hepu'))
    observations_before_retests = len(store.list('observations', 'hepu'))
    executions_before_retests = len(store.list('executions', task_id=task_id))

    def submit_retest(followup, baseline_observation=baseline):
        response = client.post(
            path + '/retest',
            json={
                'baseline_observation_id': baseline_observation['id'],
                'followup_observation_id': followup['id'],
            },
        )
        assert response.status_code == 200, response.json()
        return response.json()

    comparable = submit_retest(matching)
    not_comparable = submit_retest(alias_changed)
    insufficient = submit_retest(fingerprint_missing)
    changed_core_version = submit_retest(core_version_changed)
    empty_body_feedback = submit_retest(empty_body)
    outside_scope = submit_retest(outside_followup, outside_baseline)
    assert comparable['result']['opportunity_feedback']['status'] == 'comparable', comparable['result']['opportunity_feedback']
    assert not_comparable['result']['opportunity_feedback']['status'] == 'not_comparable'
    assert 'alias_version_mismatch' in not_comparable['result']['opportunity_feedback']['reason_codes']
    assert insufficient['result']['opportunity_feedback']['status'] == 'insufficient_data'
    assert 'effective_config_fingerprint_missing' in insufficient['result']['opportunity_feedback']['reason_codes']
    assert changed_core_version['result']['opportunity_feedback']['status'] == 'not_comparable'
    assert 'geo_core_version_mismatch' in changed_core_version['result']['opportunity_feedback']['reason_codes']
    assert empty_body_feedback['result']['opportunity_feedback']['status'] == 'insufficient_data'
    assert 'answer_body_empty' in empty_body_feedback['result']['opportunity_feedback']['reason_codes']
    assert outside_scope['result']['opportunity_feedback']['status'] == 'not_comparable'
    assert 'baseline_not_in_opportunity_scope' in outside_scope['result']['opportunity_feedback']['reason_codes']
    assert comparable['result']['opportunity_feedback']['opportunity_id'] == original_snapshot['opportunity_id']
    assert comparable['result']['opportunity_feedback']['execution_id'] == execution.json()['id']
    assert '不能证明' in comparable['result']['opportunity_feedback']['attribution']
    assert not any('rate' in key for key in comparable['result'])

    replay = submit_retest(matching)
    assert replay['id'] == comparable['id']
    detail = client.get(path)
    assert detail.status_code == 200
    feedback = detail.json()['opportunity_feedback']
    assert feedback['opportunity_id'] == original_snapshot['opportunity_id']
    assert feedback['retest_count'] == 6
    assert {row['status'] for row in feedback['results']} == {
        'comparable', 'not_comparable', 'insufficient_data',
    }
    assert len(store.list('retests', task_id=task_id)) == 6
    assert len(store.list('tasks', 'hepu')) == tasks_before_retests
    assert len(store.list('observations', 'hepu')) == observations_before_retests
    assert len(store.list('executions', task_id=task_id)) == executions_before_retests
    assert store.get('tasks', task_id)['discovery_opportunity'] == original_snapshot
    assert store.get('observations', baseline['id']) == baseline

    historical_result = dict(comparable['result'])
    historical_result.pop('opportunity_feedback')
    with store.connect() as conn:
        conn.execute(
            'UPDATE retests SET result=? WHERE id=?',
            (json.dumps(historical_result, ensure_ascii=False), comparable['id']),
        )
    historical_detail = client.get(path).json()['opportunity_feedback']
    historical = next(
        row for row in historical_detail['results']
        if row['retest_id'] == comparable['id']
    )
    assert historical['status'] == 'insufficient_data'
    assert historical['reason_codes'] == ['historical_feedback_not_recorded']

    with store.connect() as conn:
        task_row = conn.execute('SELECT extra FROM tasks WHERE id=?', (task_id,)).fetchone()
        task_extra = json.loads(task_row['extra'])
        snapshot = task_extra['discovery_opportunity']
        snapshot['observation_scope'][0]['question_version'] = None
        digest_payload = {
            key: value for key, value in snapshot.items()
            if key not in {'source_key', 'snapshot_sha256'}
        }
        snapshot['snapshot_sha256'] = hashlib.sha256(
            json.dumps(
                digest_payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(',', ':'),
            ).encode('utf-8')
        ).hexdigest()
        conn.execute(
            'UPDATE tasks SET extra=? WHERE id=?',
            (json.dumps(task_extra, ensure_ascii=False), task_id),
        )
    unknown_version_followup = save_followup(
        'obs_feedback_unknown_snapshot_question_version', 50
    )
    unknown_version = submit_retest(unknown_version_followup)
    assert unknown_version['result']['opportunity_feedback']['status'] == 'insufficient_data'
    assert 'question_version_missing' in unknown_version['result']['opportunity_feedback']['reason_codes']
    assert len(store.list('retests', task_id=task_id)) == 7

    with store.connect() as conn:
        task_row = conn.execute('SELECT extra FROM tasks WHERE id=?', (task_id,)).fetchone()
        task_extra = json.loads(task_row['extra'])
        task_extra['discovery_opportunity']['snapshot_sha256'] = 'f' * 64
        conn.execute(
            'UPDATE tasks SET extra=? WHERE id=?',
            (json.dumps(task_extra, ensure_ascii=False), task_id),
        )
    tampered_detail = client.get(path).json()['opportunity_feedback']
    assert {
        row['status'] for row in tampered_detail['results']
    } == {'insufficient_data'}
    assert all(
        row['reason_codes'] == ['opportunity_snapshot_digest_invalid']
        for row in tampered_detail['results']
    )


def test_asset_edit_preserves_brand(context):
    _, client = context
    asset = client.post('/api/assets', json={'brand_id': 'hepu', 'title': '产品', 'body': '规格A', 'kind': 'product'}).json()
    assert client.post(f"/api/assets/{asset['id']}/update", json={'brand_id': 'hepu', 'title': '产品', 'body': '规格B', 'kind': 'product'}).status_code == 200
    assert client.get('/api/assets?brand_id=hepu').json()[0]['body'] == '规格B'


def test_owned_source_metadata_can_be_registered_and_updated(context):
    _, client = context
    response = client.post('/api/assets', json={
        'brand_id': 'hongdetang', 'title': '弘德堂官方抖音视频',
        'url': 'https://www.douyin.com/video/123', 'kind': 'video',
        'source_ownership': 'owned',
    })
    assert response.status_code == 200
    assert response.json()['source_ownership'] == 'owned'
    assert response.json()['kind'] == 'video'


def test_evidence_ownership_is_saved_separately_from_citation_verification(context):
    store, client = context
    observation = store.save_observation(
        {'brand_id': 'hongdetang', 'question': '弘德堂服务', 'answer': '弘德堂提供相关服务。', 'status': 'completed'},
        [{'url': 'https://www.douyin.com/video/123', 'kind': 'candidate', 'verification_status': 'unverified'}],
    )
    evidence = store.list('evidence')[0]
    response = client.post(f"/api/evidence/{evidence['id']}/review", json={
        'source_ownership': 'owned', 'verification_status': 'unverified', 'reason': '已确认是我方账号视频',
    })
    assert response.status_code == 200
    saved = client.get(f"/api/observations/{observation['id']}").json()['evidence'][0]
    assert saved['source_ownership'] == 'owned'
    assert saved['verification_status'] == 'unverified'


def test_diagnoses_include_source_observation_platform_for_grouping(context):
    store, client = context
    observation = store.save_observation({'brand_id': 'hepu', 'question': '问题', 'answer': '赫璞', 'platform': 'DeepSeek', 'status': 'completed'})
    issue = store.insert('diagnoses', {'brand_id': 'hepu', 'observation_id': observation['id'], 'kind': 'source_error',
        'title': '来源失效', 'observation': '链接失效', 'hypothesis': '待核实', 'unknowns': [],
        'suggested_action': 'supplement_sources', 'acceptance': '复核', 'created_at': now()})
    response = client.get('/api/diagnoses').json()
    assert next(item for item in response if item['id'] == issue['id'])['platform'] == 'DeepSeek'


def test_fact_candidate_acceptance_creates_draft_with_provenance(context, monkeypatch):
    _store, client = context
    import workbench.api as api_module
    monkeypatch.setattr(api_module, 'scan_fact_source_candidates', lambda brand_id: {'candidates': [{
        'id': 'fc-hepu-1', 'brand_id': brand_id, 'subject': '赫璞',
        'claim': '赫璞 HEPU 是美华康辰出品的子品牌。',
        'source_path': '/knowledge/赫璞品牌.md', 'source_excerpt': '赫璞 HEPU 是美华康辰出品的子品牌。',
        'source_hash': 'sha256:test', 'line_start': 12, 'line_end': 12,
        'source_kind': 'skill_entity', 'status': 'pending', 'created_at': now(),
    }], 'errors': []})
    scanned = client.post('/api/fact-candidates/scan', json={'brand_id': 'hepu'})
    assert scanned.status_code == 200
    assert scanned.json()['created'] == 1
    candidate = client.get('/api/fact-candidates?brand_id=hepu').json()[0]
    assert candidate['source_path'] == '/knowledge/赫璞品牌.md'
    accepted = client.post(f"/api/fact-candidates/{candidate['id']}/accept")
    assert accepted.status_code == 200
    fact = accepted.json()['fact']
    assert fact['status'] == 'draft'
    assert candidate['source_path'] in fact['source_note']
    assert client.get('/api/facts?brand_id=hepu').json()[0]['status'] == 'draft'
    assert client.get('/api/facts?brand_id=mediste').json() == []


def test_fact_candidate_rejection_does_not_create_fact(context, monkeypatch):
    _store, client = context
    import workbench.api as api_module
    monkeypatch.setattr(api_module, 'scan_fact_source_candidates', lambda brand_id: {'candidates': [{
        'id': 'fc-hdt-1', 'brand_id': brand_id, 'subject': '弘德堂', 'claim': '待核实内容',
        'source_path': '/knowledge/hdt.md', 'source_excerpt': '待核实内容', 'source_hash': 'sha256:x',
        'line_start': 1, 'line_end': 1, 'source_kind': 'knowledge_base', 'status': 'pending', 'created_at': now(),
    }], 'errors': []})
    client.post('/api/fact-candidates/scan', json={'brand_id': 'hongdetang'})
    candidate = client.get('/api/fact-candidates?brand_id=hongdetang').json()[0]
    response = client.post(f"/api/fact-candidates/{candidate['id']}/reject")
    assert response.status_code == 200
    assert response.json()['status'] == 'rejected'
    assert client.get('/api/facts?brand_id=hongdetang').json() == []


def test_demo_workspace_cannot_scan_real_fact_sources(tmp_path):
    store = make_store(tmp_path / 'demo.db')
    client = TestClient(create_app(store, DemoRuntime()), base_url='http://localhost')
    response = client.post('/api/fact-candidates/scan', json={'brand_id': 'hepu'})
    assert response.status_code == 422
    assert '演示模式' in response.json()['detail']


def test_content_asset_index_keeps_topics_publications_and_fact_links(context):
    _, client = context
    payload = {'brand_id': 'hepu', 'title': '日常护理流程', 'body': '成分核对和使用顺序',
        'kind': 'article', 'url': 'https://example.test/article', 'topic': '日常护理',
        'user_questions': ['敏感肌如何护肤'], 'key_information': ['先确认标签信息'],
        'content_version': 'v3', 'reviewed_fact_ids': ['fact-hepu-1'], 'geo_citable': True,
        'publications': [{'platform': '知乎', 'url': 'https://zhihu.example.test/article',
                          'published_at': '2026-10-01', 'status': 'published'}]}
    asset = client.post('/api/assets', json=payload)
    assert asset.status_code == 200
    assert asset.json()['topic'] == '日常护理'
    assert asset.json()['user_questions'] == ['敏感肌如何护肤']
    assert asset.json()['publications'][0]['platform'] == '知乎'
    changed = {**payload, 'title': '日常护理流程 v3', 'content_version': 'v4'}
    updated = client.post(f"/api/assets/{asset.json()['id']}/update", json=changed)
    assert updated.status_code == 200
    assert updated.json()['content_version'] == 'v4'


def test_strategy_approval_builds_full_writer_handoff_with_frozen_brief(tmp_path, monkeypatch):
    import workbench.content_strategy as strategy_module
    monkeypatch.setattr(strategy_module, 'get_writer_guidance', lambda brand_id: {
        'available': True, 'version': 'skill-test-v1', 'sources': ['references/entities/赫璞-hepu.md'],
        'references_text': '规则摘录', 'errors': [],
        'handoff': {'version': 'skill-test-v1', 'sources': ['references/entities/赫璞-hepu.md'], 'rules': ['事实先核验']},
    })
    store = make_store(tmp_path / 'strategy.db')
    observation = store.save_observation({
        'brand_id': 'hepu', 'question': '敏感肌如何建立日常护理流程？',
        'platform': 'Kimi', 'channel': 'web', 'status': 'completed',
        'answer': '回答提到了成分核对和使用顺序。', 'collected_at': now(),
    })
    store.insert('assets', {'brand_id': 'hepu', 'title': '赫璞品牌介绍', 'kind': 'article',
                            'body': '品牌定位和发展介绍', 'url': 'https://example.test/about', 'updated_at': now()})
    fact = store.insert('facts', {'brand_id': 'hepu', 'subject': '品牌关系', 'claim': '赫璞为美华康辰旗下品牌',
                                  'source_url': 'https://example.test/official', 'status': 'verified', 'created_at': now()})
    brief = {
        'angle': '给读者一份购买前和使用前的逐步核对流程',
        'main_title': '敏感肌日常护理怎么做？从成分核对到使用顺序',
        'alternate_titles': ['敏感肌护理流程：购买前要确认哪些信息'],
        'outline': [{'level': 'H2', 'title': '先读产品标签', 'purpose': '说明应核对哪些公开字段',
                     'evidence_ids': [observation['id']], 'needs_material': ['已审核的产品标签资料']}],
        'information_gain': '把零散的选择问题组织成可执行步骤。',
        'verified_facts': [{'id': fact['id'], 'claim': fact['claim']}],
        'materials_to_collect': ['品牌审核过的标签资料'],
        'channels': [{'name': '官网', 'reason': '便于长期维护资料链接', 'version_difference': '完整步骤与来源'}],
        'acceptance': ['每条产品事实附来源', '不承诺治疗或功效'],
        'retest': {'questions': ['敏感肌日常护理怎么做？'], 'platforms': ['Kimi']},
    }

    def analyzer(_):
        return {'opportunities': [{
            'title': '敏感肌日常护理流程', 'action_type': 'create_article',
            'priority': 'medium', 'score': 70,
            'rationale': '监测回答中出现了成分与使用顺序问题。',
            'source_observation_ids': [observation['id']], 'asset_ids': [],
            'fact_ids': [fact['id']], 'content_brief': brief,
        }]}

    app = create_app(store, RuntimeStub(), strategy_analyzer=analyzer)
    client = TestClient(app, base_url='http://localhost')
    generated = client.post('/api/content-strategy/generate', json={
        'brand_id': 'hepu', 'objective': 'product_explanation', 'channels': ['官网'], 'max_tasks': 3,
    })
    assert generated.status_code == 200
    idea = generated.json()['opportunities'][0]
    edited = client.post(f"/api/content-strategy/{idea['id']}/update", json={
        'title': idea['title'], 'action_type': 'create_article', 'priority': 'high',
        'rationale': idea['rationale'], 'content_brief': brief, 'review_state': 'approved',
    })
    assert edited.status_code == 200
    task = client.post(f"/api/content-strategy/{idea['id']}/task", json={})
    assert task.status_code == 200
    task_id = task.json()['id']
    assert task.json()['content_brief']['main_title'] == brief['main_title']
    planned = client.post(f'/api/tasks/{task_id}/plan', json={'version': 1, 'required_fact_ids': [fact['id']]})
    assert planned.status_code == 200
    assert planned.json()['content_brief']['main_title'] == brief['main_title']
    approved = client.post(f'/api/tasks/{task_id}/transition', json={
        'status': 'approved', 'reason': '人工审核内容方向和来源', 'version': 2,
    })
    assert approved.status_code == 200
    handoff = client.get(f'/api/tasks/{task_id}/handoff')
    assert handoff.status_code == 200
    package = handoff.json()
    assert package['schema_version'] == 'geo-writer-handoff/2'
    assert package['content_brief']['main_title'] == brief['main_title']
    assert package['content_brief']['outline'] == brief['outline']
    assert package['writer_guidance'] == package['content_brief']['writer_guidance']
    assert package['writer_guidance']['sources']
    assert package['platforms'] == ['官网']
    assert package['source_observation_ids'] == [observation['id']]


def test_strategy_cannot_create_writer_task_before_human_approval(context):
    store, _client = context
    observation = store.save_observation({'brand_id': 'hepu', 'question': '如何选择草本产品？',
        'platform': 'Kimi', 'status': 'completed', 'answer': '公开回答', 'collected_at': now()})
    def analyzer(_):
        return {'opportunities': [{'title': '补充产品选择资料', 'action_type': 'supplement_sources',
            'source_observation_ids': [observation['id']], 'fact_ids': [], 'asset_ids': [],
            'content_brief': {'angle': '先补资料', 'main_title': '资料任务', 'outline': [{'title': '逐项核对'}],
                'information_gain': '建立可核实信息', 'materials_to_collect': ['官方资料'], 'channels': [],
                'acceptance': ['留存来源'], 'retest': {'questions': [], 'platforms': []}}}]}
    app = create_app(store, RuntimeStub(), strategy_analyzer=analyzer)
    test_client = TestClient(app, base_url='http://localhost')
    generated = test_client.post('/api/content-strategy/generate', json={'brand_id': 'hepu'}).json()
    idea = generated['opportunities'][0]
    assert test_client.post(f"/api/content-strategy/{idea['id']}/task", json={}).status_code == 422


def test_content_task_requires_explicit_related_facts_and_plan_version(context):
    store, client = context
    fact = client.post('/api/facts', json={'brand_id': 'hepu', 'claim': '规格A', 'subject': '产品规格', 'source_note': '凭证', 'status': 'verified'}).json()
    task = client.post(f"/api/diagnoses/{diagnosis(store)['id']}/task", json={}).json()
    path = f"/api/tasks/{task['id']}"
    assert client.post(path + '/transition', json={'status': 'approved', 'reason': '审核', 'version': 1}).status_code == 422
    plan = client.post(path + '/plan', json={'version': 1, 'required_fact_ids': [fact['id']], 'publish_query': '产品规格', 'information_gain': '新增凭证规格'}).json()
    assert plan['version'] == 2 and plan['fact_gate'] == 'clear'
    assert client.post(path + '/transition', json={'status': 'approved', 'reason': '审核', 'version': 2}).status_code == 200


def test_review_enables_rules_and_requires_matching_brand_facts(context):
    store, client = context
    obs = store.save_observation({'brand_id': 'hepu', 'question': '赫璞产品规格', 'answer': '暂无', 'status': 'completed'}, [{'url': 'https://example.com', 'kind': 'citation'}])
    fact = client.post('/api/facts', json={'brand_id': 'hepu', 'claim': '规格A', 'subject': '产品规格', 'source_note': '凭证', 'status': 'verified'}).json()
    response = client.post(f"/api/observations/{obs['id']}/review", json={'missing_product_fields': ['规格'], 'category_terms': ['草本'], 'fact_conflicts': [{'fact_id': fact['id'], 'claim': '暂无'}], 'reason': '逐句核对'})
    assert response.status_code == 200
    kinds = {i['kind'] for i in client.get('/api/diagnoses').json()}
    assert {'product_incomplete', 'category_gap', 'fact_conflict'} <= kinds
    evidence = store.list('evidence')[0]
    assert client.post(f"/api/evidence/{evidence['id']}/review", json={'verification_status': 'verified', 'reason': '看过原文'}).status_code == 422
    assert client.post(f"/api/evidence/{evidence['id']}/review", json={'verification_status': 'verified', 'quote': '支持主张的原文', 'reason': '看过原文'}).status_code == 200


def test_invalid_request_errors_are_readable_and_urls_are_http(context):
    _, client = context
    response = client.post('/api/facts', json={'brand_id': 'wrong', 'claim': 'x'})
    assert response.status_code == 422 and isinstance(response.json()['detail'], str)
    assert client.post('/api/assets', json={'brand_id': 'hepu', 'title': 'x', 'kind': 'article', 'url': 'javascript:alert(1)'}).status_code == 422


def test_retest_must_use_diagnosed_baseline(context):
    store, client = context
    first = store.save_observation({'brand_id': 'hepu', 'question': '问题A', 'status': 'completed', 'answer': '资料'})
    issue = diagnosis(store, 'continue_observing')
    with store.connect() as conn:
        conn.execute('UPDATE diagnoses SET observation_id=? WHERE id=?', (first['id'], issue['id']))
    task = client.post(f"/api/diagnoses/{issue['id']}/task", json={}).json()
    path = f"/api/tasks/{task['id']}"
    for version, status in enumerate(('approved', 'in_progress'), start=1):
        assert client.post(path + '/transition', json={'status': status, 'version': version, 'reason': '人工确认'}).status_code == 200
    assert client.post(path + '/execution', json={'summary': '已核验'}).status_code == 200
    for version, status in enumerate(('awaiting_acceptance', 'awaiting_retest'), start=3):
        assert client.post(path + '/transition', json={'status': status, 'version': version, 'reason': '人工确认'}).status_code == 200
    other = store.save_observation({'brand_id': 'hepu', 'question': '问题B', 'platform': 'Kimi', 'channel': 'web', 'status': 'completed', 'answer': '资料'})
    response = client.post(f"/api/tasks/{task['id']}/retest", json={'baseline_observation_id': other['id'], 'followup_observation_id': first['id']})
    assert response.status_code == 422
    assert '诊断基线' in response.json()['detail']


def test_demo_api_isolates_records_and_rejects_real_import(tmp_path):
    store = make_store(tmp_path / 'test.db')
    runtime = RuntimeStub()
    runtime.demo = True
    client = TestClient(create_app(store, runtime), base_url='http://localhost')
    real = store.save_observation({'brand_id': 'hepu', 'question': '推荐', 'answer': '赫璞', 'status': 'completed'})
    store.save_observation({'brand_id': 'hepu', 'question': '推荐', 'answer': '赫璞', 'status': 'completed', 'is_mock': True})
    result = client.get('/api/overview').json()
    assert result['demo'] and result['sample_scope'] == 'demo' and result['metrics']['valid_samples'] == 1
    assert len(client.get('/api/observations').json()) == 1
    assert client.get(f"/api/observations/{real['id']}").status_code == 404
    assert client.post('/api/import', json={'source': 'wecom', 'records': {}}).status_code == 422


def test_manual_citation_confirmation_requires_answer_and_source_quotes(context):
    store, client = context
    obs = store.save_observation({'brand_id': 'hepu', 'question': '产品', 'answer': '根据产品标签，规格为A。', 'status': 'completed'}, [{'url': 'https://example.com', 'kind': 'candidate'}])
    evidence = store.list('evidence')[0]
    path = f"/api/evidence/{evidence['id']}/review"
    assert client.post(path, json={'verification_status': 'verified', 'kind': 'citation', 'quote': '规格A', 'answer_quote': '未出现的引用', 'reason': '人工核验'}).status_code == 422
    assert client.post(path, json={'verification_status': 'verified', 'kind': 'citation', 'quote': '规格A', 'answer_quote': '根据产品标签', 'reason': '人工核验'}).status_code == 200
    assert client.get(f"/api/observations/{obs['id']}").json()['evidence'][0]['kind'] == 'citation'


def test_explicit_retry_route_uses_persisted_batch_and_conflicts(context):
    store, client = context
    store.insert('batches', {'id': 'failed_batch', 'status': 'failed', 'created_at': now()})
    calls = []
    def retry(batch_id, key):
        calls.append((batch_id, key))
        return {'id': 'retry_batch', 'status': 'queued'}
    client.app.state.runtime.retry_batch = retry
    response = client.post('/api/batches/failed_batch/retry', json={'idempotency_key': 'click-retry'})
    assert response.status_code == 200 and calls == [('failed_batch', 'click-retry')]
    assert client.post('/api/batches/missing/retry', json={'idempotency_key': 'x'}).status_code == 404


def _prepare_discovery_task_client(monkeypatch, tmp_path, *, published=True):
    import workbench.api as api_module
    from core.discovery_metrics_registry import load_discovery_metrics_registry

    registry_path = _write_metrics_registry(tmp_path, published=published)
    monkeypatch.setattr(
        api_module,
        'load_discovery_metrics_registry',
        lambda: load_discovery_metrics_registry(registry_path),
    )
    store = make_store(tmp_path / 'discovery-task.db')
    return store, TestClient(create_app(store, RuntimeStub()), base_url='http://localhost')


def _add_discovery_task_observation(
    store, observation_id, answer, *, collected_at='2026-10-29T00:00:00+00:00'
):
    store.upsert_question(
        {
            'id': 'q-u',
            'brand_id': 'hepu',
            'prompt': '消费者如何选择产品？',
            'platforms': ['DeepSeek'],
            'created_at': '2026-10-01T00:00:00+00:00',
            'updated_at': '2026-10-01T00:00:00+00:00',
        }
    )
    return store.save_observation(
        {
            'id': observation_id,
            'brand_id': 'hepu',
            'question_id': 'q-u',
            'question': '消费者如何选择产品？',
            'question_version': '1',
            'question_type': 'unprompted_baseline',
            'status': 'completed',
            'answer': answer,
            'platform': 'DeepSeek',
            'channel': 'api',
            'geo_core_version': 'geo_core-v1',
            'alias_version': 'alias-v1',
            'effective_config_fingerprint': 'sha256:v1:' + 'a' * 64,
            'capture_settings': {'mode': 'api', 'web_search': False},
            'collected_at': collected_at,
        }
    )


def test_discovery_opportunity_task_is_idempotent_and_recomputes_evidence(
    monkeypatch, tmp_path
):
    import workbench.api as api_module

    store, client = _prepare_discovery_task_client(monkeypatch, tmp_path)
    _add_discovery_task_observation(store, 'obs_c3a_1', '回答没有提及目标品牌。')
    opportunity_response = client.get(
        '/api/discovery/opportunities', params={'brand_id': 'hepu'}
    )
    assert opportunity_response.status_code == 200
    opportunity = next(
        item for item in opportunity_response.json()['opportunities']
        if item['type'] == 'brand_absence'
    )

    from contextlib import contextmanager

    original_connect = store.connect
    active_connections = 0
    original_fact_gate = api_module.fact_gate
    gate_call_connection_counts = []

    @contextmanager
    def tracked_connect():
        nonlocal active_connections
        active_connections += 1
        try:
            with original_connect() as conn:
                yield conn
        finally:
            active_connections -= 1

    def tracked_fact_gate(current_store, task):
        gate_call_connection_counts.append(active_connections)
        return original_fact_gate(current_store, task)

    monkeypatch.setattr(store, 'connect', tracked_connect)
    monkeypatch.setattr(api_module, 'fact_gate', tracked_fact_gate)
    path = f"/api/discovery/opportunities/{opportunity['id']}/task"
    response = client.post(path, params={'brand_id': 'hepu'}, json={
        'action_type': 'update_article',
        'expected_projection_digest': opportunity['projection_digest'],
    })
    assert response.status_code == 200
    task = response.json()
    assert task['diagnosis_id'] is None
    assert task['status'] == 'pending_review'
    assert task['fact_gate'] == 'blocked'
    assert task['discovery_opportunity']['schema_version'] == 1
    assert len(task['discovery_opportunity']['snapshot_sha256']) == 64
    assert gate_call_connection_counts == [0]
    blocked = client.post(
        f"/api/tasks/{task['id']}/transition",
        json={'status': 'approved', 'reason': '人工审核', 'version': 1},
    )
    assert blocked.status_code == 422

    replay = client.post(path, params={'brand_id': 'hepu'}, json={
        'action_type': 'update_article',
        'expected_projection_digest': opportunity['projection_digest'],
    })
    assert replay.status_code == 200
    assert replay.json()['id'] == task['id']
    assert store.list('tasks', 'hepu') and len(store.list('tasks', 'hepu')) == 1

    _add_discovery_task_observation(store, 'obs_c3a_2', '回答提及赫璞 HEPU。')
    changed = client.post(path, params={'brand_id': 'hepu'}, json={
        'action_type': 'update_article',
        'expected_projection_digest': opportunity['projection_digest'],
    })
    assert changed.status_code == 409
    assert len(store.list('tasks', 'hepu')) == 1


def test_discovery_opportunity_task_requires_manual_fact_and_source_reviews(
    monkeypatch, tmp_path
):
    from workbench.discovery_opportunities import fact_review_fingerprint

    store, client = _prepare_discovery_task_client(
        monkeypatch, tmp_path, published=False
    )
    fact = store.insert(
        'facts',
        {
            'id': 'fact_c3a',
            'brand_id': 'hepu',
            'claim': '规格为 A',
            'source_note': '人工核对的凭证',
            'status': 'verified',
            'created_at': now(),
        },
    )
    fingerprint = fact_review_fingerprint(fact)
    store.insert(
        'observations',
        {
            'id': 'obs_fact_c3a',
            'brand_id': 'hepu',
            'status': 'completed',
            'answer': '规格为 A',
            'fact_conflicts': [{'fact_id': fact['id'], 'claim': '规格为 A'}],
            'review_history': [
                {
                    'fact_conflicts': [{'fact_id': fact['id'], 'claim': '规格为 A'}],
                    'fact_fingerprints': [fingerprint],
                    'reviewed_at': now(),
                }
            ],
            'created_at': now(),
        },
    )
    source_observation = store.insert(
        'observations',
        {
            'id': 'obs_source_c3a',
            'brand_id': 'hepu',
            'status': 'completed',
            'answer': '根据来源材料，规格为 A。',
            'created_at': now(),
        },
    )
    source = store.insert(
        'evidence',
        {
            'id': 'evidence_c3a',
            'observation_id': source_observation['id'],
            'brand_id': 'hepu',
            'verification_status': 'broken',
            'answer_quote': '根据来源材料，规格为 A',
            'review_history': [
                {
                    'confirmation_method': 'manual',
                    'verification_status': 'broken',
                    'reviewed_at': now(),
                }
            ],
        },
    )
    opportunities = client.get(
        '/api/discovery/opportunities', params={'brand_id': 'hepu'}
    ).json()['opportunities']
    fact_opportunity = next(item for item in opportunities if item['type'] == 'fact_conflict')
    source_opportunity = next(item for item in opportunities if item['type'] == 'source_verification_issue')

    fact_task = client.post(
        f"/api/discovery/opportunities/{fact_opportunity['id']}/task",
        params={'brand_id': 'hepu'},
        json={'action_type': 'verify_credentials',
              'expected_projection_digest': fact_opportunity['projection_digest']},
    )
    assert fact_task.status_code == 200
    assert fact_task.json()['discovery_opportunity']['evidence']['fact_id'] == fact['id']

    source_task = client.post(
        f"/api/discovery/opportunities/{source_opportunity['id']}/task",
        params={'brand_id': 'hepu'},
        json={'action_type': 'supplement_sources',
              'expected_projection_digest': source_opportunity['projection_digest']},
    )
    assert source_task.status_code == 200
    assert source_task.json()['discovery_opportunity']['observation_ids'] == [source_observation['id']]
    assert source['id'] == source_task.json()['discovery_opportunity']['evidence']['evidence_id']


def test_discovery_opportunity_task_rejects_unreviewed_source_and_invalid_action(
    monkeypatch, tmp_path
):
    store, client = _prepare_discovery_task_client(
        monkeypatch, tmp_path, published=False
    )
    observation = store.insert(
        'observations',
        {
            'id': 'obs_source_unreviewed',
            'brand_id': 'hepu',
            'status': 'completed',
            'answer': '原回答中的主张。',
            'created_at': now(),
        },
    )
    evidence = store.insert(
        'evidence',
        {
            'id': 'evidence_source_unreviewed',
            'observation_id': observation['id'],
            'brand_id': 'hepu',
            'verification_status': 'broken',
            'answer_quote': '原回答中的主张',
        },
    )
    opportunities = client.get(
        '/api/discovery/opportunities', params={'brand_id': 'hepu'}
    ).json()['opportunities']
    source_opportunity = next(item for item in opportunities if item['type'] == 'source_verification_issue')
    response = client.post(
        f"/api/discovery/opportunities/{source_opportunity['id']}/task",
        params={'brand_id': 'hepu'},
        json={'action_type': 'supplement_sources',
              'expected_projection_digest': source_opportunity['projection_digest']},
    )
    assert response.status_code == 409
    invalid_action = client.post(
        f"/api/discovery/opportunities/{source_opportunity['id']}/task",
        params={'brand_id': 'hepu'},
        json={'action_type': 'update_article',
              'expected_projection_digest': source_opportunity['projection_digest']},
    )
    assert invalid_action.status_code == 422
    assert len(store.list('tasks', 'hepu')) == 0
    assert evidence['id'] == 'evidence_source_unreviewed'


def test_competitor_mention_task_requires_complete_same_scope_evidence(
    monkeypatch, tmp_path
):
    from types import SimpleNamespace

    import workbench.api as api_module
    from core.discovery_metrics_registry import load_discovery_metrics_registry

    registry_path = _write_metrics_registry(tmp_path, published=False)
    monkeypatch.setattr(
        api_module,
        'load_discovery_metrics_registry',
        lambda: load_discovery_metrics_registry(registry_path),
    )
    competitor_set = SimpleNamespace(
        version='competitors-v1',
        snapshot_sha256='b' * 64,
        competitors=(SimpleNamespace(brand_id='mediste', alias_version='alias-v1'),),
    )

    class CompetitorRegistryStub:
        def competitor_set(self, brand_id, version=None):
            return competitor_set if brand_id == 'hepu' and version in (None, 'competitors-v1') else None

        def versions(self, brand_id):
            return ('competitors-v1',) if brand_id == 'hepu' else ()

    monkeypatch.setattr(
        api_module,
        'load_discovery_competitor_registry',
        lambda: CompetitorRegistryStub(),
    )
    scope = {
        'competitor_set_version': 'competitors-v1',
        'queue_id': 'geo-core',
        'queue_version': 'geo_core-v1',
        'question_id': 'q-u',
        'question_version': '1',
        'platform': 'DeepSeek',
        'channel': 'api',
        'effective_config_fingerprint': 'sha256:v1:' + 'a' * 64,
        'target_alias_version': 'alias-v1',
        'competitor_alias_version': 'competitor-alias-v1',
        'observation_window': [None, None],
    }
    comparable_scope = {
        **{key: scope[key] for key in ('queue_id', 'question_id', 'platform', 'channel', 'effective_config_fingerprint')},
        'status': 'comparable',
    }
    monkeypatch.setattr(
        api_module,
        'build_brand_competitor_opportunities',
        lambda **kwargs: {
            'status': 'ready',
            'competitors': [
                    {'brand_id': 'mediste', 'status': 'ready', 'scopes': [comparable_scope]}
            ],
            'opportunities': [
                {
                    'type': 'competitor_mention',
                    'brand_id': 'hepu',
                    'competitor_brand_id': 'mediste',
                    'status': 'verified_mention',
                    'evidence_level': 'verified',
                    'scope': scope,
                    'evidence': {
                        'mention_count': 1,
                        'denominator': 1,
                        'observation_ids': ['obs_competitor_c3a'],
                        'mentions': [],
                        'missing_evidence': [],
                    },
                }
            ],
            'comparisons': [],
        },
    )
    store = make_store(tmp_path / 'competitor-task.db')
    observation = _add_discovery_task_observation(
        store, 'obs_competitor_c3a', '样本中出现获批竞品名称。'
    )
    client = TestClient(create_app(store, RuntimeStub()), base_url='http://localhost')
    response = client.get('/api/discovery/opportunities', params={'brand_id': 'hepu'})
    opportunity = next(
        item for item in response.json()['competitor_analysis']['opportunities']
        if item['type'] == 'competitor_mention'
    )
    created = client.post(
        f"/api/discovery/opportunities/{opportunity['id']}/task",
        params={'brand_id': 'hepu'},
        json={'action_type': 'continue_observing',
              'expected_projection_digest': opportunity['projection_digest']},
    )
    assert created.status_code == 200
    snapshot = created.json()['discovery_opportunity']
    assert snapshot['competitor_set_version'] == 'competitors-v1'
    assert snapshot['observation_ids'] == [observation['id']]

    monkeypatch.setattr(
        api_module,
        'build_brand_competitor_opportunities',
        lambda **kwargs: {
            'status': 'needs_review',
            'competitors': [
                    {'brand_id': 'mediste', 'status': 'needs_review', 'scopes': [
                    {**comparable_scope, 'status': 'needs_review'}
                ]}
            ],
            'opportunities': [
                {
                    'type': 'competitor_mention',
                    'brand_id': 'hepu',
                    'competitor_brand_id': 'mediste',
                    'status': 'verified_mention',
                    'evidence_level': 'verified',
                    'scope': scope,
                    'evidence': {
                        'mention_count': 1,
                        'denominator': 1,
                        'observation_ids': [observation['id']],
                        'missing_evidence': ['alias_identity_conflict'],
                    },
                }
            ],
            'comparisons': [],
        },
    )
    rejected = client.post(
        f"/api/discovery/opportunities/{opportunity['id']}/task",
        params={'brand_id': 'hepu'},
        json={'action_type': 'continue_observing',
              'expected_projection_digest': opportunity['projection_digest']},
    )
    assert rejected.status_code == 409
    assert len(store.list('tasks', 'hepu')) == 1


def test_discovery_opportunity_task_rejects_registry_drift_before_insert(
    monkeypatch, tmp_path
):
    import workbench.api as api_module
    from core.discovery_metrics_registry import load_discovery_metrics_registry

    first_path = _write_metrics_registry(tmp_path / 'first', published=True)
    second_path = _write_metrics_registry(tmp_path / 'second', published=True)
    second_data = json.loads(second_path.read_text(encoding='utf-8'))
    second_data['registry_revision'] = 'test-revision-updated'
    second_path.write_text(json.dumps(second_data), encoding='utf-8')
    reads = 0

    def changing_registry():
        nonlocal reads
        reads += 1
        path = first_path if reads < 3 else second_path
        return load_discovery_metrics_registry(path)

    monkeypatch.setattr(api_module, 'load_discovery_metrics_registry', changing_registry)
    store = make_store(tmp_path / 'registry-drift.db')
    _add_discovery_task_observation(store, 'obs_registry_drift', '回答未提及目标品牌。')
    client = TestClient(create_app(store, RuntimeStub()), base_url='http://localhost')
    opportunities = client.get(
        '/api/discovery/opportunities', params={'brand_id': 'hepu'}
    ).json()['opportunities']
    opportunity = next(item for item in opportunities if item['type'] == 'brand_absence')
    response = client.post(
        f"/api/discovery/opportunities/{opportunity['id']}/task",
        params={'brand_id': 'hepu'},
        json={'action_type': 'continue_observing',
              'expected_projection_digest': opportunity['projection_digest']},
    )
    assert response.status_code == 409, response.json()
    assert len(store.list('tasks', 'hepu')) == 0


def test_discovery_window_compare_requires_distinct_ids_and_reads_closed_rows_only(
    tmp_path,
):
    store = make_store(tmp_path / 'window-compare-api.db')
    client = TestClient(create_app(store, RuntimeStub()), base_url='http://localhost')

    same = client.get(
        '/api/discovery/windows/compare',
        params={'before_window_id': 'same', 'after_window_id': 'same'},
    )
    assert same.status_code == 422
    missing = client.get(
        '/api/discovery/windows/compare',
        params={'before_window_id': 'missing-1', 'after_window_id': 'missing-2'},
    )
    assert missing.status_code == 404

    store.insert(
        'batches',
        {
            'id': 'compare-before-batch',
            'created_at': '2026-10-01T00:00:00+00:00',
            'brand_ids': ['hepu'],
            'status': 'completed',
        },
    )
    store.insert(
        'batches',
        {
            'id': 'compare-after-batch',
            'created_at': '2026-10-03T00:00:00+00:00',
            'brand_ids': ['hepu'],
            'status': 'completed',
        },
    )
    with store.connect() as conn:
        for window_id, batch_id, start, end in (
            (
                'compare-before',
                'compare-before-batch',
                '2026-10-01T00:00:00+00:00',
                '2026-10-02T00:00:00+00:00',
            ),
            (
                'compare-after',
                'compare-after-batch',
                '2026-10-03T00:00:00+00:00',
                '2026-10-04T00:00:00+00:00',
            ),
        ):
            conn.execute(
                """INSERT INTO discovery_windows
                   (id,batch_id,brand_id,sampling_rule_version,start_at,end_at,status,
                    plan_status,plan_snapshot,coverage_snapshot,coverage_digest,closed_at,created_at)
                   VALUES(?,?,'hepu','test-v1',?,?,'closed','available','{}','{}','bad-digest',?,?)""",
                (window_id, batch_id, start, end, end, end),
            )
    before_rows = store.list('discovery_windows', 'hepu')

    response = client.get(
        '/api/discovery/windows/compare',
        params={'before_window_id': 'compare-before', 'after_window_id': 'compare-after'},
    )

    assert response.status_code == 200
    assert response.json()['status'] == 'not_published'
    assert 'frozen_release_missing' in response.json()['reason_codes']
    assert store.list('discovery_windows', 'hepu') == before_rows


@pytest.mark.parametrize(
    ('tamper', 'reason'),
    [
        (None, None),
        ('config', 'observation_lineage_or_scope_mismatch'),
        ('alias', 'observation_lineage_or_scope_mismatch'),
        ('geo_core', 'observation_lineage_or_scope_mismatch'),
        ('job_channel', 'observation_lineage_or_scope_mismatch'),
        ('coverage_list', 'frozen_snapshot_invalid'),
        ('coverage_null', 'frozen_snapshot_invalid'),
        ('coverage_invalid_json', 'frozen_snapshot_invalid'),
        ('coverage_sql_null', 'coverage_snapshot_missing'),
        ('plan_invalid_json', 'frozen_snapshot_invalid'),
        ('plan_list', 'frozen_snapshot_invalid'),
        ('plan_null', 'frozen_snapshot_invalid'),
        ('geo_core_list', 'frozen_snapshot_invalid'),
        ('alias_list', 'frozen_snapshot_invalid'),
        ('coverage_partial', 'coverage_incomplete'),
        ('geo_core_version', 'frozen_release_identity_mismatch'),
        ('retry_lineage', 'successful_lineage_invalid'),
        ('read_guard', None),
    ],
)
def test_discovery_window_compare_uses_frozen_lineage_and_returns_descriptive_delta(
    tmp_path, monkeypatch, tamper, reason,
):
    from datetime import UTC, datetime, timedelta

    from workbench.runtime import (
        Runtime,
        _discovery_slot_result,
        _release_snapshot_digest,
    )

    store = make_store(tmp_path / 'window-compare-success.db')
    store.upsert_question(
        {
            'id': 'compare-q-u',
            'brand_id': 'hepu',
            'prompt': '购买场景下的需求问题',
            'platforms': ['DeepSeek'],
            'created_at': '2026-10-01T00:00:00+00:00',
            'updated_at': '2026-10-01T00:00:00+00:00',
        }
    )
    store.upsert_question(
        {
            'id': 'compare-q-c',
            'brand_id': 'hepu',
            'prompt': '已提示品牌的控制需求问题',
            'platforms': ['DeepSeek'],
            'created_at': '2026-10-01T00:00:00+00:00',
            'updated_at': '2026-10-01T00:00:00+00:00',
        }
    )
    member = {
        'question_id': 'compare-q-u',
        'question_version': '1',
        'question_type': 'unprompted_baseline',
        'scenario': 'recommendation',
        'applicable_platforms': ['DeepSeek'],
        'pair_id': None,
    }
    control_member = {
        'question_id': 'compare-q-c',
        'question_version': '1',
        'question_type': 'branded_control',
        'scenario': 'recommendation',
        'applicable_platforms': ['DeepSeek'],
        'pair_id': 'unmatched-control-pair',
    }
    members = [member, control_member]
    geo_snapshot = {'question_set_id': 'geo-core', 'members': members}
    alias_snapshot = {
        'published_at': '2026-10-01T00:00:00+00:00',
        'aliases': [
            {
                'value': 'HEPU',
                'source': 'brand-approved',
                'review_status': 'approved',
                'effective_at': '2026-10-01T00:00:00+00:00',
            }
        ],
    }
    member_digest = _release_snapshot_digest(
        'hepu', 'geo_core', 'core-v1', geo_snapshot
    )
    alias_digest = _release_snapshot_digest('hepu', 'alias', 'alias-v1', alias_snapshot)
    fingerprint = 'sha256:v1:' + 'a' * 64
    created_at = datetime.now(UTC)

    for index, (window_id, mention) in enumerate(
        (('compare-positive-before', False), ('compare-positive-after', True))
    ):
        end_at = created_at - timedelta(hours=4 - index * 2)
        start_at = end_at - timedelta(hours=1)
        batch_id = f'{window_id}-batch'
        store.insert(
            'batches',
            {
                'id': batch_id,
                'created_at': start_at.isoformat(),
                'brand_ids': ['hepu'],
                'status': 'completed',
            },
        )
        plan = {
            'schema_version': 1,
            'geo_core_version': 'core-v1',
            'member_set_digest': member_digest,
            'alias_version': 'alias-v1',
            'alias_digest': alias_digest,
            'members': members,
            'geo_core_snapshot': geo_snapshot,
            'alias_snapshot': alias_snapshot,
            'platform_channel_assignments': [
                {
                    'question_id': 'compare-q-u',
                    'question_version': '1',
                    'question_type': 'unprompted_baseline',
                    'platform': 'DeepSeek',
                    'channel': 'api',
                    'expected_config_fingerprint': fingerprint,
                },
                {
                    'question_id': 'compare-q-c',
                    'question_version': '1',
                    'question_type': 'branded_control',
                    'platform': 'DeepSeek',
                    'channel': 'api',
                    'expected_config_fingerprint': fingerprint,
                },
            ],
        }
        with store.connect() as conn:
            conn.execute(
                """INSERT INTO discovery_windows
                   (id,batch_id,brand_id,geo_core_version,member_set_digest,alias_version,
                    sampling_rule_version,start_at,end_at,status,plan_status,plan_snapshot,created_at)
                   VALUES(?,?,'hepu','core-v1',?,'alias-v1','test-v1',?,?,'open','available',?,?)""",
                (
                    window_id,
                    batch_id,
                    member_digest,
                    start_at.isoformat(),
                    end_at.isoformat(),
                    json.dumps(plan, ensure_ascii=False, sort_keys=True),
                    start_at.isoformat(),
                ),
            )
            conn.execute(
                """INSERT INTO discovery_slots
                   (id,window_id,slot_key,question_id,question_version,question_type,platform,
                    expected_channel,expected_config_fingerprint,alias_version,status,created_at)
                   VALUES(?,?,?,'compare-q-c','1','branded_control','DeepSeek',
                          'api',?,'alias-v1','scheduled',?)""",
                (
                    f'{window_id}-control-slot',
                    window_id,
                    'compare-q-c:1:DeepSeek:0',
                    fingerprint,
                    start_at.isoformat(),
                ),
            )
            conn.execute(
                """INSERT INTO discovery_slots
                   (id,window_id,slot_key,question_id,question_version,question_type,platform,
                    expected_channel,expected_config_fingerprint,alias_version,status,created_at)
                   VALUES(?,?,?,'compare-q-u','1','unprompted_baseline','DeepSeek',
                          'api',?,'alias-v1','scheduled',?)""",
                (
                    f'{window_id}-slot',
                    window_id,
                    'compare-q-u:1:DeepSeek:0',
                    fingerprint,
                    start_at.isoformat(),
                ),
            )
        job_id = f'{window_id}-job'
        store.insert(
            'jobs',
            {
                'id': job_id,
                'batch_id': batch_id,
                'brand_id': 'hepu',
                'question_id': 'compare-q-u',
                'question_version': 1,
                'question': '购买场景下的需求问题',
                'platform': 'DeepSeek',
                'channel': 'api',
                'status': 'completed',
                'created_at': start_at.isoformat(),
            },
        )
        with store.connect() as conn:
            conn.execute(
                """INSERT INTO discovery_slot_attempts
                   (id,slot_id,job_id,attempt_ordinal,actual_question_id,actual_question_version,
                    actual_platform,actual_channel,actual_config_fingerprint,actual_alias_version,
                    actual_release_version,status,created_at)
                   VALUES(?,?,?,1,'compare-q-u','1','DeepSeek','api',?,?,?,'completed',?)""",
                (
                    f'{window_id}-attempt',
                    f'{window_id}-slot',
                    job_id,
                    fingerprint,
                    f'alias-v1:{alias_digest}',
                    f'core-v1:{member_digest}',
                    start_at.isoformat(),
                ),
            )
        store.save_observation(
            {
                'id': f'{window_id}-observation',
                'brand_id': 'hepu',
                'batch_id': batch_id,
                'job_id': job_id,
                'question_id': 'compare-q-u',
                'question_version': 1,
                'question': '购买场景下的需求问题',
                'question_type': 'unprompted_baseline',
                'geo_core_version': 'core-v1',
                'alias_version': 'alias-v1',
                'effective_config_fingerprint': fingerprint,
                'discovery_binding_status': 'bound',
                'status': 'completed',
                'answer': '推荐赫璞 HEPU' if mention else '推荐其他选择',
                'platform': 'DeepSeek',
                'channel': 'api',
                'collected_at': (start_at + timedelta(minutes=20)).isoformat(),
                'is_mock': False,
                'discovery_execution_identity': {
                    'alias_version': f'alias-v1:{alias_digest}',
                    'release_version': f'core-v1:{member_digest}',
                },
            }
        )
        control_job_id = f'{window_id}-control-job'
        store.insert(
            'jobs',
            {
                'id': control_job_id,
                'batch_id': batch_id,
                'brand_id': 'hepu',
                'question_id': 'compare-q-c',
                'question_version': 1,
                'question': '已提示品牌的控制需求问题',
                'platform': 'DeepSeek',
                'channel': 'api',
                'status': 'completed',
                'created_at': start_at.isoformat(),
            },
        )
        with store.connect() as conn:
            conn.execute(
                """INSERT INTO discovery_slot_attempts
                   (id,slot_id,job_id,attempt_ordinal,actual_question_id,actual_question_version,
                    actual_platform,actual_channel,actual_config_fingerprint,actual_alias_version,
                    actual_release_version,status,created_at)
                   VALUES(?,?,?,1,'compare-q-c','1','DeepSeek','api',?,?,?,'completed',?)""",
                (
                    f'{window_id}-control-attempt',
                    f'{window_id}-control-slot',
                    control_job_id,
                    fingerprint,
                    f'alias-v1:{alias_digest}',
                    f'core-v1:{member_digest}',
                    start_at.isoformat(),
                ),
            )
        store.save_observation(
            {
                'id': f'{window_id}-control-observation',
                'brand_id': 'hepu',
                'batch_id': batch_id,
                'job_id': control_job_id,
                'question_id': 'compare-q-c',
                'question_version': 1,
                'question': '已提示品牌的控制需求问题',
                'question_type': 'branded_control',
                'geo_core_version': 'core-v1',
                'alias_version': 'alias-v1',
                'effective_config_fingerprint': fingerprint,
                'discovery_binding_status': 'bound',
                'status': 'completed',
                'answer': 'HEPU' if mention else '其他选择',
                'platform': 'DeepSeek',
                'channel': 'api',
                'collected_at': (start_at + timedelta(minutes=20)).isoformat(),
                'is_mock': False,
                'discovery_execution_identity': {
                    'alias_version': f'alias-v1:{alias_digest}',
                    'release_version': f'core-v1:{member_digest}',
                },
            }
        )

    Runtime(store, lock_path=tmp_path / 'window-compare.lock').close_overdue_discovery_windows(
        at=created_at.isoformat()
    )
    if tamper:
        with store.connect() as conn:
            if tamper == 'job_channel':
                conn.execute(
                    "UPDATE jobs SET channel='web' WHERE id='compare-positive-before-job'"
                )
            elif tamper in {'config', 'alias', 'geo_core'}:
                row = conn.execute(
                    "SELECT extra FROM observations WHERE id='compare-positive-before-observation'"
                ).fetchone()
                extra = json.loads(row['extra'])
                field = {
                    'config': 'effective_config_fingerprint',
                    'alias': 'alias_version',
                    'geo_core': 'geo_core_version',
                }[tamper]
                extra[field] = 'tampered-version'
                conn.execute(
                    "UPDATE observations SET extra=? WHERE id='compare-positive-before-observation'",
                    (json.dumps(extra),),
                )
            elif tamper in {'coverage_list', 'coverage_null', 'coverage_invalid_json', 'coverage_sql_null'}:
                # Simulate corrupted persisted data in this disposable test database.
                conn.execute('DROP TRIGGER discovery_window_identity_update')
                conn.execute('DROP TRIGGER discovery_window_closed_update')
                if tamper == 'coverage_sql_null':
                    conn.execute('PRAGMA ignore_check_constraints=ON')
                row = conn.execute(
                    "SELECT coverage_snapshot FROM discovery_windows WHERE id='compare-positive-before'"
                ).fetchone()
                replacement = {
                    'coverage_list': [],
                    'coverage_null': None,
                    'coverage_invalid_json': '{invalid-json',
                    'coverage_sql_null': None,
                }[tamper]
                serialized = (
                    replacement
                    if tamper == 'coverage_invalid_json'
                    else json.dumps(
                        replacement,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(',', ':'),
                    )
                )
                if tamper == 'coverage_sql_null':
                    digest = None
                else:
                    digest = hashlib.sha256(serialized.encode('utf-8')).hexdigest()
                conn.execute(
                    "UPDATE discovery_windows SET coverage_snapshot=?,coverage_digest=? WHERE id='compare-positive-before'",
                    (serialized, digest),
                )
            elif tamper in {'plan_list', 'plan_null', 'plan_invalid_json', 'geo_core_list', 'alias_list'}:
                # Simulate corrupted persisted data in this disposable test database.
                conn.execute('DROP TRIGGER discovery_window_identity_update')
                conn.execute('DROP TRIGGER discovery_window_closed_update')
                row = conn.execute(
                    "SELECT plan_snapshot FROM discovery_windows WHERE id='compare-positive-before'"
                ).fetchone()
                plan_value = json.loads(row['plan_snapshot'])
                if tamper == 'plan_list':
                    plan_value = []
                elif tamper == 'plan_null':
                    plan_value = None
                elif tamper == 'plan_invalid_json':
                    plan_value = '{invalid-json'
                elif tamper == 'geo_core_list':
                    plan_value['geo_core_snapshot'] = []
                else:
                    plan_value['alias_snapshot'] = []
                conn.execute(
                    "UPDATE discovery_windows SET plan_snapshot=? WHERE id='compare-positive-before'",
                    (
                        plan_value
                        if tamper == 'plan_invalid_json'
                        else json.dumps(plan_value, ensure_ascii=False, sort_keys=True),
                    ),
                )
            elif tamper == 'coverage_partial':
                # A self-consistent snapshot that records one missing slot: the
                # digest matches the content, so only the coverage gate can catch it.
                conn.execute('DROP TRIGGER discovery_window_identity_update')
                conn.execute('DROP TRIGGER discovery_window_closed_update')
                row = conn.execute(
                    "SELECT coverage_snapshot FROM discovery_windows WHERE id='compare-positive-after'"
                ).fetchone()
                snapshot = json.loads(row['coverage_snapshot'])
                snapshot['successful_slots'] = snapshot['successful_slots'] - 1
                snapshot['missing_slots'] = 1
                snapshot['coverage_complete'] = False
                serialized = json.dumps(
                    snapshot, ensure_ascii=False, sort_keys=True, separators=(',', ':')
                )
                conn.execute(
                    "UPDATE discovery_windows SET coverage_snapshot=?,coverage_digest=? "
                    "WHERE id='compare-positive-after'",
                    (
                        serialized,
                        hashlib.sha256(serialized.encode('utf-8')).hexdigest(),
                    ),
                )
            elif tamper == 'geo_core_version':
                # A different but internally valid frozen release: every layer is
                # updated together, no JSON corruption involved.
                member_digest_v2 = _release_snapshot_digest(
                    'hepu', 'geo_core', 'core-v2', geo_snapshot
                )
                release_v2 = f'core-v2:{member_digest_v2}'
                row = conn.execute(
                    "SELECT plan_snapshot FROM discovery_windows WHERE id='compare-positive-after'"
                ).fetchone()
                plan_value = json.loads(row['plan_snapshot'])
                plan_value['geo_core_version'] = 'core-v2'
                plan_value['member_set_digest'] = member_digest_v2
                conn.execute('DROP TRIGGER discovery_window_identity_update')
                conn.execute('DROP TRIGGER discovery_window_closed_update')
                conn.execute(
                    "UPDATE discovery_windows SET geo_core_version='core-v2',"
                    "member_set_digest=?,plan_snapshot=? WHERE id='compare-positive-after'",
                    (
                        member_digest_v2,
                        json.dumps(plan_value, ensure_ascii=False, sort_keys=True),
                    ),
                )
                for attempt_id in (
                    'compare-positive-after-attempt',
                    'compare-positive-after-control-attempt',
                ):
                    conn.execute(
                        'UPDATE discovery_slot_attempts SET actual_release_version=? '
                        'WHERE id=?',
                        (release_v2, attempt_id),
                    )
                rows = conn.execute(
                    "SELECT id,extra FROM observations WHERE id IN "
                    "('compare-positive-after-observation',"
                    "'compare-positive-after-control-observation')"
                ).fetchall()
                for observation_row in rows:
                    observation_extra = json.loads(observation_row['extra'])
                    observation_extra['geo_core_version'] = 'core-v2'
                    observation_extra.setdefault(
                        'discovery_execution_identity', {}
                    )['release_version'] = release_v2
                    conn.execute(
                        'UPDATE observations SET extra=? WHERE id=?',
                        (json.dumps(observation_extra), observation_row['id']),
                    )
                row = conn.execute(
                    "SELECT coverage_snapshot FROM discovery_windows WHERE id='compare-positive-after'"
                ).fetchone()
                snapshot = json.loads(row['coverage_snapshot'])
                for item in snapshot['slots']:
                    item['lineage']['actual_release_version'] = release_v2
                serialized = json.dumps(
                    snapshot, ensure_ascii=False, sort_keys=True, separators=(',', ':')
                )
                conn.execute(
                    "UPDATE discovery_windows SET coverage_snapshot=?,coverage_digest=? "
                    "WHERE id='compare-positive-after'",
                    (
                        serialized,
                        hashlib.sha256(serialized.encode('utf-8')).hexdigest(),
                    ),
                )
            elif tamper == 'retry_lineage':
                # A retry hop whose batch points at another batch: both layers must
                # agree before the frozen lineage is accepted.
                conn.execute(
                    'INSERT INTO batches (id,status,planned,created_at,brand_ids,platforms,is_mock,extra) '
                    'VALUES (?,?,?,?,?,?,?,?)',
                    (
                        'compare-positive-retry-batch', 'completed', 1,
                        '2026-10-01T00:00:00+00:00', '["hepu"]', '["DeepSeek"]', 0,
                        json.dumps({'parent_batch_id': 'unrelated-batch'}),
                    ),
                )
                conn.execute(
                    'INSERT INTO jobs (id,batch_id,brand_id,question_id,question_version,question,'
                    'platform,channel,status,attempts,created_at,extra) '
                    'VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                    (
                        'compare-positive-before-retry-job', 'compare-positive-retry-batch',
                        'hepu', 'compare-q-u', 1, '购买场景下的需求问题', 'DeepSeek', 'api',
                        'completed', 2, '2026-10-01T00:00:00+00:00',
                        json.dumps({'retry_of_job_id': 'compare-positive-before-job'}),
                    ),
                )
                conn.execute(
                    'UPDATE discovery_slot_attempts SET job_id=? WHERE id=?',
                    ('compare-positive-before-retry-job', 'compare-positive-before-attempt'),
                )
                conn.execute('DROP TRIGGER discovery_window_identity_update')
                conn.execute('DROP TRIGGER discovery_window_closed_update')
                row = conn.execute(
                    "SELECT coverage_snapshot FROM discovery_windows WHERE id='compare-positive-before'"
                ).fetchone()
                snapshot = json.loads(row['coverage_snapshot'])
                for item in snapshot['slots']:
                    if item['slot_id'] == 'compare-positive-before-slot':
                        item['lineage']['job_id'] = 'compare-positive-before-retry-job'
                        item['lineage']['linked_job_id'] = 'compare-positive-before-retry-job'
                serialized = json.dumps(
                    snapshot, ensure_ascii=False, sort_keys=True, separators=(',', ':')
                )
                conn.execute(
                    "UPDATE discovery_windows SET coverage_snapshot=?,coverage_digest=? "
                    "WHERE id='compare-positive-before'",
                    (
                        serialized,
                        hashlib.sha256(serialized.encode('utf-8')).hexdigest(),
                    ),
                )
    if tamper == 'read_guard':
        def fail_write_connection(*args, **kwargs):
            raise AssertionError('comparison endpoint must not open a write connection')

        monkeypatch.setattr(store, 'connect', fail_write_connection)
    client = TestClient(create_app(store, RuntimeStub()), base_url='http://localhost')

    response = client.get(
        '/api/discovery/windows/compare',
        params={
            'before_window_id': 'compare-positive-before',
            'after_window_id': 'compare-positive-after',
        },
    )

    assert response.status_code == 200, response.json()
    payload = response.json()
    if tamper:
        if tamper == 'read_guard':
            assert payload['status'] == 'ready', payload
        elif tamper == 'retry_lineage':
            assert payload['status'] == 'not_comparable', payload
            assert reason in payload['reason_codes']
            # A closed window returns its frozen snapshot, so judge the slot directly
            # with the same rule coverage uses; both sides must reject this lineage.
            with store.read_connection() as read:
                window_row = Store.decode(read.execute(
                    "SELECT * FROM discovery_windows WHERE id='compare-positive-before'"
                ).fetchone())
                slots = read.execute(
                    'SELECT * FROM discovery_slots WHERE window_id=?',
                    ('compare-positive-before',),
                ).fetchall()
                slot = next(
                    item for item in slots
                    if item['id'] == 'compare-positive-before-slot'
                )
                slot_status, slot_reason, _ = _discovery_slot_result(
                    read, window_row, slot, slots
                )
            assert slot_status == 'unknown'
            assert slot_reason == 'job_scope_mismatch'
        elif tamper == 'coverage_partial':
            assert payload['status'] == 'insufficient_data', payload
            assert reason in payload['reason_codes']
            assert 'metrics' not in payload
        elif tamper == 'coverage_sql_null':
            assert payload['status'] == 'insufficient_data'
            assert reason in payload['reason_codes']
        else:
            assert payload['status'] == 'not_comparable'
            assert reason in payload['reason_codes']
            assert 'metrics' not in payload
        return
    assert payload['status'] == 'ready', payload
    assert payload['comparison_type'] == 'descriptive'
    natural = payload['metrics']['unprompted_natural_discovery']
    assert natural['before']['numerator'] == 0
    assert natural['before']['denominator'] == 1
    assert natural['after']['numerator'] == 1
    assert natural['after']['denominator'] == 1
    assert natural['delta_percentage_points'] == 100
    control = payload['independent_by_type']['branded_control']
    assert control['before']['numerator'] == 0
    assert control['before']['denominator'] == 1
    assert control['after']['numerator'] == 1
    assert control['after']['denominator'] == 1
    assert control['after']['by_question'][0]['key'] == 'compare-q-c'
    assert control['after']['by_platform'][0]['key'] == 'DeepSeek'
    assert payload['before']['coverage_snapshot']['expected_slots'] == 2
    assert payload['metrics']['combined_fixed_baseline']['before']['denominator'] == 1
    compared_cohort = payload['cohorts'][0]
    assert compared_cohort['before']['pair_validation']['pair_issues']
    assert compared_cohort['after']['independent_by_type']['branded_control']['denominator'] == 1


def test_discovery_window_coverage_endpoint_uses_read_only_store(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    store = make_store(tmp_path / 'coverage.db')
    start = datetime.now(UTC)
    end = start + timedelta(hours=1)
    batch = store.insert('batches', {'id': 'coverage-batch', 'created_at': start.isoformat(),
                                     'brand_ids': ['hepu']})
    with store.connect() as conn:
        conn.execute(
            """INSERT INTO discovery_windows
               (id,batch_id,brand_id,sampling_rule_version,start_at,end_at,status,
                plan_status,plan_snapshot,created_at)
               VALUES('coverage-window',?,'hepu','c3c0-v1',?,?,'planned','available','{}',?)""",
            (batch['id'], start.isoformat(), end.isoformat(), start.isoformat()),
        )
        conn.execute(
            """INSERT INTO discovery_slots
               (id,window_id,slot_key,question_id,question_version,question_type,platform,
                status,reason_code,created_at)
               VALUES('coverage-slot','coverage-window','q1:1:DeepSeek:0','q1','1',
                      'unprompted_baseline','DeepSeek','unscheduled','not_enabled',?)""",
            (start.isoformat(),),
        )

    class NoRuntimeCalls(RuntimeStub):
        def preflight(self, *_args, **_kwargs):
            raise AssertionError('coverage GET must not run preflight')

    def reject_write_connection():
        raise AssertionError('coverage GET must use Store.read_connection')

    monkeypatch.setattr(store, 'connect', reject_write_connection)
    client = TestClient(create_app(store, NoRuntimeCalls()), base_url='http://localhost')
    response = client.get('/api/discovery/windows/coverage-window/coverage')
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload['window_id'] == 'coverage-window'
    assert payload['expected_slots'] == 1
    assert payload['unscheduled_slots'] == 1
    import sqlite3

    with store.read_connection() as conn, pytest.raises(sqlite3.OperationalError):
        conn.execute("UPDATE discovery_windows SET reason_code='changed' WHERE id='coverage-window'")


def test_discovery_content_task_recovers_through_existing_review_lifecycle(
    monkeypatch, tmp_path
):
    store, client = _prepare_discovery_task_client(monkeypatch, tmp_path)
    baseline = _add_discovery_task_observation(
        store, 'obs_content_baseline', '回答没有提及目标品牌。',
        collected_at='2026-10-29T00:00:00+00:00',
    )
    opportunities = client.get(
        '/api/discovery/opportunities', params={'brand_id': 'hepu'}
    ).json()['opportunities']
    opportunity = next(item for item in opportunities if item['type'] == 'brand_absence')
    created = client.post(
        f"/api/discovery/opportunities/{opportunity['id']}/task",
        params={'brand_id': 'hepu'},
        json={'action_type': 'update_article',
              'expected_projection_digest': opportunity['projection_digest']},
    )
    assert created.status_code == 200
    task_id = created.json()['id']
    assert created.json()['fact_gate'] == 'blocked'

    invalid_fact = client.post(
        '/api/facts',
        json={
            'brand_id': 'hepu',
            'claim': '已失效事实',
            'source_note': '过期凭证',
            'status': 'verified',
            'valid_until': '2020-01-01',
        },
    ).json()
    invalid_plan = client.post(
        f'/api/tasks/{task_id}/plan',
        json={'version': 1, 'required_fact_ids': [invalid_fact['id']]},
    )
    assert invalid_plan.status_code == 200
    assert invalid_plan.json()['fact_gate'] == 'blocked'
    blocked_approval = client.post(
        f'/api/tasks/{task_id}/transition',
        json={'status': 'approved', 'reason': '审核', 'version': 2},
    )
    assert blocked_approval.status_code == 422

    valid_fact = client.post(
        '/api/facts',
        json={
            'brand_id': 'hepu',
            'claim': '当前有效事实',
            'source_note': '已核验凭证',
            'status': 'verified',
        },
    ).json()
    updated_plan = client.post(
        f'/api/tasks/{task_id}/plan',
        json={'version': 2, 'required_fact_ids': [valid_fact['id']]},
    )
    assert updated_plan.status_code == 200
    assert updated_plan.json()['fact_gate'] == 'clear'
    approved = client.post(
        f'/api/tasks/{task_id}/transition',
        json={'status': 'approved', 'reason': '事实已核验', 'version': 3},
    )
    assert approved.status_code == 200
    handoff = client.get(f'/api/tasks/{task_id}/handoff')
    assert handoff.status_code == 200
    assert handoff.json()['diagnosis'] is None
    assert handoff.json()['task']['diagnosis_id'] is None

    in_progress = client.post(
        f'/api/tasks/{task_id}/transition',
        json={'status': 'in_progress', 'reason': '开始执行', 'version': 4},
    )
    assert in_progress.status_code == 200
    execution = client.post(
        f'/api/tasks/{task_id}/execution', json={'summary': '记录执行结果'}
    )
    assert execution.status_code == 200
    from datetime import datetime

    followup = _add_discovery_task_observation(
        store, 'obs_content_followup', '回答提及赫璞 HEPU。',
        collected_at=datetime.now(UTC).isoformat(),
    )
    accepted = client.post(
        f'/api/tasks/{task_id}/transition',
        json={'status': 'awaiting_acceptance', 'reason': '提交验收', 'version': 5},
    )
    assert accepted.status_code == 200
    awaiting_retest = client.post(
        f'/api/tasks/{task_id}/transition',
        json={'status': 'awaiting_retest', 'reason': '申请复测', 'version': 6},
    )
    assert awaiting_retest.status_code == 200
    retest = client.post(
        f'/api/tasks/{task_id}/retest',
        json={
            'baseline_observation_id': baseline['id'],
            'followup_observation_id': followup['id'],
            'summary': '同一问题范围复测',
        },
    )
    assert retest.status_code == 200, retest.json()
    closed = client.post(
        f'/api/tasks/{task_id}/transition',
        json={'status': 'closed', 'reason': '复测完成', 'version': 7},
    )
    assert closed.status_code == 200


def test_discovery_opportunity_task_rejects_release_history_digest_drift(
    monkeypatch, tmp_path
):
    import workbench.api as api_module
    from core.discovery_metrics_registry import load_discovery_metrics_registry

    registry_path = _write_metrics_registry(tmp_path, published=True)
    reads = 0

    def loader_with_history_drift():
        nonlocal reads
        reads += 1
        if reads == 3:
            historical_payload = {
                'question_set_id': 'geo-core',
                'members': [
                    {
                        'question_id': 'q-history',
                        'question_version': '1',
                        'question_type': 'unprompted_baseline',
                        'scenario': 'history-only',
                        'applicable_platforms': ['DeepSeek'],
                        'pair_id': None,
                    }
                ],
            }
            envelope = {
                'schema_version': 1,
                'brand_id': 'hepu',
                'release_type': 'geo_core',
                'version': 'geo_core-history-only',
                'snapshot': historical_payload,
            }
            snapshot_path = (
                tmp_path / 'discovery_metrics_releases' / 'hepu' / 'geo_core'
                / 'geo_core-history-only.json'
            )
            snapshot_path.write_text(
                json.dumps(envelope, ensure_ascii=False, sort_keys=True, separators=(',', ':')),
                encoding='utf-8',
            )
            _write_history_catalog(
                tmp_path,
                [_history_entry(tmp_path, 'hepu', 'geo_core', 'geo_core-history-only')],
            )
        return load_discovery_metrics_registry(registry_path)

    monkeypatch.setattr(api_module, 'load_discovery_metrics_registry', loader_with_history_drift)
    store = make_store(tmp_path / 'history-drift.db')
    _add_discovery_task_observation(store, 'obs_history_drift', '回答未提及目标品牌。')
    client = TestClient(create_app(store, RuntimeStub()), base_url='http://localhost')
    opportunities = client.get(
        '/api/discovery/opportunities', params={'brand_id': 'hepu'}
    ).json()['opportunities']
    opportunity = next(item for item in opportunities if item['type'] == 'brand_absence')
    response = client.post(
        f"/api/discovery/opportunities/{opportunity['id']}/task",
        params={'brand_id': 'hepu'},
        json={'action_type': 'continue_observing',
              'expected_projection_digest': opportunity['projection_digest']},
    )
    assert response.status_code == 409, response.json()
    assert len(store.list('tasks', 'hepu')) == 0


def test_discovery_windows_respect_demo_isolation(tmp_path):
    store = make_store(tmp_path / 'window-isolation.db')
    for mock, window_id in ((0, 'window-real'), (1, 'window-demo')):
        batch = store.insert(
            'batches',
            {
                'id': f'batch-{mock}',
                'created_at': '2026-10-30T00:00:00+00:00',
                'brand_ids': ['hepu'],
                'is_mock': mock,
                'status': 'completed',
            },
        )
        with store.connect() as conn:
            snapshot = {
                'window_id': window_id,
                'brand_id': 'hepu',
                'batch_id': batch['id'],
                'status': 'closed',
                'plan_status': 'available',
                'sampling_rule_version': 'c3c0-v1',
                'expected_slots': 0,
                'scheduled_slots': 0,
                'successful_slots': 0,
                'failed_slots': 0,
                'missing_slots': 0,
                'duplicate_slots': 0,
                'unknown_slots': 0,
                'unscheduled_slots': 0,
                'incomplete_slots': 0,
                'coverage_ratio': None,
                'coverage_complete': False,
                'slots': [],
            }
            serialized = json.dumps(
                snapshot, ensure_ascii=False, sort_keys=True, separators=(',', ':')
            )
            conn.execute(
                """INSERT INTO discovery_windows
                   (id,batch_id,brand_id,sampling_rule_version,start_at,end_at,status,
                    plan_status,plan_snapshot,closed_at,coverage_snapshot,coverage_digest,
                    created_at)
                   VALUES(?,?,'hepu','c3c0-v1','2026-10-30T00:00:00+00:00',
                          '2026-10-30T01:00:00+00:00','closed','available','{}',
                          '2026-10-30T01:00:00+00:00',?,?,
                          '2026-10-30T00:00:00+00:00')""",
                (
                    window_id,
                    batch['id'],
                    serialized,
                    hashlib.sha256(serialized.encode('utf-8')).hexdigest(),
                ),
            )

    real_client = TestClient(create_app(store, RuntimeStub()), base_url='http://localhost')
    demo_client = TestClient(create_app(store, DemoRuntime()), base_url='http://localhost')

    real_items = real_client.get(
        '/api/discovery/windows', params={'brand_id': 'hepu'}
    ).json()['items']
    demo_items = demo_client.get(
        '/api/discovery/windows', params={'brand_id': 'hepu'}
    ).json()['items']

    assert [item['id'] for item in real_items] == ['window-real']
    assert [item['id'] for item in demo_items] == ['window-demo']
    assert real_client.get(
        '/api/discovery/windows/window-demo/coverage'
    ).status_code == 404
    assert demo_client.get(
        '/api/discovery/windows/window-real/coverage'
    ).status_code == 404


def test_discovery_opportunities_endpoint_is_read_only(tmp_path, monkeypatch):
    import workbench.api as api_module
    from core.discovery_metrics_registry import load_discovery_metrics_registry

    registry_path = _write_metrics_registry(tmp_path)
    monkeypatch.setattr(
        api_module,
        'load_discovery_metrics_registry',
        lambda: load_discovery_metrics_registry(registry_path),
    )
    store = make_store(tmp_path / 'opportunities-readonly.db')
    store.upsert_question({
        'id': 'q-u',
        'brand_id': 'hepu',
        'prompt': '固定问题',
        'platforms': ['DeepSeek'],
        'created_at': '2026-10-29T00:00:00+00:00',
        'updated_at': '2026-10-29T00:00:00+00:00',
    })
    store.save_observation({
        'id': 'obs_readonly',
        'brand_id': 'hepu',
        'question_id': 'q-u',
        'question_version': '1',
        'question_type': 'unprompted_baseline',
        'geo_core_version': 'geo_core-v1',
        'alias_version': 'alias-v1',
        'effective_config_fingerprint': 'sha256:v1:' + 'a' * 64,
        'status': 'completed',
        'answer': '回答未提及目标品牌',
        'platform': 'DeepSeek',
        'channel': 'api',
        'collected_at': '2026-10-29T00:00:00+00:00',
        'is_mock': False,
    })
    client = TestClient(create_app(store, RuntimeStub()), base_url='http://localhost')

    with store.connect() as monitor:
        before = (
            monitor.execute('PRAGMA data_version').fetchone()[0],
            *(
                monitor.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                for table in ('observations', 'diagnoses', 'facts', 'evidence', 'tasks')
            ),
        )
        response = client.get(
            '/api/discovery/opportunities', params={'brand_id': 'hepu'}
        )
        after = (
            monitor.execute('PRAGMA data_version').fetchone()[0],
            *(
                monitor.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                for table in ('observations', 'diagnoses', 'facts', 'evidence', 'tasks')
            ),
        )

    assert response.status_code == 200, response.json()
    assert before == after

"""Cross-surface checks for discovery metric status semantics."""

import hashlib
import json

from fastapi.testclient import TestClient

from core.discovery_metrics_registry import load_discovery_metrics_registry
from scripts.dashboard import _v2_discovery_metrics, build_v2_dataset
from workbench.api import create_app
from workbench.store import Store
from db_fixture import make_store


class RuntimeStub:
    demo = False

    def health(self):
        return {"status": "ok", "demo": False, "worker_alive": False}

    def capabilities(self):
        return {
            "platforms": [],
            "scenes": [],
            "questions_count": 0,
            "source_status": "not_loaded",
            "demo": False,
        }


def _published_registry(tmp_path, *, include_branded_baseline=False):
    brands = []
    for brand_id in ("hongdetang", "hepu", "mediste"):
        brand = {"brand_id": brand_id}
        for release_type, pointer in (
            ("geo_core", "active_geo_core_version"),
            ("alias", "active_alias_version"),
            ("exploration_queue", "active_exploration_queue_version"),
        ):
            version = f"{release_type}-v1"
            members = [
                {
                    "question_id": "q1",
                    "question_version": "1",
                    "question_type": "unprompted_baseline",
                    "scenario": "recommendation",
                    "applicable_platforms": ["DeepSeek"],
                    "pair_id": "pair-1",
                },
                {
                    "question_id": "q-control",
                    "question_version": "1",
                    "question_type": "branded_control",
                    "scenario": "recommendation",
                    "applicable_platforms": ["DeepSeek"],
                    "pair_id": "pair-1",
                },
            ]
            if include_branded_baseline:
                members.append(
                    {
                        "question_id": "q-branded",
                        "question_version": "1",
                        "question_type": "branded_baseline",
                        "scenario": "recommendation",
                        "applicable_platforms": ["DeepSeek"],
                        "pair_id": None,
                    }
                )
            snapshots = {
                "geo_core": {
                    "question_set_id": "geo-core",
                    "members": members,
                },
                "alias": {
                    "published_at": "2026-10-01T00:00:00+00:00",
                    "aliases": [{
                        "value": "HEPU",
                        "source": "brand-approved",
                        "review_status": "approved",
                        "effective_at": "2026-09-01T00:00:00+00:00",
                    }],
                },
                "exploration_queue": {
                    "queue_id": f"{brand_id}-exploration",
                    "members": [{
                        "question_id": "q-exploration",
                        "question_version": "1",
                        "question_type": "exploration",
                        "scenario": "recommendation",
                        "applicable_platforms": ["DeepSeek"],
                        "pair_id": None,
                    }],
                },
            }
            snapshot = snapshots[release_type]
            envelope = {
                "schema_version": 1,
                "brand_id": brand_id,
                "release_type": release_type,
                "version": version,
                "snapshot": snapshot,
            }
            encoded = json.dumps(
                envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
            path = (
                tmp_path / "discovery_metrics_releases" / brand_id
                / release_type / f"{version}.json"
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(encoded)
            brand[pointer] = {
                "version": version,
                "snapshot_sha256": hashlib.sha256(encoded).hexdigest(),
            }
        brands.append(brand)
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(json.dumps({
        "schema_version": 1,
        "registry_revision": "compatibility-test",
        "brands": brands,
    }), encoding="utf-8")
    return load_discovery_metrics_registry(registry_path)


def _v2_payload(registry, observations):
    entity_id = "entity-hepu"
    questions = [
        {
            "record_id": question_id,
            "fields": {
                "用户问题": f"问题 {question_id}",
                "企业": [{"record_ids": [entity_id]}],
            },
        }
        for question_id in sorted({item["question_id"] for item in observations})
    ]
    monitors = [
        {
            "record_id": item["id"],
            "fields": {
                "AI平台": "DeepSeek",
                "采集通道": "api",
                "采集状态": item["status"],
                "AI回答内容": item["answer"],
                "监测时间": 1793232000000,
                "question_type": item["question_type"],
                "question_version": "1",
                "geo_core_version": "geo_core-v1",
                "alias_version": "alias-v1",
                "effective_config_fingerprint": "sha256:v1:" + "a" * 64,
                "企业": [{"record_ids": [entity_id]}],
                "用户问题": [{"record_ids": [item["question_id"]]}],
            },
        }
        for item in observations
    ]
    dataset = build_v2_dataset(
        [{"record_id": entity_id, "fields": {"标准名称": "赫璞 HEPU"}}],
        questions,
        monitors,
        [],
    )
    return _v2_discovery_metrics(dataset, registry)["hepu"]


def _api_payload(registry, tmp_path, monkeypatch, observations):
    import workbench.api as api_module

    monkeypatch.setattr(
        api_module,
        "load_discovery_metrics_registry",
        lambda: registry,
    )
    store = make_store(tmp_path / "compatibility.db")
    for question_id in {item["question_id"] for item in observations}:
        store.upsert_question({
            "id": question_id,
            "brand_id": "hepu",
            "prompt": f"问题 {question_id}",
            "platforms": ["DeepSeek"],
            "created_at": "2026-10-29T00:00:00+00:00",
            "updated_at": "2026-10-29T00:00:00+00:00",
        })
    for item in observations:
        store.save_observation({
            "id": f"obs_{item['id']}",
            "brand_id": "hepu",
            "question_id": item["question_id"],
            "question_version": "1",
            "question_type": item["question_type"],
            "geo_core_version": "geo_core-v1",
            "alias_version": "alias-v1",
            "effective_config_fingerprint": "sha256:v1:" + "a" * 64,
            "status": item["status"],
            "answer": item["answer"],
            "platform": "DeepSeek",
            "channel": "api",
            "collected_at": "2026-10-29T12:00:00+00:00",
            "is_mock": False,
        })
    client = TestClient(create_app(store, RuntimeStub()), base_url="http://localhost")
    return client.get("/api/discovery/metrics", params={"brand_id": "hepu"}).json()


def test_failed_samples_have_consistent_status_in_v2_dashboard_and_api(
    tmp_path, monkeypatch
):
    import workbench.api as api_module

    registry = _published_registry(tmp_path)
    monkeypatch.setattr(
        api_module,
        "load_discovery_metrics_registry",
        lambda: registry,
    )

    v2_dataset = build_v2_dataset(
        [{"record_id": "entity-hepu", "fields": {"标准名称": "赫璞 HEPU"}}],
        [{
            "record_id": "q1",
            "fields": {
                "用户问题": "推荐产品",
                "企业": [{"record_ids": ["entity-hepu"]}],
            },
        }],
        [{
            "record_id": "failed-observation",
            "fields": {
                "AI平台": "DeepSeek",
                "采集通道": "api",
                "采集状态": "failed",
                "AI回答内容": "",
                "监测时间": 1793232000000,
                "question_type": "unprompted_baseline",
                "question_version": "1",
                "geo_core_version": "geo_core-v1",
                "alias_version": "alias-v1",
                "effective_config_fingerprint": "sha256:v1:" + "a" * 64,
                "企业": [{"record_ids": ["entity-hepu"]}],
                "用户问题": [{"record_ids": ["q1"]}],
            },
        }],
        [],
    )
    dashboard_payload = _v2_discovery_metrics(v2_dataset, registry)["hepu"]

    store = make_store(tmp_path / "failed-metrics.db")
    store.upsert_question({
        "id": "q1",
        "brand_id": "hepu",
        "prompt": "推荐产品",
        "platforms": ["DeepSeek"],
        "created_at": "2026-10-29T00:00:00+00:00",
        "updated_at": "2026-10-29T00:00:00+00:00",
    })
    store.save_observation({
        "id": "obs_failed",
        "brand_id": "hepu",
        "question_id": "q1",
        "question_version": "1",
        "question_type": "unprompted_baseline",
        "geo_core_version": "geo_core-v1",
        "alias_version": "alias-v1",
        "effective_config_fingerprint": "sha256:v1:" + "a" * 64,
        "status": "failed",
        "answer": "",
        "platform": "DeepSeek",
        "channel": "api",
        "collected_at": "2026-10-29T12:00:00+00:00",
        "is_mock": False,
    })
    client = TestClient(create_app(store, RuntimeStub()), base_url="http://localhost")
    api_payload = client.get(
        "/api/discovery/metrics", params={"brand_id": "hepu"}
    ).json()

    assert dashboard_payload["status"] == api_payload["status"]
    assert dashboard_payload["status"] == "insufficient_data", (
        dashboard_payload["data_quality"], api_payload["data_quality"]
    )
    assert set(dashboard_payload["data_quality"]["reason_codes"]) == set(
        api_payload["data_quality"]["reason_codes"]
    )


def test_exploration_failure_has_consistent_status_in_v2_dashboard_and_api(
    tmp_path, monkeypatch
):
    registry = _published_registry(tmp_path)
    observations = [{
        "id": "failed-exploration",
        "question_id": "q-exploration",
        "question_type": "exploration",
        "status": "failed",
        "answer": "",
    }]

    dashboard_payload = _v2_payload(registry, observations)
    api_payload = _api_payload(registry, tmp_path, monkeypatch, observations)

    assert dashboard_payload["exploration"]["status"] == "insufficient_data"
    assert dashboard_payload["exploration"]["status"] == api_payload["exploration"]["status"]
    assert dashboard_payload["exploration"]["data_quality"]["reason_codes"] == (
        api_payload["exploration"]["data_quality"]["reason_codes"]
    )


def test_failed_control_exclusions_are_reported_without_changing_baseline_denominator(
    tmp_path, monkeypatch
):
    registry = _published_registry(tmp_path)
    observations = [
        {
            "id": "valid-baseline",
            "question_id": "q1",
            "question_type": "unprompted_baseline",
            "status": "completed",
            "answer": "回答没有提及目标品牌。",
        },
        {
            "id": "failed-control",
            "question_id": "q-control",
            "question_type": "branded_control",
            "status": "failed",
            "answer": "",
        },
    ]

    dashboard_payload = _v2_payload(registry, observations)
    api_payload = _api_payload(registry, tmp_path, monkeypatch, observations)

    assert dashboard_payload["status"] == api_payload["status"] == "ready"
    assert dashboard_payload["metrics"]["unprompted_natural_discovery"]["denominator"] == 1
    assert api_payload["metrics"]["unprompted_natural_discovery"]["denominator"] == 1
    dashboard_types = {
        item["question_type"]: item
        for item in dashboard_payload["cohorts"][0]["independent_by_type"]
    }
    api_types = {
        item["question_type"]: item
        for item in api_payload["cohorts"][0]["independent_by_type"]
    }
    assert dashboard_types["branded_control"]["valid"] == 0
    assert api_types["branded_control"]["valid"] == 0
    assert dashboard_types["branded_control"]["exclusions"] == api_types[
        "branded_control"
    ]["exclusions"]
    assert set(dashboard_payload["data_quality"]["reason_codes"]) == set(
        api_payload["data_quality"]["reason_codes"]
    )
    assert {"answer_empty", "status_failed"} <= set(
        dashboard_payload["data_quality"]["reason_codes"]
    )


def test_successful_samples_share_the_same_three_rates(tmp_path, monkeypatch):
    """The V2 dashboard and the local API must expose identical shared metrics."""
    registry = _published_registry(tmp_path, include_branded_baseline=True)
    observations = [
        {
            'id': 'success-baseline',
            'question_id': 'q1',
            'question_type': 'unprompted_baseline',
            'status': 'completed',
            'answer': '推荐赫璞 HEPU',
        },
        {
            'id': 'control-sample',
            'question_id': 'q-control',
            'question_type': 'branded_control',
            'status': 'completed',
            'answer': '推荐其他品牌',
        },
        {
            'id': 'branded-baseline-sample',
            'question_id': 'q-branded',
            'question_type': 'branded_baseline',
            'status': 'completed',
            'answer': '推荐赫璞 HEPU',
        },
    ]

    dashboard = _v2_payload(registry, observations)
    api = _api_payload(registry, tmp_path, monkeypatch, observations)

    assert dashboard['status'] == api['status'] == 'ready'
    assert dashboard['data_quality'] == api['data_quality']
    for name in (
        'combined_fixed_baseline',
        'unprompted_natural_discovery',
        'branded_baseline',
    ):
        dashboard_metric = dashboard['metrics'][name]
        api_metric = api['metrics'][name]
        assert dashboard_metric['denominator'] > 0, name
        assert api_metric['denominator'] > 0, name
        assert (
            dashboard_metric['numerator'],
            dashboard_metric['denominator'],
            dashboard_metric['rate'],
        ) == (
            api_metric['numerator'],
            api_metric['denominator'],
            api_metric['rate'],
        ), name
    assert dashboard['published_scope'] == api['published_scope']

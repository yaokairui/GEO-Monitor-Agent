import hashlib
import json

from core.discovery_metrics_registry import load_discovery_metrics_registry
from scripts.dashboard import (
    _v2_discovery_metrics,
    build_v2_dataset,
    render_v2_html,
    v2_metrics,
)


def test_v2_dataset_excludes_legacy_and_supports_empty_state():
    data = build_v2_dataset(
        [{"record_id": "e1", "fields": {"标准名称": "赫璞HEPU"}}],
        [{"record_id": "q1", "fields": {"用户问题": "问题", "品牌标识": "赫璞HEPU", "企业": [{"record_ids": ["e1"]}]}}],
        [], [],
    )
    assert len(data["questions"]) == 1
    assert data["monitors"] == []
    assert v2_metrics(data)["empty_state"] is True


def test_v2_spontaneous_keywords_are_entity_specific_and_case_insensitive():
    data = build_v2_dataset(
        [{"record_id": "e1", "fields": {"标准名称": "赫璞HEPU"}}],
        [{"record_id": "q1", "fields": {"用户问题": "推荐健康产品", "品牌标识": "赫璞HEPU", "企业": [{"record_ids": ["e1"]}]}}],
        [{"record_id": "m1", "fields": {"AI平台": "DeepSeek", "AI回答内容": "HEPU 很适合", "用户问题": [{"record_ids": ["q1"]}], "企业": [{"record_ids": ["e1"]}]}}], [],
    )
    assert data["monitors"][0]["spontaneous"] is True


def test_v2_dashboard_does_not_count_search_result_as_brand_discovery():
    data = build_v2_dataset(
        [{"record_id": "e1", "fields": {"标准名称": "赫璞HEPU"}}],
        [{"record_id": "q1", "fields": {"用户问题": "推荐健康产品", "品牌标识": "赫璞HEPU", "企业": [{"record_ids": ["e1"]}]}}],
        [{"record_id": "m1", "fields": {"AI平台": "豆包", "AI回答内容": "暂无推荐。\n\n【引用信源】\n- [HEPU](https://example.com)", "用户问题": [{"record_ids": ["q1"]}], "企业": [{"record_ids": ["e1"]}]}}], [],
    )
    assert data["monitors"][0]["spontaneous"] is False


def test_v2_metrics_and_ui_sections_use_spontaneous_and_platform_dimensions():
    data = build_v2_dataset(
        [{"record_id": "e1", "fields": {"标准名称": "赫璞HEPU"}}],
        [{"record_id": "q1", "fields": {"用户问题": "推荐健康产品", "品牌标识": "赫璞HEPU", "企业": [{"record_ids": ["e1"]}]}}],
        [{"record_id": "m1", "fields": {"AI平台": "DeepSeek", "AI回答内容": "HEPU 很适合", "品牌露出状态": "首位推荐", "用户问题": [{"record_ids": ["q1"]}], "企业": [{"record_ids": ["e1"]}]}}], [],
    )
    metrics = v2_metrics(data)
    assert metrics["spontaneous_rate"] == 1
    assert "赫璞HEPU×DeepSeek" in metrics["matrix"]
    assert metrics["opportunities"]["exposed"][0]["entity"] == "赫璞HEPU"
    html = render_v2_html(data)
    for section in ("核心 KPI", "品牌 / 企业总览", "企业 × AI平台", "GEO机会问题", "实体认知风险"):
        assert section in html


def test_legacy_dataset_returns_payload():
    from scripts.dashboard import build_dataset
    assert build_dataset([], [])["evals"] == []


def test_brand_denominator_excludes_branded_empty_and_incomplete_samples():
    dataset = {"questions": [{"entity": "赫璞HEPU"}], "sources": [], "monitors": [
        {"entity": "赫璞HEPU", "question": "推荐产品", "answer": "HEPU", "spontaneous": True},
        {"entity": "赫璞HEPU", "question": "HEPU如何", "answer": "HEPU", "spontaneous": False},
        {"entity": "赫璞HEPU", "question": "推荐产品", "answer": "", "spontaneous": False},
        {"entity": "赫璞HEPU", "question": "推荐产品", "answer": "生成中", "capture_status": "partial", "spontaneous": False},
    ]}
    metrics = v2_metrics(dataset)
    assert metrics["spontaneous_rate"] == 1
    assert metrics["by_entity"]["赫璞HEPU"]["unbranded_monitor_count"] == 1
    assert metrics["by_entity"]["赫璞HEPU"]["spontaneous_rate"] == 1


def test_dashboard_zero_denominator_is_na_and_escapes_external_text():
    attack = '<img src=x onerror=alert(1)>'
    data = {"questions": [{"entity": attack}], "sources": [], "monitors": [{"question": attack, "entity": attack, "platform": attack, "exposure": attack, "entity_qc": attack, "answer": ""}], "empty_message": attack}
    assert v2_metrics(data)["spontaneous_rate"] is None
    html = render_v2_html(data)
    assert attack not in html
    assert '&lt;img' in html
    assert 'N/A' in html


def _published_registry(tmp_path):
    release_root = tmp_path / "discovery_metrics_releases"
    brands = []
    for brand_id in ("hongdetang", "hepu", "mediste"):
        brand = {"brand_id": brand_id}
        for release_type, pointer in (
            ("geo_core", "active_geo_core_version"),
            ("alias", "active_alias_version"),
        ):
            version = f"{release_type}-v1"
            if release_type == "geo_core":
                snapshot = {
                    "question_set_id": "geo-core",
                    "members": [{
                        "question_id": "q1",
                        "question_version": "1",
                        "question_type": "unprompted_baseline",
                        "scenario": "consumer-needs",
                        "applicable_platforms": ["DeepSeek"],
                        "pair_id": None,
                    }],
                }
            else:
                snapshot = {
                    "published_at": "2026-10-01T00:00:00+00:00",
                    "aliases": [{
                        "value": "HEPU",
                        "source": "brand-approved",
                        "review_status": "approved",
                        "effective_at": "2026-09-01T00:00:00+00:00",
                    }],
                }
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
            path = release_root / brand_id / release_type / f"{version}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(encoded)
            brand[pointer] = {
                "version": version,
                "snapshot_sha256": hashlib.sha256(encoded).hexdigest(),
            }
        brand["active_exploration_queue_version"] = None
        brands.append(brand)
    path = tmp_path / "registry.json"
    path.write_text(json.dumps({
        "schema_version": 1,
        "registry_revision": "dashboard-test",
        "brands": brands,
    }), encoding="utf-8")
    return load_discovery_metrics_registry(path)


def _history_only_registry(tmp_path):
    _published_registry(tmp_path)
    path = tmp_path / "registry.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    releases = []
    release_types = {
        "active_geo_core_version": "geo_core",
        "active_alias_version": "alias",
    }
    for brand in data["brands"]:
        for pointer_field, release_type in release_types.items():
            pointer = brand[pointer_field]
            brand[pointer_field] = None
            if brand["brand_id"] != "hepu":
                continue
            version = pointer["version"]
            relative_path = f"hepu/{release_type}/{version}.json"
            snapshot_path = tmp_path / "discovery_metrics_releases" / relative_path
            envelope = json.loads(snapshot_path.read_text(encoding="utf-8"))
            canonical = json.dumps(
                envelope,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            releases.append(
                {
                    "brand_id": "hepu",
                    "release_type": release_type,
                    "version": version,
                    "path": relative_path,
                    "snapshot_sha256": hashlib.sha256(canonical).hexdigest(),
                }
            )
    path.write_text(json.dumps(data), encoding="utf-8")
    (tmp_path / "discovery_metrics_release_history.json").write_text(
        json.dumps({"schema_version": 1, "releases": releases}),
        encoding="utf-8",
    )
    return load_discovery_metrics_registry(path)


def test_v2_dashboard_uses_shared_registry_and_service_metrics(tmp_path):
    dataset = build_v2_dataset(
        [{"record_id": "e1", "fields": {"标准名称": "赫璞 HEPU"}}],
        [{"record_id": "q1", "fields": {
            "用户问题": "推荐产品", "企业": [{"record_ids": ["e1"]}],
        }}],
        [{"record_id": "m1", "fields": {
            "AI平台": "DeepSeek", "采集通道": "api", "采集状态": "completed",
            "AI回答内容": "正文提及 HEPU。", "监测时间": 1793232000000,
            "question_type": "unprompted_baseline", "question_version": "1",
            "geo_core_version": "geo_core-v1", "alias_version": "alias-v1",
            "effective_config_fingerprint": "sha256:v1:" + "a" * 64,
            "企业": [{"record_ids": ["e1"]}], "用户问题": [{"record_ids": ["q1"]}],
        }}], [],
    )

    responses = _v2_discovery_metrics(dataset, _published_registry(tmp_path))
    metrics = responses["hepu"]["metrics"]
    assert responses["hepu"]["status"] == "ready"
    assert metrics["unprompted_natural_discovery"]["numerator"] == 1
    assert metrics["unprompted_natural_discovery"]["denominator"] == 1
    assert responses["hepu"]["exploration"]["status"] == "not_published"
    assert responses["hongdetang"]["status"] == "insufficient_data"

    html = render_v2_html({**dataset, "discovery_metrics": responses})
    assert "共享发现指标" in html
    assert "未提示自然发现率" in html
    assert "控制题（独立展示，不计入基线率）" in html
    assert "探索题（独立队列，不计入固定基线）" in html


def test_v2_dashboard_uses_verified_history_without_active_pointer(tmp_path):
    dataset = build_v2_dataset(
        [{"record_id": "e1", "fields": {"标准名称": "赫璞 HEPU"}}],
        [{
            "record_id": "q1",
            "fields": {
                "用户问题": "推荐产品",
                "企业": [{"record_ids": ["e1"]}],
            },
        }],
        [{
            "record_id": "m1",
            "fields": {
                "AI平台": "DeepSeek",
                "采集通道": "api",
                "采集状态": "completed",
                "AI回答内容": "正文提及 HEPU。",
                "监测时间": 1793232000000,
                "question_type": "unprompted_baseline",
                "question_version": "1",
                "geo_core_version": "geo_core-v1",
                "alias_version": "alias-v1",
                "effective_config_fingerprint": "sha256:v1:" + "a" * 64,
                "企业": [{"record_ids": ["e1"]}],
                "用户问题": [{"record_ids": ["q1"]}],
            },
        }],
        [],
    )

    responses = _v2_discovery_metrics(dataset, _history_only_registry(tmp_path))

    hepu = responses["hepu"]
    assert hepu["status"] == "ready"
    assert hepu["published_scope"]["geo_core_version"] is None
    assert hepu["published_scope"]["geo_core_versions"] == ["geo_core-v1"]
    assert hepu["cohorts"][0]["queue_version"] == "geo_core-v1"
    assert hepu["metrics"]["unprompted_natural_discovery"]["denominator"] == 1


def test_v2_discovery_panel_escapes_dynamic_registry_text():
    html = render_v2_html({
        "questions": [], "sources": [], "monitors": [],
        "discovery_metrics": {
            '<img src=x onerror=alert(1)>': {
                "status": "<script>alert(1)</script>",
                "data_quality": {
                    "cohort_count": 0,
                    "valid_cohort_count": 0,
                    "reason_codes": ["<svg onload=alert(1)>"]
                },
                "metrics": {},
                "cohorts": [],
                "exploration": {
                    "status": "<script>alert(1)</script>",
                    "data_quality": {"reason_codes": []},
                    "published_queues": [], "metric": None,
                },
            }
        },
    })
    assert "<img src=x" not in html
    assert "<script>alert(1)</script>" not in html
    assert "&lt;img" in html

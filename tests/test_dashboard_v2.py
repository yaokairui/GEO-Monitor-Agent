from scripts.dashboard import build_v2_dataset, render_v2_html, v2_metrics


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

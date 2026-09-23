from scripts.dashboard import build_v2_dataset, v2_metrics, render_v2_html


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

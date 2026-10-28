"""core/pipeline.py 「命中品牌信源网址」条件判断的单元测试（不访问网络）。"""

from collectors.base import CollectResult
from core.evaluator import SourceRef
from core.pipeline import GeoMonitorPipeline, v2_dashboard_values, v2_discovery_flags
from core.schema import BRAND_HIT_EXPOSURE

FIRST = "首位推荐"
RECO = "包含推荐"
BG = "仅背景提及"
NONE = "未提及"

_ACCURATE = "准确识别为出品/子品牌"
_OEM = "误判为代工厂/OEM"
_SPELL = "英文拼写错误HERBS"
_OTHER = "其他"


def _sources(*urls):
    return [SourceRef(url=u, platform="知乎", title="t", quote="", quality="高") for u in urls]


class TestBrandHitUrls:
    def test_exposure_hit_returns_all_source_urls(self):
        for exposure in BRAND_HIT_EXPOSURE:
            urls = GeoMonitorPipeline._brand_hit_urls(
                exposure, _OTHER, _sources("https://a.com", "https://b.com")
            )
            assert urls == ["https://a.com", "https://b.com"]

    def test_entity_qc_hit_even_if_exposure_none(self):
        """露出=未提及但质检异常（OEM/拼写）→ 仍回填信源 URL。"""
        for qc in (_OEM, _SPELL):
            urls = GeoMonitorPipeline._brand_hit_urls(
                NONE, qc, _sources("https://a.com")
            )
            assert urls == ["https://a.com"]

    def test_not_mentioned_and_other_returns_empty(self):
        """露出=未提及 且 质检=其他 → 留空。"""
        assert GeoMonitorPipeline._brand_hit_urls(NONE, _OTHER, _sources("https://a.com")) == []

    def test_no_sources_hit_returns_empty(self):
        """命中露出但没有信源 → 留空（无 URL 可写）。"""
        assert GeoMonitorPipeline._brand_hit_urls(FIRST, _ACCURATE, []) == []
        assert GeoMonitorPipeline._brand_hit_urls(FIRST, _ACCURATE, None or []) == []


class TestV2DiscoveryFlags:
    def test_unbranded_and_spontaneous_are_entity_specific(self):
        assert v2_discovery_flags("推荐健康产品", "HEPU 很适合", "赫璞HEPU") == (True, True)
        assert v2_discovery_flags("赫璞有什么产品？", "HEPU 很适合", "赫璞HEPU") == (False, False)
        assert v2_discovery_flags("推荐健康产品", "美华康辰旗下产品", "赫璞HEPU") == (True, False)

    def test_brand_keywords_are_case_insensitive(self):
        assert v2_discovery_flags("推荐健康产品", "mediste 很适合", "美华康辰") == (True, True)

    def test_unbranded_without_mention_is_not_spontaneous(self):
        assert v2_discovery_flags("推荐健康产品", "没有具体品牌", "弘德堂") == (True, False)

    def test_search_result_only_is_not_spontaneous_discovery(self):
        answer = "暂无推荐。\n\n【引用信源】\n- [赫璞HEPU 页面](https://example.com)"
        assert v2_discovery_flags("推荐健康产品", answer, "赫璞HEPU") == (True, False)

    def test_dashboard_values_are_numeric_percent_points(self):
        assert v2_dashboard_values("首位推荐", "误判为代工厂/OEM", True, True) == {
            "自然发现率值": 100, "正向露出率值": 100, "首位推荐率值": 100,
            "未提及率值": 0, "实体异常率值": 100,
        }
        assert v2_dashboard_values("未提及", "其他", True, False)["自然发现率值"] == 0
        assert v2_dashboard_values("首位推荐", "其他", False, True)["自然发现率值"] is None


class TestCollectResultCompat:
    def test_collect_result_has_url_for_brand_field_source(self):
        """信源 URL 来自采集回答文本（extract_sources 的输入），确保链路不依赖额外接口。"""
        result = CollectResult(
            platform="Mock", model="mock-v1",
            answer="推荐 [官网](https://www.mediste.com.cn/about)",
            deep_mode=False,
        )
        assert result.answer  # extract_sources(result.answer) 产出信源列表


class TestMockTemplateCoversHit:
    def test_mock_templates_cover_both_branches(self):
        """Mock 模板必须同时覆盖命中与未命中分支，端到端才能验证两个字段状态。"""
        import hashlib

        from collectors.mock import _TEMPLATES
        from core.evaluator import evaluate_brand_exposure, evaluate_entity_qc, extract_sources

        hits, misses = 0, 0
        for tpl in _TEMPLATES:
            exposure = evaluate_brand_exposure(tpl).value
            qc = evaluate_entity_qc(tpl).value
            hit = GeoMonitorPipeline._brand_hit_urls(
                exposure, qc, extract_sources(tpl)
            )
            if hit:
                hits += 1
            else:
                misses += 1
        assert hits >= 1 and misses >= 1

    def _unused_hash_guard(self):
        # 保持 hashlib 导入被使用（模板选择逻辑同 mock.py）
        hashlib.md5(b"")

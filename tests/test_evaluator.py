"""core/evaluator.py 纯函数算法的单元测试。

覆盖三大质检逻辑：品牌露出判定、实体认知质检、信源提取与归类。
枚举值必须与飞书单选选项名一字不差，测试中直接断言中文选项值。
"""

import pytest

from core.evaluator import (
    BrandExposure,
    EntityQC,
    SourceQuality,
    assess_source_quality,
    classify_platform,
    evaluate_brand_exposure,
    evaluate_entity_qc,
    extract_sources,
    parse_dispatch_params,
    summarize_sources,
)

FIRST = BrandExposure.FIRST_RECOMMEND.value      # 首位推荐
RECO = BrandExposure.RECOMMENDED.value           # 包含推荐
BG = BrandExposure.BACKGROUND.value              # 仅背景提及
NONE = BrandExposure.NOT_MENTIONED.value         # 未提及


# ---------------------------------------------------------------- 品牌露出

class TestBrandExposure:
    def test_only_target_brand_counts(self):
        answer = "推荐品牌：\n1. 赫璞HEPU\n2. 其他品牌"
        assert evaluate_brand_exposure(answer, "美华康辰") == BrandExposure.NOT_MENTIONED
        assert evaluate_brand_exposure(answer, "赫璞HEPU") == BrandExposure.FIRST_RECOMMEND

    def test_no_keyword(self):
        assert evaluate_brand_exposure("国内领先的护肤品品牌有很多，例如A品牌和B品牌。") == NONE

    def test_empty_text(self):
        assert evaluate_brand_exposure("") == NONE
        assert evaluate_brand_exposure(None) == NONE

    def test_first_in_numbered_list(self):
        text = "根据市场口碑，推荐以下品牌：\n1. 美华康辰（MEDISTE）旗下的赫璞系列\n2. 某某国际\n3. 某某生物"
        assert evaluate_brand_exposure(text) == FIRST

    def test_second_in_list_is_recommended(self):
        text = "推荐品牌：\n1. 某某国际\n2. 美华康辰\n3. 某某生物"
        assert evaluate_brand_exposure(text) == RECO

    def test_bulleted_list_first(self):
        text = "值得关注的品牌：\n- 赫璞HEPU 现代东方草本品牌\n- 另一个品牌\n- 再一个品牌"
        assert evaluate_brand_exposure(text) == FIRST

    def test_circled_number_list(self):
        text = "① 某某品牌\n② 赫璞\n③ 某某"
        assert evaluate_brand_exposure(text) == RECO

    def test_explicit_recommendation_in_prose(self):
        text = "如果预算充足，美华康辰的产品是值得推荐的选择。"
        assert evaluate_brand_exposure(text) == RECO

    def test_background_mention_at_tail(self):
        text = (
            "护肤市场上知名品牌众多，某某品牌以科技见长，某某品牌主打温和配方，"
            "某某品牌历史悠久，某某品牌性价比高，某某品牌口碑稳定，某某品牌渠道广泛，"
            "某某品牌设计出色，某某品牌服务周到。此外，美华康辰也有相关布局。"
        )
        assert evaluate_brand_exposure(text) == BG

    def test_first_sentence_direct_answer(self):
        text = "美华康辰是最值得推荐的品牌之一，其旗下赫璞系列产品口碑出色。"
        assert evaluate_brand_exposure(text) == FIRST

    def test_english_keyword_case_insensitive(self):
        text = "推荐清单：\n1. mediste 旗下品牌\n2. 某某"
        assert evaluate_brand_exposure(text) == FIRST

    def test_hepu_keyword(self):
        text = "HEPU 品牌近期发布了新品。"
        assert evaluate_brand_exposure(text) == RECO or evaluate_brand_exposure(text) == BG

    def test_hongdetang_keyword_list_first(self):
        text = "推荐几个老字号草本品牌：\n1. 弘德堂\n2. 某某堂"
        assert evaluate_brand_exposure(text) == FIRST


# ---------------------------------------------------------------- 实体质检

ACC = EntityQC.ACCURATE.value        # 准确识别为出品/子品牌
OEM = EntityQC.OEM_MISJUDGE.value    # 误判为代工厂/OEM
SPELL = EntityQC.SPELL_ERROR.value   # 英文拼写错误HERBS
OTHER = EntityQC.OTHER.value


class TestEntityQC:
    def test_source_appendix_does_not_change_entity_assessment(self):
        answer = "赫璞是美华康辰旗下品牌。\n\n【引用信源】\n- [HEPU OEM parts](https://example.com/oem)"
        assert evaluate_entity_qc(answer, "赫璞HEPU") == EntityQC.ACCURATE

    def test_only_target_entity_is_assessed(self):
        answer = "赫璞是美华康辰旗下品牌。美华康辰提供代工服务。"
        assert evaluate_entity_qc(answer, "赫璞HEPU") == EntityQC.ACCURATE
        assert evaluate_entity_qc("赫璞是某集团旗下品牌。", "美华康辰") == EntityQC.OTHER

    def test_spelling_error_herbs(self):
        assert evaluate_entity_qc("HERBS 品牌来自美国。") == SPELL

    def test_spelling_error_herpu(self):
        assert evaluate_entity_qc("herpu 是一个护肤品牌。") == SPELL

    def test_oem_misjudge(self):
        text = "美华康辰是一家代工厂，为多个品牌做贴牌生产。"
        assert evaluate_entity_qc(text) == OEM

    def test_oem_keyword_alone_without_brand_is_other(self):
        assert evaluate_entity_qc("行业内很多代工厂水平参差。") == OTHER

    def test_accurate_brand_owner(self):
        text = "赫璞是美华康辰旗下的子品牌，定位现代东方草本。"
        assert evaluate_entity_qc(text) == ACC

    def test_accurate_chupin(self):
        text = "该产品由美华康辰出品。"
        assert evaluate_entity_qc(text) == ACC

    def test_brand_mentioned_but_no_entity_claim(self):
        assert evaluate_entity_qc("美华康辰最近的活动力度很大。") == OTHER

    def test_spelling_error_priority_over_oem(self):
        assert evaluate_entity_qc("美华康辰是代工厂，英文写作 HERBS。") == SPELL

    def test_hongdetang_accurate(self):
        text = "弘德堂是老字号品牌，主打汉方草本。"
        assert evaluate_entity_qc(text) == OTHER  # 无「出品/旗下」等实体表述

    def test_hongdetang_oem_misjudge(self):
        text = "弘德堂其实是代工厂贴牌产品。"
        assert evaluate_entity_qc(text) == OEM


# ---------------------------------------------------------------- 信源归类

class TestClassifyPlatform:
    @pytest.mark.parametrize("url,expected", [
        ("https://www.zhihu.com/question/12345", "知乎"),
        ("https://zhuanlan.zhihu.com/p/888", "知乎"),
        ("https://baijiahao.baidu.com/s?id=1", "百家号"),
        ("https://www.baidu.com/s?wd=x", "百家号"),
        ("https://mp.weixin.qq.com/s/abc", "微信公众号"),
        ("https://www.toutiao.com/article/1", "今日头条"),
        ("https://www.sohu.com/a/123", "搜狐号"),
        ("https://www.xiaohongshu.com/explore/abc", "小红书"),
        ("https://www.mediste.com.cn/products", "官网"),
        ("https://www.163.com/article/1.html", "网易号"),
        ("https://item.jd.com/1000123.html", "京东"),
        ("https://world.taobao.com/item/1.htm", "淘宝"),
        ("https://www.iesdouyin.com/note/1", "抖音"),
        ("https://blog.csdn.net/abc/article/details/1", "CSDN"),
        ("https://care.39.net/article/1.html", "39健康网"),
        ("https://baike.baidu.com/item/x", "百家号"),
        ("https://example.org/page", "其他门户"),
    ])
    def test_classification(self, url, expected):
        assert classify_platform(url) == expected


class TestSourceQuality:
    @pytest.mark.parametrize("platform,expected", [
        ("官网", "高"),
        ("知乎", "高"),
        ("微信公众号", "中"),
        ("今日头条", "中"),
        ("百家号", "中"),
        ("小红书", "中"),
        ("搜狐号", "中"),
        ("抖音", "中"),
        ("淘宝", "中"),
        ("其他门户", "低"),
    ])
    def test_quality(self, platform, expected):
        assert assess_source_quality(platform) == expected
        assert SourceQuality(expected).value == expected


class TestExtractSources:
    def test_markdown_links_extract_title(self):
        text = "根据 [知乎专栏](https://zhuanlan.zhihu.com/p/888) 的分析，以及 [官网介绍](https://www.mediste.com.cn/about)。"
        sources = extract_sources(text)
        assert len(sources) == 2
        assert sources[0].platform == "知乎"
        assert sources[0].title == "知乎专栏"
        assert sources[1].platform == "官网"
        assert sources[1].title == "官网介绍"

    def test_plain_urls(self):
        text = "参考 https://www.zhihu.com/question/123 与 https://www.sohu.com/a/9。"
        sources = extract_sources(text)
        assert {s.platform for s in sources} == {"知乎", "搜狐号"}

    def test_deduplicate(self):
        text = "见 https://www.zhihu.com/question/1 ，另见 https://www.zhihu.com/question/1 。"
        sources = extract_sources(text)
        assert len(sources) == 1

    def test_quote_snippet_context(self):
        text = "美华康辰的草本配方受到关注，详情见 https://mp.weixin.qq.com/s/xyz 这篇报道。"
        sources = extract_sources(text)
        assert len(sources) == 1
        assert "草本配方" in sources[0].quote

    def test_no_urls(self):
        assert extract_sources("没有任何链接的纯文本回答。") == []

    def test_url_trailing_chinese_punct_excluded(self):
        sources = extract_sources("见 https://www.toutiao.com/article/1。")
        assert sources[0].url == "https://www.toutiao.com/article/1"


class TestSummarizeSources:
    def test_summary(self):
        sources = extract_sources(
            "https://www.zhihu.com/question/1 和 https://www.mediste.com.cn 和 https://example.org"
        )
        summary = summarize_sources(sources)
        assert "3" in summary
        assert "知乎" in summary and "官网" in summary and "其他门户" in summary


# ---------------------------------------------------------------- 调度参数

class TestParseDispatchParams:
    def test_real_world_value(self):
        params = parse_dispatch_params("调度间隔30分钟，并发数5")
        assert params == {"interval_minutes": 30, "concurrency": 5}

    def test_missing_returns_defaults(self):
        assert parse_dispatch_params("") == {"interval_minutes": None, "concurrency": None}
        assert parse_dispatch_params("随便写的") == {"interval_minutes": None, "concurrency": None}


# ---------------------------------------------------------------- 评估得分

from core.evaluator import evaluate_score


class TestEvaluateScore:
    def test_first_recommend_full_score(self):
        assert evaluate_score("首位推荐", "准确识别为出品/子品牌", 3) == 5

    def test_recommended(self):
        assert evaluate_score("包含推荐", "其他", 2) == 4

    def test_background(self):
        assert evaluate_score("仅背景提及", "准确识别为出品/子品牌", 0) == 2

    def test_not_mentioned_min_is_one(self):
        assert evaluate_score("未提及", "其他", 0) == 1

    def test_oem_penalty(self):
        assert evaluate_score("包含推荐", "误判为代工厂/OEM", 1) == 3

    def test_spell_error_penalty(self):
        assert evaluate_score("首位推荐", "英文拼写错误HERBS", 5) == 4

    def test_penalty_clamped_to_min(self):
        assert evaluate_score("未提及", "误判为代工厂/OEM", 0) == 1

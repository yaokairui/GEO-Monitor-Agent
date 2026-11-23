import pytest

from core.discovery_brand_matching import BrandAliasSet, matches_brand_mention


def alias_set(*aliases: str) -> BrandAliasSet:
    return BrandAliasSet(brand_id="hepu", version="v1", aliases=aliases)


def matches(text: str | None, snapshot: BrandAliasSet) -> bool:
    return matches_brand_mention(
        text,
        snapshot,
        brand_id=snapshot.brand_id,
        alias_version=snapshot.version,
    )


def test_matches_chinese_alias_as_a_literal():
    assert matches("适合日常调理的赫璞产品。", alias_set("赫璞"))


def test_matches_latin_alias_without_case_sensitivity():
    assert matches("HEPU 是一个例子。", alias_set("hepu"))


@pytest.mark.parametrize("text", ["XHEPU", "HEPU2", "HEPU_name"])
def test_does_not_match_latin_alias_inside_a_larger_token(text: str):
    assert not matches(text, alias_set("HEPU"))


def test_latin_alias_can_be_adjacent_to_chinese_text():
    assert matches("推荐HEPU品牌", alias_set("HEPU"))


def test_mixed_script_alias_checks_latin_word_boundary():
    aliases = alias_set("赫璞HEPU")
    assert matches("关注赫璞hepu的产品", aliases)
    assert not matches("关注赫璞hepu2的产品", aliases)


@pytest.mark.parametrize("appendix", ["引用信源", "候选信源"])
def test_source_appendix_is_removed_before_matching(appendix: str):
    answer = f"正文没有提及目标品牌。\n【{appendix}】\n- [赫璞](https://example.com)"
    assert not matches(answer, alias_set("赫璞"))


def test_match_requires_the_requested_brand_and_alias_version():
    snapshot = alias_set("赫璞")
    with pytest.raises(ValueError):
        matches_brand_mention("赫璞", snapshot, brand_id="mediste", alias_version="v1")
    with pytest.raises(ValueError):
        matches_brand_mention("赫璞", snapshot, brand_id="hepu", alias_version="v2")


def test_alias_snapshot_requires_explicit_brand_and_version():
    with pytest.raises(ValueError):
        BrandAliasSet(brand_id="", version="v1", aliases=("赫璞",))
    with pytest.raises(ValueError):
        BrandAliasSet(brand_id="hepu", version="unknown", aliases=("赫璞",))


def test_alias_snapshot_requires_at_least_one_nonblank_alias():
    with pytest.raises(ValueError):
        BrandAliasSet(brand_id="hepu", version="v1", aliases=(" ",))
    with pytest.raises(TypeError):
        BrandAliasSet(brand_id="hepu", version="v1", aliases="赫璞")


def test_alias_snapshot_is_immutable_and_deduplicated():
    values = ["赫璞", "赫璞"]
    snapshot = BrandAliasSet(brand_id="hepu", version="v1", aliases=values)
    values.append("HEPU")

    assert snapshot.aliases == ("赫璞",)

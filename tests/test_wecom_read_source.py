"""企微读取源：CellValue 解析 + filter_spec 下推 + 读源路由。

这三处是最容易静默出错的地方，必须钉死：
1. 企微布尔是 "0"/"1" 文本，bool("0") 为 True 会让停用记录被误当成启用；
2. 多选选项文本可能带前导空格，平台匹配会漏掉除第一项外的全部选项；
3. 读源缺失 sheet_id 映射时必须抛错，不能静默走飞书造成双源不一致。
"""
from __future__ import annotations

import pytest

from core.cellvalue import cell_bool, cell_number, cell_text, cell_text_list
from core.wecom_client import WecomSheetReader
from core.backend import BackendFacade


# ---------------------------------------------------------------- 取值归一化


@pytest.mark.parametrize("raw,expected", [
    ("abc", "abc"),
    ("  abc  ", "abc"),
    ([{"type": "text", "text": "abc"}], "abc"),
    ([{"type": "text", "text": "  豆包  "}], "豆包"),
    ({"text": "abc", "link": "http://x"}, "abc"),
    (None, ""),
    ([], ""),
    (123, "123"),
])
def test_cell_text_unwraps_both_backends(raw, expected):
    assert cell_text(raw) == expected


@pytest.mark.parametrize("raw,expected", [
    ("0", False), ("1", True),
    ([{"type": "text", "text": "0"}], False),
    ([{"type": "text", "text": "1"}], True),
    (False, False), (True, True),
    (None, False), ("", False),
])
def test_cell_bool_rejects_string_zero(raw, expected):
    """bool("0") 为 True，是本迁移最容易踩的坑。"""
    assert cell_bool(raw) is expected


def test_cell_text_list_strips_multi_select():
    assert cell_text_list(["DeepSeek", " 豆包", " Kimi"]) == ["DeepSeek", "豆包", "Kimi"]


def test_cell_number_handles_wrapped_and_string():
    assert cell_number([{"type": "number", "number": 8}]) == 8
    assert cell_number("8") == 8
    assert cell_number(None) is None


# ---------------------------------------------------------------- filter_spec


def test_prompt_filter_always_pins_enabled_and_platform_uses_contains():
    fs = WecomSheetReader.prompt_filter("启用状态", "品牌标识", "适用场景",
                                        "目标测试平台", brand="美华康辰", platform="豆包")
    assert fs["conjunction"] == "and"
    ops = {c["field_title"]: c["operator"] for c in fs["conditions"]}
    assert ops == {"启用状态": "is", "品牌标识": "is", "目标测试平台": "contains"}


def test_prompt_filter_omits_empty_conditions():
    fs = WecomSheetReader.prompt_filter("启用状态", "品牌标识", "适用场景", "目标测试平台")
    assert len(fs["conditions"]) == 1          # 只有启用状态
    assert WecomSheetReader.filter_spec([]) is None   # 空 filter_spec 后端会判非法


# ---------------------------------------------------------------- 记录归一化


def test_normalize_matches_feishu_shape():
    raw = {"record_id": "r1", "values": {"用户问题": [{"type": "text", "text": "q"}]}}
    assert WecomSheetReader._normalize(raw) == {
        "record_id": "r1", "fields": {"用户问题": [{"type": "text", "text": "q"}]},
    }


@pytest.mark.parametrize("body,expected", [
    ({"data": {"records": [{"record_id": "a"}]}}, 1),
    ({"records": [{"record_id": "a"}]}, 1),
    ({"data": {"has_more": True, "records": []}}, 0),
])
def test_records_of_tolerates_container_variants(body, expected):
    assert len(WecomSheetReader._records_of(body)) == expected


# ---------------------------------------------------------------- 读源路由


class _FakeFeishu:
    def __init__(self):
        self.calls = 0

    def list_records(self, table):
        self.calls += 1
        return iter([{"record_id": "rec1", "fields": {"用户问题": "飞书问题"}}])


class _FakeReader:
    def __init__(self, sheet_by_role=None):
        self.sheet_by_role = sheet_by_role or {}
        self.seen = []

    def is_configured(self):
        return True

    def list_records(self, sheet_id, filter_spec=None):
        self.seen.append((sheet_id, filter_spec))
        return iter([{"record_id": "rw1", "fields": {"用户问题": [{"type": "text", "text": "企微问题"}]}}])

    @staticmethod
    def prompt_filter(**kwargs):
        # 委托给真实实现，保证测的是生产逻辑而不是替身
        return WecomSheetReader.prompt_filter(**kwargs)


def _facade(reader=None, read_source="feishu", sheet_by_table=None):
    return BackendFacade(
        feishu=_FakeFeishu(), wecom=None, backends={"feishu"},
        reader=reader, read_source=read_source, sheet_by_table=sheet_by_table,
    )


def test_default_read_source_is_feishu():
    fb = _facade(reader=_FakeReader())
    assert not fb.use_wecom_read
    assert list(fb.list_records("tbl"))[0]["record_id"] == "rec1"


def test_wecom_source_passes_filter_down():
    reader = _FakeReader()
    fb = _facade(reader=reader, read_source="wecom", sheet_by_table={"tbl": "fW9yzU"})
    rows = list(fb.list_records("tbl", filter_spec={"conjunction": "and", "conditions": []}))
    assert rows[0]["record_id"] == "rw1"
    # 空 conditions 不能下发（后端会判非法 filter_spec）
    assert reader.seen[0] == ("fW9yzU", None)


def test_wecom_source_without_sheet_mapping_raises():
    fb = _facade(reader=_FakeReader(), read_source="wecom", sheet_by_table={})
    with pytest.raises(RuntimeError, match="sheet_id"):
        list(fb.list_records("tbl"))


def test_server_filter_only_for_wecom():
    assert _facade().supports_server_filter is False
    assert _facade(reader=_FakeReader(), read_source="wecom",
                   sheet_by_table={"tbl": "s"}).supports_server_filter is True


# ---------------------------------------------------------------- 端到端：真实 pipeline 解析企微返回值


def _v2_pipeline(client):
    """构造一个用 V2 字段名契约的 pipeline（与 --v2 运行一致）。"""
    from types import SimpleNamespace

    from core.pipeline import GeoMonitorPipeline
    from core.schema import PromptFields, TableSchema

    schema = TableSchema(prompt=PromptFields(code="问题编号", prompt="用户问题"),
                         table_prompt="tbl")
    p = object.__new__(GeoMonitorPipeline)
    p.schema = schema
    p.f = schema.prompt
    p.settings = SimpleNamespace(feishu_prompt_table_id="tbl")
    p.client = client
    return p


def _wecom_row(code, question, brand, scene, enabled, platforms):
    """企微 get_records 的真实返回形态：值统一包成 CellValue。"""
    return {
        "record_id": f"rw{code}",
        "fields": {
            "问题编号": [{"type": "text", "text": code}],
            "用户问题": [{"type": "text", "text": question}],
            "品牌标识": [{"type": "text", "text": brand}],
            "适用场景": [{"type": "text", "text": scene}],
            "目标测试平台": [{"type": "text", "text": p} for p in platforms],
            "启用状态": [{"type": "text", "text": enabled}],
            "开启深度思考": [{"type": "text", "text": "1"}],
            "开启联网搜索": [{"type": "text", "text": "1"}],
            "企业": [{"type": "text", "text": "ENT-0001"}],
        },
    }


class _RowsReader(_FakeReader):
    def __init__(self, rows):
        super().__init__()
        self.rows = rows

    def list_records(self, sheet_id, filter_spec=None):
        self.seen.append((sheet_id, filter_spec))
        return iter(self.rows)


def test_pipeline_parses_wecom_cellvalues():
    reader = _RowsReader([
        _wecom_row("Q-0031", "启用问题", "美华康辰", "品牌认知", "1", ["DeepSeek", " 豆包"]),
        _wecom_row("Q-0035", "停用问题", "美华康辰", "品牌认知", "0", ["DeepSeek"]),
    ])
    fb = _facade(reader=reader, read_source="wecom", sheet_by_table={"tbl": "fW9yzU"})
    prompts = _v2_pipeline(fb).fetch_prompts()

    # "0" 不能被 bool() 误判为启用；" 豆包" 的前导空格必须被 strip 掉
    assert [p.code for p in prompts] == ["Q-0031"]
    assert prompts[0].enabled is True
    assert prompts[0].platforms == ["DeepSeek", "豆包"]
    assert prompts[0].entity_ids == ["ENT-0001"]


def test_pipeline_platform_filter_matches_after_strip():
    reader = _RowsReader([_wecom_row("Q-0031", "q", "美华康辰", "品牌认知", "1",
                                     ["DeepSeek", " 豆包"])])
    fb = _facade(reader=reader, read_source="wecom", sheet_by_table={"tbl": "fW9yzU"})
    assert [p.code for p in _v2_pipeline(fb).fetch_prompts(platform="豆包")] == ["Q-0031"]
    assert _v2_pipeline(fb).fetch_prompts(platform="Kimi") == []


def test_server_filter_is_built_from_schema_fields():
    fb = _facade(reader=_FakeReader(), read_source="wecom", sheet_by_table={"tbl": "s"})
    fs = fb.prompt_filter_spec(_v2_pipeline(fb).f, brand="美华康辰", scene="品牌认知")
    assert {c["field_title"] for c in fs["conditions"]} == {"启用状态", "品牌标识", "适用场景"}

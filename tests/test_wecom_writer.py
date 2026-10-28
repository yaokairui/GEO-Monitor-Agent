"""企微官方 API 写入层测试：不触网，钉住「CellValue 格式」这组踩过坑的约定。

背景：add_records 对格式错误的取值**不报错**，只把单元格留空
（errcode 仍是 0）。所以这些用例断言的是「发出去的 payload 长什么样」，
而不是「接口返回成功」。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.wecom_client import (  # noqa: E402
    SeqAllocator,
    WecomSheetError,
    WecomSheetWriter,
    WecomTokenManager,
)

RECORD_SHEET = "sht_record"
SOURCE_SHEET = "sht_source"

RECORD_FIELDS = [
    {"field_id": "f1", "field_title": "监测编号", "field_type": "FIELD_TYPE_TEXT"},
    {"field_id": "f2", "field_title": "AI回答内容", "field_type": "FIELD_TYPE_TEXT"},
    {"field_id": "f3", "field_title": "监测时间", "field_type": "FIELD_TYPE_DATE_TIME"},
    {"field_id": "f4", "field_title": "评估得分", "field_type": "FIELD_TYPE_NUMBER"},
    {"field_id": "f5", "field_title": "AI平台", "field_type": "FIELD_TYPE_SINGLE_SELECT",
     "property_single_select": {"options": [{"id": "o1", "text": "DeepSeek"}]}},
    {"field_id": "f6", "field_title": "无品牌问题", "field_type": "FIELD_TYPE_SINGLE_SELECT",
     "property_single_select": {"options": [{"id": "o0", "text": "0"}, {"id": "o1", "text": "1"}]}},
    {"field_id": "f7", "field_title": "写入状态", "field_type": "FIELD_TYPE_SINGLE_SELECT",
     "property_single_select": {"options": [{"id": "w1", "text": "完整"}, {"id": "w2", "text": "部分"}]}},
    {"field_id": "f8", "field_title": "命中品牌信源网址", "field_type": "FIELD_TYPE_TEXT"},
    {"field_id": "f9", "field_title": "关联用户", "field_type": "FIELD_TYPE_USER"},
]

SOURCE_FIELDS = [
    {"field_id": "s1", "field_title": "明细编号", "field_type": "FIELD_TYPE_TEXT"},
    {"field_id": "s2", "field_title": "AI GEO监测", "field_type": "FIELD_TYPE_TEXT"},
    {"field_id": "s3", "field_title": "信源平台名称", "field_type": "FIELD_TYPE_SINGLE_SELECT",
     "property_single_select": {"options": [{"id": "p1", "text": "淘宝"}]}},
    {"field_id": "s4", "field_title": "引用内容", "field_type": "FIELD_TYPE_TEXT"},
]


class FakeTokens:
    def is_configured(self) -> bool:
        return True

    def get(self) -> str:
        return "tok"

    def invalidate(self) -> None:
        pass


class FakeWriter(WecomSheetWriter):
    """拦掉网络，只记录 payload。"""

    def __init__(self, **kwargs):
        super().__init__(
            tokens=FakeTokens(),
            docid="doc",
            sheet_by_role={"RECORD": RECORD_SHEET, "SOURCE": SOURCE_SHEET},
            **kwargs,
        )
        self.calls: list[tuple[str, dict]] = []
        self._fields[RECORD_SHEET] = {f["field_title"]: f for f in RECORD_FIELDS}
        self._fields[SOURCE_SHEET] = {f["field_title"]: f for f in SOURCE_FIELDS}

    def _post(self, url, payload, _retried_token=False):  # type: ignore[override]
        self.calls.append((url.rsplit("/", 1)[-1], payload))
        if url.endswith("add_records"):
            n = len(payload.get("records") or [])
            return {"errcode": 0, "records": [{"record_id": f"r{i}"} for i in range(n)]}
        return {"errcode": 0}

    def _call(self, name: str) -> dict:
        for op, payload in self.calls:
            if op == name:
                return payload
        raise AssertionError(f"没有调用 {name}，实际调用: {[c[0] for c in self.calls]}")


@pytest.fixture()
def seq(tmp_path: Path) -> SeqAllocator:
    return SeqAllocator(tmp_path / "seq.json", start_monitor=100, start_source=200)


def test_text_field_wraps_cell_text_value(seq):
    w = FakeWriter(seq=seq)
    w.create_record("t", {"AI回答内容": "纯字符串会被静默丢掉"})
    values = w._call("add_records")["records"][0]["values"]
    assert values["AI回答内容"] == [{"type": "text", "text": "纯字符串会被静默丢掉"}]


def test_date_field_becomes_ms_string(seq):
    w = FakeWriter(seq=seq)
    ms = 1792660119845
    w.create_record("t", {"监测时间": ms})
    values = w._call("add_records")["records"][0]["values"]
    assert values["监测时间"] == str(ms)


def test_bool_goes_to_numeric_option_not_new_option(seq):
    """bool 直接写会被后端当成新选项 "True"/"False" 自动创建。"""
    w = FakeWriter(seq=seq)
    w.create_record("t", {"无品牌问题": True})
    values = w._call("add_records")["records"][0]["values"]
    assert values["无品牌问题"] == [{"id": "o1", "text": "1"}]


def test_known_option_uses_option_id(seq):
    w = FakeWriter(seq=seq)
    w.create_record("t", {"AI平台": "DeepSeek"})
    values = w._call("add_records")["records"][0]["values"]
    assert values["AI平台"] == [{"id": "o1", "text": "DeepSeek"}]


def test_unknown_option_falls_back_to_text_without_id(seq):
    w = FakeWriter(seq=seq)
    w.create_record("t", {"AI平台": "某个新平台"})
    values = w._call("add_records")["records"][0]["values"]
    assert values["AI平台"] == [{"text": "某个新平台"}]


def test_strict_options_raises(seq):
    w = FakeWriter(seq=seq, strict_options=True)
    with pytest.raises(WecomSheetError):
        w.create_record("t", {"AI平台": "某个新平台"})


def test_number_and_urlish_text(seq):
    w = FakeWriter(seq=seq)
    w.create_record("t", {
        "评估得分": 3,
        "命中品牌信源网址": [{"text": "https://a.example", "link": "https://a.example"}],
    })
    values = w._call("add_records")["records"][0]["values"]
    assert values["评估得分"] == 3.0
    assert values["命中品牌信源网址"] == [{"type": "text", "text": "https://a.example"}]


def test_unknown_field_is_skipped(seq):
    w = FakeWriter(seq=seq)
    w.create_record("t", {"不存在的字段": "x", "AI回答内容": "y"})
    values = w._call("add_records")["records"][0]["values"]
    assert "不存在的字段" not in values


def test_unsupported_type_is_skipped(seq):
    """成员字段目前写不进去，跳过即可，不能让整批失败。"""
    w = FakeWriter(seq=seq)
    w.create_record("t", {"关联用户": "张三", "AI回答内容": "y"})
    values = w._call("add_records")["records"][0]["values"]
    assert "关联用户" not in values


def test_create_record_returns_business_code_and_keeps_record_id(seq):
    w = FakeWriter(seq=seq)
    code = w.create_record("t", {"AI回答内容": "x"})
    assert code == "GEO-0101"          # seq 从 100 起，先自增再返回
    values = w._call("add_records")["records"][0]["values"]
    assert values["监测编号"] == [{"type": "text", "text": code}]
    assert w._record_by_code[code] == "r0"


def test_update_record_resolves_business_code(seq):
    w = FakeWriter(seq=seq)
    code = w.create_record("t", {"AI回答内容": "x"})
    w.update_record("t", code, {"写入状态": "部分"})
    payload = w._call("update_records")
    assert payload["records"][0]["record_id"] == "r0"
    assert payload["records"][0]["values"]["写入状态"] == [{"id": "w2", "text": "部分"}]


def test_update_record_unknown_handle_is_ignored(seq):
    w = FakeWriter(seq=seq)
    w.update_record("t", "", {"写入状态": "部分"})
    assert all(op != "update_records" for op, _ in w.calls)


def test_batch_create_records_numbers_sources(seq):
    w = FakeWriter(seq=seq)
    ids = w.batch_create_records("t", [
        {"AI GEO监测": "GEO-0101", "引用内容": "a"},
        {"AI GEO监测": "GEO-0101", "引用内容": "b"},
    ])
    assert ids == ["SRC-0201", "SRC-0202"]
    records = w._call("add_records")["records"]
    assert [r["values"]["明细编号"][0]["text"] for r in records] == ids


def test_dry_run_does_not_post(seq):
    w = FakeWriter(seq=seq, dry_run=True)
    code = w.create_record("t", {"AI回答内容": "x"})
    assert code.startswith("GEO-")
    assert w.calls == []


def test_workbench_retry_finds_exact_record_and_existing_source_codes(seq):
    w = FakeWriter(seq=seq)
    def get_records(url, payload, _retried_token=False):
        if payload['sheet_id'] == RECORD_SHEET:
            return {'records': [{'record_id': 'remote-1', 'values': {'监测编号': [{'type': 'text', 'text': 'GEO-keep'}]}}]}
        return {'records': [{'record_id': 'source-1', 'values': {'明细编号': [{'type': 'text', 'text': 'SRC-keep'}]}}]}
    w._post = get_records
    assert w.find_record_id('GEO-keep') == 'remote-1'
    assert w.find_record_id('GEO-other') == ''
    assert w.find_source_codes(['SRC-keep', 'SRC-missing']) == {'SRC-keep'}

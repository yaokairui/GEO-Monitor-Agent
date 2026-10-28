"""看板企微数据源适配测试：钉住 CellValue → 飞书同形的归一规则。

这里的每一条都对应过一个真实故障：关联值形状不对会静默变成「监测数 0」，
布尔值不转换会让 33 条词条全算成「已启用」。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from core.base_v2_migration import extract_relation_ids  # noqa: E402
from dashboard import build_v2_dataset, load_from_wecom, v2_metrics  # noqa: E402


def _text(value: str) -> list[dict]:
    return [{"type": "text", "text": value}]


def _rel_value(option_id: str, text: str) -> list[dict]:
    return [{"id": option_id, "text": text}]


class FakeReader:
    """按子表返回预置记录；sheet_id 直接当表名用。"""

    def __init__(self, records: dict[str, list[dict]]):
        self.records = records

    def list_records(self, sheet_id: str):
        yield from self.records.get(sheet_id, [])


CFG = {"sheet_by_title": {
    "企业知识库": "ent", "用户问题库": "prompt",
    "AI GEO监测库": "record", "AI GEO监测信源明细": "source",
}}


def make_reader() -> FakeReader:
    return FakeReader({
        "ent": [
            {"record_id": "E1", "fields": {"实体编号": _text("ENT-0001"), "标准名称": _text("美华康辰")}},
            {"record_id": "E2", "fields": {"实体编号": _text("ENT-0002"), "标准名称": _text("赫璞HEPU")}},
        ],
        "prompt": [
            {"record_id": "Q1", "fields": {
                "问题编号": _text("Q-0001"), "用户问题": _text("问题一"),
                "品牌标识": _rel_value("b1", "美华康辰"),
                "目标测试平台": _rel_value("p1", "DeepSeek") + _rel_value("p2", "豆包"),
                "启用状态": _rel_value("s1", "1"),
                "企业": _rel_value("e1", "ENT-0001"),
            }},
            {"record_id": "Q2", "fields": {
                "问题编号": _text("Q-0002"), "用户问题": _text("问题二"),
                "品牌标识": _rel_value("b2", "赫璞HEPU"),
                "目标测试平台": _rel_value("p1", "DeepSeek"),
                "启用状态": _rel_value("s0", "0"),
                "企业": _rel_value("e2", "ENT-0002"),
            }},
        ],
        "record": [
            {"record_id": "M1", "fields": {
                "监测编号": _text("GEO-0001"), "监测时间": "1792660119845",
                "AI平台": _rel_value("p1", "DeepSeek"), "AI回答内容": _text("回答"),
                "评估得分": 3, "品牌露出状态": _rel_value("x1", "包含推荐"),
                "实体认知质检": _rel_value("x2", "其他"),
                "用户问题": _rel_value("q1", "Q-0001"), "企业": _rel_value("e1", "ENT-0001"),
            }},
        ],
        "source": [
            {"record_id": "S1", "fields": {
                "AI GEO监测": _text("GEO-0001"), "抓取AI平台": _rel_value("p1", "DeepSeek"),
                "信源平台名称": _rel_value("d1", "知乎"), "信源质量": _rel_value("k1", "高"),
            }},
        ],
    })


def test_relation_fields_are_feishu_shaped():
    """必须是 [{"record_ids": [...]}]，否则 extract_relation_ids 静默返回空。"""
    entities, questions, monitors, sources = load_from_wecom(make_reader(), CFG)
    assert extract_relation_ids(questions[0]["fields"]["企业"]) == {"E1"}
    assert extract_relation_ids(monitors[0]["fields"]["企业"]) == {"E1"}
    assert extract_relation_ids(sources[0]["fields"]["AI GEO监测"]) == {"M1"}


def test_disabled_prompt_is_false_not_truthy_string():
    _, questions, _, _ = load_from_wecom(make_reader(), CFG)
    assert questions[0]["fields"]["启用状态"] is True
    assert questions[1]["fields"]["启用状态"] is False
    assert sum(bool(q["fields"]["启用状态"]) for q in questions) == 1


def test_multi_select_stays_list_and_text_is_flat():
    _, questions, monitors, _ = load_from_wecom(make_reader(), CFG)
    assert questions[0]["fields"]["目标测试平台"] == ["DeepSeek", "豆包"]
    assert questions[0]["fields"]["用户问题"] == "问题一"
    assert monitors[0]["fields"]["监测时间"] == 1792660119845
    assert monitors[0]["fields"]["评估得分"] == 3.0


def test_dataset_resolves_entity_and_platform():
    entities, questions, monitors, sources = load_from_wecom(make_reader(), CFG)
    dataset = build_v2_dataset(entities, questions, monitors, sources)
    assert dataset["monitors"][0]["entity"] == "美华康辰"
    assert dataset["monitors"][0]["question"] == "问题一"
    metrics = v2_metrics(dataset)
    assert metrics["by_entity"]["美华康辰"]["monitors"] == 1
    assert metrics["by_entity"]["赫璞HEPU"]["monitors"] == 0
    assert metrics["source_total"] == 1


def test_missing_sheet_mapping_exits():
    import pytest

    with pytest.raises(SystemExit):
        load_from_wecom(make_reader(), {"sheet_by_title": {}})

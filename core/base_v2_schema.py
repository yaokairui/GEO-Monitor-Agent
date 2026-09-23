"""Base V2 目标 schema 定义。

该模块只描述结构与迁移字段，不执行任何飞书 API 调用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

ENTITY_TYPES = ("企业", "品牌", "产品", "待确认")
KNOWLEDGE_STATES = ("待补全", "草稿", "有效", "停用")


@dataclass(frozen=True)
class FieldSpec:
    type: int
    options: list[str] = field(default_factory=list)
    target_table: Optional[str] = None
    multiple: Optional[bool] = None
    property: dict = field(default_factory=dict)

    def payload(self, name: str, target_table_id: Optional[str] = None, back_field_name: Optional[str] = None) -> dict:
        payload = {"field_name": name, "type": self.type}
        prop = dict(self.property)
        if self.options:
            prop["options"] = [{"name": item} for item in self.options]
        if self.target_table:
            if not target_table_id:
                raise ValueError(f"关联字段 {name} 缺少真实 target table_id")
            prop["table_id"] = target_table_id
            if back_field_name:
                prop["back_field_name"] = back_field_name
            if self.multiple is not None:
                prop["multiple"] = self.multiple
        if prop:
            payload["property"] = prop
        return payload


@dataclass(frozen=True)
class TableSpec:
    fields: dict[str, FieldSpec]
    initial_entities: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class RelationEdge:
    source_table: str
    source_field: str
    target_table: str
    back_field_name: str
    source_multiple: bool
    type: int = 21


def _text() -> FieldSpec:
    return FieldSpec(1)


def _number() -> FieldSpec:
    return FieldSpec(2)


def _select(options: tuple[str, ...]) -> FieldSpec:
    return FieldSpec(3, list(options))


def _multi_select(options: tuple[str, ...]) -> FieldSpec:
    return FieldSpec(4, list(options))


def _date() -> FieldSpec:
    return FieldSpec(5)


def _checkbox() -> FieldSpec:
    return FieldSpec(7)


def _url() -> FieldSpec:
    return FieldSpec(15)


def _link(target: str, multiple: bool) -> FieldSpec:
    return FieldSpec(21, target_table=target, multiple=multiple)


def _formula(expression: str) -> FieldSpec:
    return FieldSpec(20, property={"formula_expression": expression})


def _lookup(target: str, target_field: str) -> FieldSpec:
    return FieldSpec(19, property={"target_table": target, "target_field": target_field})


def _auto_number(prefix: str) -> FieldSpec:
    return FieldSpec(1005, property={"auto_serial": {"type": "custom", "options": [
        {"type": "fixed_text", "value": prefix}, {"type": "system_number", "value": "4"}
    ]}})


BASE_V2_TABLES: dict[str, TableSpec] = {
    "企业知识库": TableSpec(
        fields={
            "实体编号": _auto_number("ENT-"), "实体类型": _select(ENTITY_TYPES),
            "标准名称": _text(), "品牌标识": _select(("美华康辰", "赫璞HEPU", "弘德堂")), "企业简介": _text(),
            "产品与子品牌": _text(), "官网": _url(),
            "知识状态": _select(KNOWLEDGE_STATES), "最后审核时间": _date(), "备注": _text(), "迁移批次": _text(),
            "来源旧记录ID": _text(),
        },
        initial_entities=[
            {"标准名称": name, "实体类型": "待确认", "知识状态": "待补全"}
            for name in ("美华康辰", "赫璞HEPU", "弘德堂")
        ],
    ),
    "用户问题库": TableSpec(fields={
        "问题编号": _auto_number("Q-"), "用户问题": _text(), "维护人": FieldSpec(11), "品牌标识": _select(("美华康辰", "赫璞HEPU", "弘德堂")),
        "适用场景": _select(("品牌认知", "产品信息", "活动促销")), "目标测试平台": _multi_select(("DeepSeek", "豆包", "Kimi", "元宝", "千问", "文心一言", "ChatGPT")),
        "启用状态": _checkbox(), "开启深度思考": _checkbox(), "开启联网搜索": _checkbox(),
        "调度参数": _text(), "旧词库编号": _text(), "来源旧记录ID": _text(), "迁移批次": _text(),
    }),
    "内容库": TableSpec(fields={
        "内容编号": _auto_number("CNT-"), "内容标题": _text(), "内容类型": _select(("文章", "问答", "视频", "商品页", "其他")),
        "内容正文/摘要": _text(), "内容链接": _url(), "内容状态": _select(("草稿", "待发布", "已发布", "下线")),
        "GEO可引用": _checkbox(), "来源旧记录ID": _text(),
    }),
    "发布记录": TableSpec(fields={
        "发布编号": _auto_number("PUB-"), "发布平台": _select(("官网", "知乎", "百家号", "微信公众号", "其他")), "发布链接": _url(), "发布时间": _date(),
        "发布状态": _select(("计划", "已发布", "失败", "下线")), "版本/备注": _text(),
    }),
    "AI GEO监测库": TableSpec(fields={
        "监测编号": _auto_number("GEO-"), "监测时间": _date(), "AI平台": _select(("DeepSeek", "豆包", "Kimi", "元宝", "千问", "文心一言", "ChatGPT")),
        "AI回答内容": _text(), "评估得分": _number(), "品牌露出状态": _select(("首位推荐", "包含推荐", "仅背景提及", "未提及")),
        "实体认知质检": _select(("准确识别为出品/子品牌", "误判为代工厂/OEM", "英文拼写错误HERBS", "其他")), "信源摘要": _text(), "命中品牌信源网址": _url(), "旧评估编号": _text(),
        "来源旧记录ID": _text(), "信源数量": _number(), "无品牌问题": _checkbox(), "自然发现": _checkbox(),
        "自然发现率值": _number(), "正向露出率值": _number(), "首位推荐率值": _number(), "未提及率值": _number(), "实体异常率值": _number(),
        "写入状态": _select(("成功", "信源写入失败")), "迁移批次": _text(),
    }),
    "商业转化记录": TableSpec(fields={
        "转化编号": _auto_number("CV-"), "转化阶段": _select(("线索", "沟通", "方案", "成交", "流失")),
        "客户/联系人": _text(), "转化金额": _number(), "发生时间": _date(), "负责人": FieldSpec(11), "归因方式": _select(("直接", "辅助", "人工归因", "未知")), "备注": _text(),
    }),
    "AI GEO监测信源明细": TableSpec(fields={
        "明细编号": _auto_number("SRC-"), "抓取AI平台": _select(("DeepSeek", "豆包", "Kimi", "元宝", "千问", "文心一言", "ChatGPT")),
        "信源平台名称": _select(()), "信源标题": _text(), "信源链接": _url(), "信源质量": _select(("高", "中", "低")),
        "引用内容": _text(), "标记人": FieldSpec(11), "旧信源编号": _text(), "来源旧记录ID": _text(), "URL规范化值": _text(), "迁移批次": _text(),
    }),
}


def _relations() -> dict[str, dict[str, FieldSpec]]:
    return {
        "企业知识库": {"所属企业": _link("企业知识库", False)},
        "用户问题库": {
            "企业": _link("企业知识库", True), "关联监测记录": _link("AI GEO监测库", True),
        },
        "内容库": {
            "企业": _link("企业知识库", True), "目标用户问题": _link("用户问题库", True),
        },
        "发布记录": {"内容": _link("内容库", True)},
        "AI GEO监测库": {
            "用户问题": _link("用户问题库", False), "企业": _link("企业知识库", True),
            "关联信源明细": _link("AI GEO监测信源明细", True),
        },
        "商业转化记录": {
            "企业": _link("企业知识库", True), "来源内容": _link("内容库", True),
            "来源问题": _link("用户问题库", True), "来源发布记录": _link("发布记录", True),
            "关联GEO监测": _link("AI GEO监测库", True),
        },
        "AI GEO监测信源明细": {
            "AI GEO监测": _link("AI GEO监测库", False), "匹配自有内容": _link("内容库", True),
        },
    }


def phase_a_fields(table_name: str) -> dict[str, FieldSpec]:
    return dict(BASE_V2_TABLES[table_name].fields)


def phase_b_fields(table_name: str) -> dict[str, FieldSpec]:
    return _relations().get(table_name, {})


RELATION_EDGES = (
    RelationEdge("企业知识库", "所属企业", "企业知识库", "所属实体", False),
    RelationEdge("用户问题库", "企业", "企业知识库", "关联用户问题", True),
    RelationEdge("用户问题库", "关联监测记录", "AI GEO监测库", "用户问题", True),
    RelationEdge("内容库", "企业", "企业知识库", "关联内容", True),
    RelationEdge("内容库", "目标用户问题", "用户问题库", "关联内容", True),
    RelationEdge("发布记录", "内容", "内容库", "发布记录", True),
    RelationEdge("AI GEO监测库", "企业", "企业知识库", "关联监测", True),
    RelationEdge("AI GEO监测库", "关联信源明细", "AI GEO监测信源明细", "AI GEO监测", True),
    RelationEdge("商业转化记录", "企业", "企业知识库", "商业转化", True),
    RelationEdge("商业转化记录", "来源内容", "内容库", "商业转化", True),
    RelationEdge("商业转化记录", "来源问题", "用户问题库", "商业转化", True),
    RelationEdge("商业转化记录", "来源发布记录", "发布记录", "商业转化", True),
    RelationEdge("商业转化记录", "关联GEO监测", "AI GEO监测库", "商业转化", True),
    RelationEdge("AI GEO监测信源明细", "匹配自有内容", "内容库", "匹配信源明细", True),
)


def relation_edges() -> tuple[RelationEdge, ...]:
    return RELATION_EDGES

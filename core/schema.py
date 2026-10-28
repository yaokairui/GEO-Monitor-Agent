"""多维表格契约中心：字段名、单选选项、表角色的唯一定义处。

表格与脚本之间的全部"隐式契约"集中在本文件。任何地方不得再出现
裸写的字段名字符串——改表结构时只改这里（或改 Base 内「系统配置表」）。

三层解析顺序（后面的覆盖前面的）：
1. 默认契约（本文件 DEFAULT_FIELD_MAP / DEFAULT_TABLE_ROLES）；
2. .env（FEISHU_*_TABLE_ID 仍生效，作为无配置表时的回落）；
3. Base 内「系统配置表」（key=value 自描述配置，运行时加载）。

「系统配置表」键名规范（缺省项用默认值，无需写全）：
    TABLE_PROMPT / TABLE_RECORD / TABLE_SOURCE   三张业务表的 table_id
    字段覆盖：KEY 填「角色.含义」，VALUE 填新字段名。
    例：RECORD.测试平台=平台  → 评估记录表的平台字段改名为「平台」。
    角色取值：PROMPT / RECORD / SOURCE；含义见 PromptFields/RecordFields/
    SourceFields 的属性名对应的中文字段名（有别名时写别名即可）。
"""

from __future__ import annotations

from dataclasses import dataclass, field as dc_field, replace
from typing import Optional

from loguru import logger

# ---------------------------------------------------------------- 字段名契约


@dataclass(frozen=True)
class PromptFields:
    """评测词库表字段名。"""

    code: str = "词库编号"
    prompt: str = "评测Prompt"
    brand: str = "品牌标识"
    scene: str = "适用场景"
    platforms: str = "目标测试平台"
    enabled: str = "启用状态"
    deep_mode: str = "开启深度思考"
    web_search: str = "开启联网搜索"
    dispatch_params: str = "调度参数"


@dataclass(frozen=True)
class RecordFields:
    """AI搜索评估记录表字段名。"""

    time: str = "评估时间"
    platform: str = "测试平台"
    answer: str = "AI回答内容"
    score: str = "评估得分"
    exposure: str = "品牌露出状态"
    entity_qc: str = "实体认知质检"
    summary: str = "信源摘要"
    link_prompt: str = "关联词库"
    write_status: str = "写入状态"  # 部分写入标记：记录写入成功、信源明细失败时回填
    brand_source_urls: str = "命中品牌信源网址"  # 命中品牌露出时回填回答引用的信源 URL（换行拼接）


@dataclass(frozen=True)
class SourceFields:
    """信源引用明细表字段名。"""

    link_eval: str = "来源评估"
    ai_platform: str = "抓取AI平台"
    platform: str = "信源平台名称"
    title: str = "信源标题"
    url: str = "信源链接"
    quality: str = "信源质量"
    quote: str = "引用内容"


@dataclass
class TableSchema:
    """一次运行生效的全套表契约（字段名 + 表 ID）。"""

    prompt: PromptFields = dc_field(default_factory=PromptFields)
    record: RecordFields = dc_field(default_factory=RecordFields)
    source: SourceFields = dc_field(default_factory=SourceFields)
    table_prompt: Optional[str] = None
    table_record: Optional[str] = None
    table_source: Optional[str] = None

    # 配置表键角色 → 本对象属性/表 ID 的映射，供覆盖逻辑使用
    _ROLE_TABLE_KEYS = {
        "TABLE_PROMPT": "table_prompt",
        "TABLE_RECORD": "table_record",
        "TABLE_SOURCE": "table_source",
    }
    _ROLE_GROUPS = {"PROMPT": ("prompt", PromptFields), "RECORD": ("record", RecordFields),
                    "SOURCE": ("source", SourceFields)}


# ---------------------------------------------------------------- 选项名契约
# 值必须与表内单选选项一字不差；预检（core/preflight.py）启动时自动校验，
# 选项在表中缺失时会自动补建，因此这里改名后跑一次 run.py 即可自愈。

PLATFORMS = ("DeepSeek", "豆包", "Kimi", "元宝", "千问", "文心一言")

BRAND_EXPOSURE_OPTIONS = ("首位推荐", "包含推荐", "仅背景提及", "未提及")
ENTITY_QC_OPTIONS = ("准确识别为出品/子品牌", "误判为代工厂/OEM", "英文拼写错误HERBS", "其他")

# 「命中品牌信源网址」的写入条件：命中任一即回填信源 URL，全部不命中则留空
BRAND_HIT_EXPOSURE = frozenset(BRAND_EXPOSURE_OPTIONS) - {"未提及"}
BRAND_HIT_ENTITY_QC = frozenset(ENTITY_QC_OPTIONS) - {"其他"}
SOURCE_QUALITY_OPTIONS = ("高", "中", "低")
WRITE_STATUS_OPTIONS = ("成功", "信源写入失败")

# 评测词库表的单选/多选选项（预检时自动补建）
BRAND_OPTIONS = ("美华康辰", "赫璞HEPU", "弘德堂")
SCENE_OPTIONS = ("品牌认知", "产品信息", "活动促销")
# 平台选项统一以 PLATFORMS 为准：ChatGPT 未接入采集器，已从代码中移除。
# 表内若残留 ChatGPT 历史选项不会被删除（预检只增不删），仅不再自动补建。
PROMPT_PLATFORM_OPTIONS = PLATFORMS
RECORD_PLATFORM_OPTIONS = PLATFORMS
SOURCE_AI_PLATFORM_OPTIONS = PLATFORMS

# ---------------------------------------------------------------- 配置表定义

CONFIG_TABLE_NAME = "系统配置表"
CONFIG_KEY_FIELD = "配置项"
CONFIG_VALUE_FIELD = "配置值"


def apply_config_overrides(schema: TableSchema, overrides: dict[str, str]) -> list[str]:
    """把「系统配置表」的键值覆盖到 schema 上，返回生效键列表。

    键格式：TABLE_* 直接映射表 ID；「角色.含义」覆盖字段名（含义用默认字段名或
    dataclass 属性名均可识别）。非法键记录警告并跳过，不中断运行。
    """
    applied: list[str] = []
    for key, value in overrides.items():
        value = str(value).strip()
        if not key or not value:
            continue
        if key in TableSchema._ROLE_TABLE_KEYS:  # noqa: SLF001 - 同模块契约
            setattr(schema, TableSchema._ROLE_TABLE_KEYS[key], value)
            applied.append(key)
            continue
        role, _, meaning = key.partition(".")
        group = TableSchema._ROLE_GROUPS.get(role)
        if not group or not meaning:
            logger.warning(f"系统配置表存在无法识别的配置项「{key}={value}」，已忽略")
            continue
        attr_name, fields_cls = group
        fields_obj = getattr(schema, attr_name)
        # 「含义」既可以是默认中文字段名，也可以是 dataclass 属性名
        target = meaning if hasattr(fields_obj, meaning) else next(
            (f for f in fields_cls.__dataclass_fields__ if getattr(fields_obj, f) == meaning),
            None,
        )
        if target is None:
            logger.warning(f"系统配置表配置项「{key}」无法对应任何字段，已忽略")
            continue
        # fields 对象是 frozen dataclass，用 replace 生成替换体再整体换上
        setattr(schema, attr_name, replace(fields_obj, **{target: value}))
        applied.append(key)
    return applied

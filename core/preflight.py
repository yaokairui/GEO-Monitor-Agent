"""启动预检与配置加载：Base 结构校验、自动自愈、fail-fast。

设计目标（崩溃边界前移）：
1. 先于任何采集动作，用零成本的结构查询确认三张业务表可用；
2. 缺失的单选选项自动补建（自愈），缺字段/缺表直接报错退出并给出可操作指引；
3. 「系统配置表」存在则加载覆盖契约（表 ID、字段改名），
   配置表损坏时报错而不是静默用默认值。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from loguru import logger

from core.feishu_client import FeishuAPIError, FeishuBitableClient
from core.schema import (
    CONFIG_KEY_FIELD,
    CONFIG_TABLE_NAME,
    CONFIG_VALUE_FIELD,
    BRAND_EXPOSURE_OPTIONS,
    BRAND_OPTIONS,
    ENTITY_QC_OPTIONS,
    PROMPT_PLATFORM_OPTIONS,
    RECORD_PLATFORM_OPTIONS,
    SCENE_OPTIONS,
    SOURCE_AI_PLATFORM_OPTIONS,
    SOURCE_QUALITY_OPTIONS,
    WRITE_STATUS_OPTIONS,
    TableSchema,
    apply_config_overrides,
)

# 预检要求的字段类型码（飞书字段 type；只校验写入兼容性，不苛求 ui 细节）
_TYPE_TEXT = {1}          # 文本
_TYPE_SELECT = {3, 4}     # 单选/多选（多选可写单值）
_TYPE_CHECKBOX = {7}

# 角色 → (表名提示, 字段契约, {字段: 允许类型})
_REQUIREMENTS: dict[str, tuple] = {}


# 可降级字段：缺失时不阻塞运行（写路径对它们做了兼容），仅告警提示。
# - write_status「写入状态」：仅信源明细写入失败时回填标记，历史表从未用过；
# - brand_source_urls「命中品牌信源网址」：命中品牌露出时回填信源 URL 的增强列。
_OPTIONAL_FIELDS: set[str] = set()


def _build_requirements(schema: Optional[TableSchema] = None) -> None:
    """基于给定 schema 构建校验规则（缺省用默认契约），避免覆盖丢失。"""
    if schema is None:
        schema = TableSchema()
    _OPTIONAL_FIELDS.clear()
    _OPTIONAL_FIELDS.update(
        {schema.record.write_status, schema.record.brand_source_urls}
    )
    _REQUIREMENTS.clear()
    _REQUIREMENTS.update(
        {
            "PROMPT": (
                "评测词库表",
                schema.prompt,
                {
                    schema.prompt.prompt: _TYPE_TEXT,
                    schema.prompt.brand: _TYPE_SELECT,
                    schema.prompt.platforms: _TYPE_SELECT,
                    schema.prompt.enabled: _TYPE_CHECKBOX,
                    schema.prompt.deep_mode: _TYPE_CHECKBOX,
                    schema.prompt.web_search: _TYPE_CHECKBOX,
                    schema.prompt.dispatch_params: _TYPE_TEXT,
                },
            ),
            "RECORD": (
                "AI搜索评估记录表",
                schema.record,
                {
                    schema.record.time: {1, 5},  # 文本或日期（写入端统一毫秒戳）
                    schema.record.platform: _TYPE_SELECT,
                    schema.record.answer: _TYPE_TEXT,
                    schema.record.score: {2},
                    schema.record.exposure: _TYPE_SELECT,
                    schema.record.entity_qc: _TYPE_SELECT,
                    schema.record.summary: _TYPE_TEXT,
                    schema.record.write_status: _TYPE_SELECT,
                    schema.record.brand_source_urls: {15},  # 超链接（用户手建的 Url 字段）
                },
            ),
            "SOURCE": (
                "信源引用明细表",
                schema.source,
                {
                    schema.source.ai_platform: _TYPE_SELECT,
                    schema.source.platform: _TYPE_SELECT,
                    schema.source.title: _TYPE_TEXT,
                    schema.source.url: {15},  # 超链接
                    schema.source.quality: _TYPE_SELECT,
                    schema.source.quote: _TYPE_TEXT,
                },
            ),
        }
    )


class PreflightError(RuntimeError):
    """Base 结构不满足契约，必须人工处理后才能运行。"""


@dataclass
class PreflightReport:
    """预检结果汇总，供 CLI 展示。"""

    tables: dict[str, str] = None  # 角色 -> table_id
    ensured_options: list[str] = None
    created_tables: list[str] = None
    missing_optional_fields: list[str] = None  # 缺失的可降级字段（仅告警）

    def __post_init__(self) -> None:
        if self.tables is None:
            self.tables = {}
        if self.ensured_options is None:
            self.ensured_options = []
        if self.created_tables is None:
            self.created_tables = []
        if self.missing_optional_fields is None:
            self.missing_optional_fields = []


# ---------------------------------------------------------------- 配置表


def _find_table_id(client: FeishuBitableClient, name: str) -> Optional[str]:
    """按表名查找 table_id，找不到返回 None。"""
    for table in client.list_tables():
        if table.get("name") == name:
            return table["table_id"]
    return None


def load_config_overrides(client: FeishuBitableClient, schema: TableSchema) -> dict[str, str]:
    """读取 Base 内「系统配置表」；不存在返回空 dict，存在但损坏则报错。

    配置表结构：两列文本（配置项 / 配置值）。每行一个 key=value。
    """
    table_id = _find_table_id(client, CONFIG_TABLE_NAME)
    if table_id is None:
        return {}
    try:
        fields = client.list_fields(table_id)
        names = {f["field_name"] for f in fields}
        if CONFIG_KEY_FIELD not in names or CONFIG_VALUE_FIELD not in names:
            raise PreflightError(
                f"「{CONFIG_TABLE_NAME}」({table_id}) 缺少必需列 "
                f"「{CONFIG_KEY_FIELD}」「{CONFIG_VALUE_FIELD}」，请修正该表或删除它改用默认配置。"
            )
        overrides: dict[str, str] = {}
        for item in client.list_records(table_id):
            record_fields = item.get("fields") or {}
            key = record_fields.get(CONFIG_KEY_FIELD)
            value = record_fields.get(CONFIG_VALUE_FIELD)
            # 文本字段读回可能是字符串或富文本 dict
            key = key.get("text") if isinstance(key, dict) else key
            value = value.get("text") if isinstance(value, dict) else value
            if isinstance(key, str) and key.strip():
                overrides[key.strip()] = str(value).strip() if value is not None else ""
        return overrides
    except FeishuAPIError as exc:
        raise PreflightError(f"读取「{CONFIG_TABLE_NAME}」失败: {exc}") from exc


def ensure_config_table(client: FeishuBitableClient) -> Optional[str]:
    """确保「系统配置表」存在，不存在则创建，返回 table_id（创建失败返回 None）。

    创建失败（如应用无建表权限）不阻塞主流程——配置表是增强功能而非必需品。
    """
    existing = _find_table_id(client, CONFIG_TABLE_NAME)
    if existing:
        return existing
    try:
        table_id = client.create_table(
            CONFIG_TABLE_NAME,
            [
                {"field_name": CONFIG_KEY_FIELD, "type": 1},
                {"field_name": CONFIG_VALUE_FIELD, "type": 1},
            ],
        )
        logger.info(f"已自动创建「{CONFIG_TABLE_NAME}」({table_id})")
        return table_id
    except FeishuAPIError as exc:
        logger.warning(f"自动创建「{CONFIG_TABLE_NAME}」失败（不影响运行）: {exc}")
        return None


# ---------------------------------------------------------------- 预检


def _ensure_options(client: FeishuBitableClient, table_id: str, field_name: str,
                    options: tuple[str, ...], report: PreflightReport) -> None:
    """确保单选/多选字段包含全部必需选项，缺失自动补建。"""
    try:
        added = client.add_select_options(table_id, field_name, list(options))
    except FeishuAPIError as exc:
        raise PreflightError(f"补建选项失败：表 {table_id} 字段「{field_name}」: {exc}") from exc
    if added:
        report.ensured_options.append(f"{field_name}+{added}")


def _resolve_table_id(schema: TableSchema, role: str,
                      settings_table_id: Optional[str]) -> tuple[str, str]:
    """确定某角色业务表的 table_id：配置表 > .env。

    Returns:
        (table_id, 来源描述)
    Raises:
        PreflightError: 两处都没有配置。
    """
    configured = getattr(schema, f"table_{role.lower()}", None)
    if configured:
        return configured, "系统配置表"
    if settings_table_id:
        return settings_table_id, ".env"
    raise PreflightError(
        f"未配置 {role} 业务表的 table_id（系统配置表与 .env 均未提供）。"
    )


def run_preflight(
    client: FeishuBitableClient,
    settings,
    create_missing_config_table: bool = True,
) -> tuple[TableSchema, PreflightReport]:
    """全量预检入口，返回生效的 schema 与预检报告。

    流程：加载系统配置表覆盖契约 → 逐表校验字段 → 校验/自愈单选选项。
    任何一步失败抛 PreflightError（消息面向人工操作，含处置指引）。
    """
    schema = TableSchema()
    report = PreflightReport()

    # 1) 配置表覆盖（表 ID 与字段改名）
    overrides = load_config_overrides(client, schema)
    if overrides:
        applied = apply_config_overrides(schema, overrides)
        logger.info(f"已从「{CONFIG_TABLE_NAME}」加载 {len(applied)} 项配置覆盖")

    # 2) 校验三张业务表（规则基于覆盖后的 schema 构建）
    _build_requirements(schema)
    role_fields = {role: _REQUIREMENTS[role][1] for role in ("PROMPT", "RECORD", "SOURCE")}
    # 3) 各表单选选项自愈清单（循环外构建，字段对象按角色取各自契约）
    option_map = {
        "PROMPT": [
            (role_fields["PROMPT"].brand, BRAND_OPTIONS),
            (role_fields["PROMPT"].scene, SCENE_OPTIONS),
            (role_fields["PROMPT"].platforms, PROMPT_PLATFORM_OPTIONS),
        ],
        "RECORD": [
            (role_fields["RECORD"].platform, RECORD_PLATFORM_OPTIONS),
            (role_fields["RECORD"].exposure, BRAND_EXPOSURE_OPTIONS),
            (role_fields["RECORD"].entity_qc, ENTITY_QC_OPTIONS),
            (role_fields["RECORD"].write_status, WRITE_STATUS_OPTIONS),
        ],
        "SOURCE": [
            (role_fields["SOURCE"].ai_platform, SOURCE_AI_PLATFORM_OPTIONS),
            (role_fields["SOURCE"].quality, SOURCE_QUALITY_OPTIONS),
        ],
    }
    for role in ("PROMPT", "RECORD", "SOURCE"):
        expected_name, fields_obj, type_map = _REQUIREMENTS[role]
        table_id, origin = _resolve_table_id(
            schema, role, getattr(settings, f"feishu_{role.lower()}_table_id", None)
        )
        report.tables[role] = table_id

        try:
            actual_fields = {f["field_name"]: f for f in client.list_fields(table_id)}
        except FeishuAPIError as exc:
            raise PreflightError(
                f"无法读取{expected_name}（{origin}: {table_id}）：{exc}\n"
                f"请检查 app_token 是否正确、应用是否已添加为该表格协作者（可编辑）。"
            ) from exc

        missing = [name for name in type_map if name not in actual_fields]
        hard_missing = [name for name in missing if name not in _OPTIONAL_FIELDS]
        if hard_missing:
            raise PreflightError(
                f"{expected_name}（{origin}: {table_id}）缺少字段: {'、'.join(hard_missing)}。\n"
                f"若是你刚在飞书里改名/删了字段：改名请在「系统配置表」加一行 "
                f"「{role}.旧字段名=新字段名」；误删请恢复字段。"
            )
        optional_missing = [name for name in missing if name in _OPTIONAL_FIELDS]
        if optional_missing:
            report.missing_optional_fields.extend(
                f"{expected_name}「{name}」" for name in optional_missing
            )
            logger.warning(
                f"{expected_name}缺少可降级字段（不影响运行，相关增强/标记能力停用）: "
                f"{'、'.join(optional_missing)}"
            )

        wrong_type = [
            f"{name}(期望类型码{'/'.join(map(str, types))}，实际 {actual_fields[name]['type']})"
            for name, types in type_map.items()
            if name in actual_fields and actual_fields[name]["type"] not in types
        ]
        if wrong_type:
            raise PreflightError(
                f"{expected_name}（{table_id}）字段类型不匹配: {'；'.join(wrong_type)}"
            )

        # 3) 单选选项自愈（可降级字段缺失时跳过，避免对不存在的字段补选项报错）
        for field_name, options in option_map[role]:
            if field_name not in actual_fields:
                continue
            _ensure_options(client, table_id, field_name, options, report)

    # 4) 配置表兜底创建（失败仅告警）
    if create_missing_config_table:
        ensure_config_table(client)

    return schema, report

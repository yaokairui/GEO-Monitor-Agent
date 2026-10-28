"""美华康辰 & 赫璞 HEPU 品牌 GEO 与 AI 搜索表现自动化监控引擎。

用法：
    python run.py                        # 全量跑测：所有启用词库 × 已配置平台
    python run.py --platform DeepSeek    # 只跑指定平台
    python run.py --brand 赫璞HEPU       # 只跑指定品牌
    python run.py --mock --limit 1       # Mock 数据端到端验证（不调真实大模型）
    python run.py --dry-run              # 只采集评估、不回写飞书
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from loguru import logger
from rich.console import Console

from collectors import build_collectors
from config.settings import PROJECT_ROOT, get_settings
from core.backend import BackendFacade, wecom_compatible
from core.feishu_client import FeishuBitableClient
from core.pipeline import GeoMonitorPipeline
from core.preflight import PreflightError, run_preflight
from core.schema import PromptFields, RecordFields, SourceFields, TableSchema
from core.wecom_client import (
    build_seq_allocator,
    build_wecom_client,
    build_wecom_reader,
    build_wecom_writer,
    load_field_map,
)

PLATFORM_CHOICES = ("DeepSeek", "豆包", "Kimi", "元宝", "千问", "文心一言")


def setup_logging(log_dir: str) -> None:
    """控制台精简日志 + 文件滚动日志。"""
    logger.remove()
    logger.add(sys.stderr, level="WARNING", format="<level>{message}</level>")
    log_path = Path(log_dir)
    if not log_path.is_absolute():
        log_path = PROJECT_ROOT / log_path
    logger.add(
        log_path / "geo_monitor_{time:YYYY-MM-DD}.log",
        rotation="10 MB",
        retention="14 days",
        level="DEBUG",
        encoding="utf-8",
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="品牌 GEO 与 AI 搜索表现自动化监控引擎")
    parser.add_argument("--platform", choices=PLATFORM_CHOICES, help="只测指定平台")
    parser.add_argument("--brand", choices=("美华康辰", "赫璞HEPU", "弘德堂"), help="只测指定品牌")
    parser.add_argument("--scene", help="只测指定适用场景，例如品牌认知")
    parser.add_argument("--limit", type=int, help="最多处理的词库条数")
    parser.add_argument("--prompt-id", help="只测指定词库 record_id（rec 开头）")
    parser.add_argument("--concurrency", type=int, help="并发数（默认读词库「调度参数」或配置文件）")
    parser.add_argument("--mock", action="store_true", help="使用 Mock 模拟 AI 回答（不调用真实大模型）")
    parser.add_argument("--dry-run", action="store_true", help="只采集与评估，不回写飞书")
    parser.add_argument("--v2", action="store_true", help="使用 V2 用户问题/监测/信源表")
    parser.add_argument(
        "--backend", choices=("feishu", "wecom", "both"),
        help="回写后端，覆盖 .env 的 WRITE_BACKEND（both = 飞书+企微双写对照）",
    )
    parser.add_argument(
        "--read-source", choices=("feishu", "wecom"), dest="read_source",
        help="读取源，覆盖 .env 的 READ_SOURCE（默认 feishu；企微源走 get_records 服务端过滤）",
    )
    parser.add_argument(
        "--skip-preflight", action="store_true",
        help="跳过启动预检（不推荐；预检会校验表结构并自动补齐单选选项）",
    )
    return parser.parse_args()


# V2 契约（用户问题库 / AI GEO监测库 / 信源明细）的字段清单。
# 飞书停用后，契约校验不再依赖飞书 list_tables/list_fields，直接对企微子表做。
V2_REQUIRED = {
    "PROMPT": ["问题编号", "用户问题", "品牌标识", "目标测试平台", "启用状态",
               "开启深度思考", "开启联网搜索", "企业"],
    "RECORD": ["监测时间", "AI平台", "AI回答内容", "评估得分", "品牌露出状态",
               "实体认知质检", "信源摘要", "用户问题", "企业", "信源数量"],
    "SOURCE": ["AI GEO监测", "抓取AI平台", "信源平台名称", "信源标题",
               "信源链接", "信源质量", "引用内容"],
}


def build_v2_schema(table_prompt: str, table_record: str, table_source: str) -> TableSchema:
    """V2 表结构契约（字段名固定，与后端无关）。"""
    return TableSchema(
        prompt=PromptFields(code="问题编号", prompt="用户问题"),
        record=RecordFields(time="监测时间", platform="AI平台", link_prompt="用户问题"),
        source=SourceFields(link_eval="AI GEO监测"),
        table_prompt=table_prompt,
        table_record=table_record,
        table_source=table_source,
    )


def run_v2_preflight_wecom(reader, cfg: dict) -> tuple[TableSchema, dict[str, str]]:
    """企微侧 V2 预检：按 sheet_by_role 校验契约字段是否齐全。"""
    sheet_by_role = cfg.get("sheet_by_role") or {}
    problems: list[str] = []
    tables: dict[str, str] = {}
    for role, fields in V2_REQUIRED.items():
        sheet_id = sheet_by_role.get(role)
        if not sheet_id:
            problems.append(f"{role} 未配置 sheet_id")
            continue
        tables[role] = sheet_id
        actual = {f.get("field_title") for f in reader.list_fields(sheet_id)}
        absent = sorted(set(fields) - actual)
        if absent:
            problems.append(f"{role} 缺字段 {absent}")
    if problems:
        raise PreflightError("；".join(problems))
    return build_v2_schema(tables["PROMPT"], tables["RECORD"], tables["SOURCE"]), tables


def run_v2_preflight(client: FeishuBitableClient) -> tuple[TableSchema, dict[str, str]]:
    required = {
        "用户问题库": ["用户问题", "品牌标识", "目标测试平台", "启用状态", "开启深度思考", "开启联网搜索", "企业"],
        "AI GEO监测库": ["监测时间", "AI平台", "AI回答内容", "评估得分", "品牌露出状态", "实体认知质检", "信源摘要", "用户问题", "企业", "信源数量"],
        "AI GEO监测信源明细": ["AI GEO监测", "抓取AI平台", "信源平台名称", "信源标题", "信源链接", "信源质量", "引用内容"],
    }
    tables = {item["name"]: item["table_id"] for item in client.list_tables()}
    missing = [name for name in required if name not in tables]
    if missing: raise PreflightError(f"V2 tables missing: {missing}")
    for name, fields in required.items():
        actual = {f["field_name"] for f in client.list_fields(tables[name])}
        absent = sorted(set(fields) - actual)
        if absent: raise PreflightError(f"V2 {name} missing fields: {absent}")
    schema = TableSchema(
        prompt=PromptFields(code="问题编号", prompt="用户问题"),
        record=RecordFields(time="监测时间", platform="AI平台", link_prompt="用户问题"),
        source=SourceFields(link_eval="AI GEO监测"),
        table_prompt=tables["用户问题库"], table_record=tables["AI GEO监测库"], table_source=tables["AI GEO监测信源明细"],
    )
    return schema, {name: tables[name] for name in required}


def build_backend(settings, feishu: FeishuBitableClient, console: Console,
                  backend_override: str | None = None,
                  schema: TableSchema | None = None,
                  read_source_override: str | None = None,
                  reader=None, dry_run: bool = False) -> BackendFacade:
    """按 WRITE_BACKEND / READ_SOURCE 组装后端；企微不可用时自动回落飞书。"""
    if backend_override:
        settings = settings.model_copy(update={"write_backend": backend_override})
    if read_source_override:
        settings = settings.model_copy(update={"read_source": read_source_override})
    wanted = settings.parse_backends()

    cfg = load_field_map(PROJECT_ROOT / settings.wecom_fields_file)
    wecom = None
    if "wecom" in wanted:
        ok, why = wecom_compatible(schema)
        if not ok:
            console.print(
                f"[yellow]企微写入已停用：{why}。[/yellow]\n"
                f"[yellow]企微字段映射按 V2 表结构建立，请加 --v2 运行。[/yellow]"
            )
            wanted.discard("wecom")
        else:
            # 优先走官方 API（可拿 record_id、支持 update、字段用标题寻址）；
            # 没有 corpid/secret 时才退回 Webhook 只写通道。
            wecom = build_wecom_writer(
                corpid=settings.wecom_corpid,
                corpsecret=settings.wecom_corpsecret,
                fields_file=PROJECT_ROOT / settings.wecom_fields_file,
                seq=build_seq_allocator(
                    PROJECT_ROOT / settings.wecom_fields_file,
                    PROJECT_ROOT / settings.wecom_seq_file,
                ),
                dry_run=dry_run,
            )
            channel = "官方 API"
            if wecom is None or not wecom.is_configured():
                wecom = build_wecom_client(
                    record_webhook=settings.wecom_record_webhook,
                    source_webhook=settings.wecom_source_webhook,
                    fields_file=PROJECT_ROOT / settings.wecom_fields_file,
                    seq_file=PROJECT_ROOT / settings.wecom_seq_file,
                )
                channel = "Webhook"
            if wecom is None or not wecom.is_configured():
                console.print(
                    "[yellow]企微写入未配置完整（corpid/secret 或 docid/sheet_by_role），"
                    "本次降级为仅飞书写入。[/yellow]"
                )
                wanted.discard("wecom")
            else:
                console.print(f"[cyan]企微写入通道[/cyan] {channel}")

    # ---- 只读通道：默认飞书，配置齐全才真正切到企微 ----
    read_source = settings.parse_read_source()
    sheet_by_table: dict[str, str] = {}
    if read_source == "wecom":
        if reader is None:
            reader = build_wecom_reader(
                corpid=settings.wecom_corpid,
                corpsecret=settings.wecom_corpsecret,
                fields_file=PROJECT_ROOT / settings.wecom_fields_file,
            )
        if reader is None or not reader.is_configured():
            console.print(
                "[yellow]企微读取源未配置完整（docid / sheet_by_role / corpid / secret），"
                "本次回落为飞书读取。[/yellow]"
            )
            read_source = "feishu"
        else:
            sheet_by_table = _sheet_by_table(schema, settings, cfg)
            missing = [
                role for role, tid in _ROLE_TABLE_IDS(schema, settings).items()
                if tid and tid not in sheet_by_table
            ]
            if missing:
                console.print(
                    f"[yellow]以下表缺少企微 sheet_id 映射：{sorted(missing)}，"
                    f"本次回落为飞书读取。[/yellow]"
                )
                read_source = "feishu"
                reader = None

    backend = BackendFacade(
        feishu=feishu,
        wecom=wecom,
        backends=wanted,
        entity_by_brand=cfg.get("entity_by_brand") or {},
        entity_by_feishu_record_id=cfg.get("entity_by_feishu_record_id") or {},
        reader=reader,
        read_source=read_source,
        sheet_by_table=sheet_by_table,
    )
    console.print(f"[cyan]后端[/cyan] {backend.describe()}")
    return backend


def _ROLE_TABLE_IDS(schema: TableSchema | None, settings) -> dict[str, str | None]:
    """角色 → 飞书 table_id（schema 优先，回落 .env）。"""
    return {
        "PROMPT": (schema.table_prompt if schema else None) or settings.feishu_prompt_table_id,
        "RECORD": (schema.table_record if schema else None) or settings.feishu_record_table_id,
        "SOURCE": (schema.table_source if schema else None) or settings.feishu_source_table_id,
    }


def _sheet_by_table(schema: TableSchema | None, settings, cfg: dict) -> dict[str, str]:
    """飞书 table_id → 企微 sheet_id（只映射业务表，缺项在调用方判定）。"""
    sheet_by_role = cfg.get("sheet_by_role") or {}
    out: dict[str, str] = {}
    for role, table_id in _ROLE_TABLE_IDS(schema, settings).items():
        sheet = sheet_by_role.get(role)
        if table_id and sheet:
            out[table_id] = sheet
    return out


def main() -> int:
    args = parse_args()
    settings = get_settings()
    setup_logging(settings.log_dir)
    console = Console()

    console.print("[bold]美华康辰 & 赫璞 HEPU 品牌 GEO 监控引擎[/bold]")

    client = FeishuBitableClient(
        app_id=settings.feishu_app_id,
        app_secret=settings.feishu_app_secret,
        app_token=settings.feishu_app_token,
        max_retry=settings.feishu_max_retry,
    )

    # 读源为企微时，契约预检直接对企微子表做，不再依赖飞书的表元数据；
    # 读取客户端在这里先建好，随后复用给 BackendFacade，避免重复取 token。
    cfg = load_field_map(PROJECT_ROOT / settings.wecom_fields_file)
    read_source = settings.parse_read_source()
    if args.read_source:
        read_source = args.read_source
    reader = None
    if read_source == "wecom":
        reader = build_wecom_reader(
            corpid=settings.wecom_corpid,
            corpsecret=settings.wecom_corpsecret,
            fields_file=PROJECT_ROOT / settings.wecom_fields_file,
        )
        if reader is None or not reader.is_configured():
            console.print(
                "[yellow]企微读取源未配置完整（docid / sheet_by_role / corpid / secret），"
                "本次回落为飞书读取。[/yellow]"
            )
            reader = None
            read_source = "feishu"

    # 启动预检：加载「系统配置表」覆盖契约 + 校验表结构 + 自动补齐选项。
    # 在任何采集动作之前失败（fail-fast），避免采集成本浪费在写不进去的表上。
    schema = None
    if not args.skip_preflight:
        try:
            if reader is not None:
                schema, report = run_v2_preflight_wecom(reader, cfg)
            elif args.v2:
                schema, report = run_v2_preflight(client)
            else:
                schema, report = run_preflight(client, settings)
            table_report = report.tables if hasattr(report, "tables") else report
            for role, table_id in table_report.items():
                console.print(f"[cyan]预检[/cyan] {role} 表: {table_id}")
            ensured_options = getattr(report, "ensured_options", [])
            if ensured_options:
                console.print(
                    f"[cyan]预检[/cyan] 自动补齐选项: {'、'.join(ensured_options)}"
                )
            missing_optional_fields = getattr(report, "missing_optional_fields", [])
            if missing_optional_fields:
                console.print(
                    f"[yellow]预检[/yellow] 缺少可降级字段（不影响运行）: "
                    f"{'、'.join(missing_optional_fields)}"
                )
        except PreflightError as exc:
            console.print(f"[red]预检失败，未开始采集：{exc}[/red]")
            return 2

    if schema is None and (args.v2 or reader is not None):
        # 跳过了预检也要有契约：企微源走本地校验，飞书源仍查飞书
        try:
            if reader is not None:
                schema, _ = run_v2_preflight_wecom(reader, cfg)
            else:
                schema, _ = run_v2_preflight(client)
        except PreflightError as exc:
            console.print(f"[red]V2 预检失败，未开始采集：{exc}[/red]")
            return 2

    backend = build_backend(settings, client, console, backend_override=args.backend,
                            schema=schema, read_source_override=args.read_source,
                            reader=reader, dry_run=args.dry_run)
    if not backend.use_feishu and not backend.use_wecom:
        console.print("[red]没有可用回写后端，任务结束。[/red]")
        return 2

    collectors = build_collectors(settings, mock=args.mock)
    if not collectors:
        console.print("[red]没有可用采集器：请先在 .env 配置大模型 API Key，或使用 --mock 模式。[/red]")
        return 2

    pipeline = GeoMonitorPipeline(
        settings=settings,
        client=backend,
        collectors=collectors,
        console=console,
        dry_run=args.dry_run,
        schema=schema,
    )
    outcomes = pipeline.run(
        platform=args.platform,
        brand=args.brand,
        scene=args.scene,
        limit=args.limit,
        prompt_record_id=args.prompt_id,
        concurrency=args.concurrency,
    )
    if backend.use_wecom:
        console.print(f"[dim]{backend.summary_line()}[/dim]")
    failed = sum(1 for o in outcomes if o.status == "failed")
    return 1 if failed and not args.dry_run else 0


if __name__ == "__main__":
    from core.execution_lock import ExecutionBusy, ExecutionLock
    try:
        with ExecutionLock(PROJECT_ROOT / 'logs' / 'monitor-execution.lock'):
            sys.exit(main())
    except ExecutionBusy as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(3)

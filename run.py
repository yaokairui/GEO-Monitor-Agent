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
from dataclasses import replace
from pathlib import Path

from loguru import logger
from rich.console import Console

from collectors import build_collectors
from config.settings import PROJECT_ROOT, get_settings
from core.feishu_client import FeishuBitableClient
from core.pipeline import GeoMonitorPipeline
from core.preflight import PreflightError, run_preflight
from core.schema import TableSchema, PromptFields, RecordFields, SourceFields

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
    parser.add_argument("--limit", type=int, help="最多处理的词库条数")
    parser.add_argument("--prompt-id", help="只测指定词库 record_id（rec 开头）")
    parser.add_argument("--concurrency", type=int, help="并发数（默认读词库「调度参数」或配置文件）")
    parser.add_argument("--mock", action="store_true", help="使用 Mock 模拟 AI 回答（不调用真实大模型）")
    parser.add_argument("--dry-run", action="store_true", help="只采集与评估，不回写飞书")
    parser.add_argument("--v2", action="store_true", help="使用 V2 用户问题/监测/信源表")
    parser.add_argument(
        "--skip-preflight", action="store_true",
        help="跳过启动预检（不推荐；预检会校验表结构并自动补齐单选选项）",
    )
    return parser.parse_args()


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

    # 启动预检：加载「系统配置表」覆盖契约 + 校验表结构 + 自动补齐选项。
    # 在任何采集动作之前失败（fail-fast），避免采集成本浪费在写不进去的表上。
    schema = None
    if not args.skip_preflight:
        try:
            if args.v2:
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

    if args.v2 and schema is None:
        try:
            schema, _ = run_v2_preflight(client)
        except PreflightError as exc:
            console.print(f"[red]V2 预检失败，未开始采集：{exc}[/red]")
            return 2

    collectors = build_collectors(settings, mock=args.mock)
    if not collectors:
        console.print("[red]没有可用采集器：请先在 .env 配置大模型 API Key，或使用 --mock 模式。[/red]")
        return 2

    pipeline = GeoMonitorPipeline(
        settings=settings,
        client=client,
        collectors=collectors,
        console=console,
        dry_run=args.dry_run,
        schema=schema,
    )
    outcomes = pipeline.run(
        platform=args.platform,
        brand=args.brand,
        limit=args.limit,
        prompt_record_id=args.prompt_id,
        concurrency=args.concurrency,
    )
    failed = sum(1 for o in outcomes if o.status == "failed")
    return 1 if failed and not args.dry_run else 0


if __name__ == "__main__":
    sys.exit(main())

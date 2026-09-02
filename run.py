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
from core.feishu_client import FeishuBitableClient
from core.pipeline import GeoMonitorPipeline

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
    parser.add_argument("--brand", choices=("美华康辰", "赫璞HEPU"), help="只测指定品牌")
    parser.add_argument("--limit", type=int, help="最多处理的词库条数")
    parser.add_argument("--prompt-id", help="只测指定词库 record_id（rec 开头）")
    parser.add_argument("--concurrency", type=int, help="并发数（默认读词库「调度参数」或配置文件）")
    parser.add_argument("--mock", action="store_true", help="使用 Mock 模拟 AI 回答（不调用真实大模型）")
    parser.add_argument("--dry-run", action="store_true", help="只采集与评估，不回写飞书")
    return parser.parse_args()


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

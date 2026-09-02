"""主任务编排流水线：读取词库 → 调度 AI 采集 → 质检评估 → 回写飞书。

写入顺序严格遵守规格：先写【AI搜索评估记录表】拿到 record_id，
再携带该 ID 批量写入【信源引用明细表】。
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Optional

from loguru import logger
from rich.console import Console
from rich.table import Table

from collectors import SUPPORTED_PLATFORMS
from collectors.base import BaseCollector
from core.evaluator import (
    evaluate_brand_exposure,
    evaluate_entity_qc,
    evaluate_score,
    extract_sources,
    parse_dispatch_params,
    summarize_sources,
)
from core.feishu_client import FeishuAPIError, FeishuBitableClient
from config.settings import Settings


@dataclass
class PromptRecord:
    """词库表一行记录的结构化表示。"""

    record_id: str
    prompt: str
    brand: str = ""
    scene: str = ""
    platforms: list[str] = field(default_factory=list)
    enabled: bool = False
    deep_mode: bool = False      # 开启深度思考
    web_search: bool = True      # 开启联网搜索（决定是否有引用信源）
    interval_minutes: Optional[int] = None
    concurrency: Optional[int] = None
    code: str = ""  # 词库编号（仅用于展示）


@dataclass
class JobOutcome:
    """单个 (Prompt × 平台) 任务的结果。"""

    prompt: PromptRecord
    platform: str
    status: str          # success / failed / skipped / dry-run
    exposure: str = ""
    entity_qc: str = ""
    score: int = 0
    source_count: int = 0
    record_id: str = ""
    message: str = ""


class GeoMonitorPipeline:
    """GEO 监控主流水线。"""

    def __init__(
        self,
        settings: Settings,
        client: FeishuBitableClient,
        collectors: dict[str, BaseCollector],
        console: Optional[Console] = None,
        dry_run: bool = False,
    ):
        self.settings = settings
        self.client = client
        self.collectors = collectors
        self.console = console or Console()
        self.dry_run = dry_run

    # ------------------------------------------------------------ 词库读取

    def fetch_prompts(
        self,
        platform: Optional[str] = None,
        brand: Optional[str] = None,
        limit: Optional[int] = None,
        prompt_record_id: Optional[str] = None,
    ) -> list[PromptRecord]:
        """拉取评测词库，按启用状态与过滤条件筛选。"""
        prompts: list[PromptRecord] = []
        for item in self.client.list_records(self.settings.feishu_prompt_table_id):
            fields = item.get("fields") or {}
            record = PromptRecord(
                record_id=item["record_id"],
                prompt=str(fields.get("评测Prompt") or "").strip(),
                brand=str(fields.get("品牌标识") or "").strip(),
                scene=str(fields.get("适用场景") or "").strip(),
                platforms=[str(p) for p in (fields.get("目标测试平台") or [])],
                enabled=bool(fields.get("启用状态")),
                deep_mode=bool(fields.get("开启深度思考")),
                web_search=bool(fields.get("开启联网搜索", True)),
                code=str(fields.get("词库编号") or ""),
            )
            params = parse_dispatch_params(str(fields.get("调度参数") or ""))
            record.interval_minutes = params["interval_minutes"]
            record.concurrency = params["concurrency"]

            if prompt_record_id and item["record_id"] != prompt_record_id:
                continue
            if not record.enabled:
                continue
            if not record.prompt:
                continue
            if brand and record.brand != brand:
                continue
            if platform and platform not in record.platforms:
                continue
            prompts.append(record)

        if limit:
            prompts = prompts[:limit]
        return prompts

    # ------------------------------------------------------------ 单任务处理

    def _collect(self, prompt: PromptRecord, platform: str) -> tuple[str, Optional[BaseCollector]]:
        """选择采集器；mock 采集器可顶替任意平台。返回 (提示信息, 采集器)。"""
        collector = self.collectors.get(platform)
        if collector:
            return "", collector
        if "Mock" in self.collectors:
            return "(Mock 模拟数据)", self.collectors["Mock"]
        return None, None

    def process_job(self, prompt: PromptRecord, platform: str) -> JobOutcome:
        """执行单个采集-评估-回写任务。"""
        outcome = JobOutcome(prompt=prompt, platform=platform, status="failed")
        note, collector = self._collect(prompt, platform)
        if collector is None:
            outcome.status = "skipped"
            outcome.message = "该平台暂无可用采集器（密钥未配置或未实现）"
            return outcome

        # 1) 采集
        self.console.print(f"  [cyan]▶[/cyan] [{platform}] 采集中（deep={prompt.deep_mode}）{note}")
        result = collector.collect(
            prompt.prompt, deep_mode=prompt.deep_mode, web_search=prompt.web_search
        )

        # 2) 质检评估
        exposure = evaluate_brand_exposure(result.answer)
        entity_qc = evaluate_entity_qc(result.answer)
        sources = extract_sources(result.answer)
        summary = summarize_sources(sources)
        score = evaluate_score(exposure.value, entity_qc.value, len(sources))
        outcome.exposure = exposure.value
        outcome.entity_qc = entity_qc.value
        outcome.score = score
        outcome.source_count = len(sources)

        self.console.print(
            f"  [green]✔[/green] [{platform}] 露出=[bold]{exposure.value}[/bold] "
            f"质检=[bold]{entity_qc.value}[/bold] 得分=[bold]{score}★[/bold] 信源={len(sources)}个"
        )

        if self.dry_run:
            outcome.status = "dry-run"
            return outcome

        # 3) 写入评估记录表（先拿到 record_id）
        record_id = self.client.create_record(
            self.settings.feishu_record_table_id,
            {
                "关联词库": self.client.link_field([prompt.record_id]),
                "评估时间": int(time.time() * 1000),
                "测试平台": platform,
                "AI回答内容": result.answer,
                "评估得分": score,
                "品牌露出状态": exposure.value,
                "实体认知质检": entity_qc.value,
                "信源摘要": summary,
            },
        )
        outcome.record_id = record_id

        # 4) 携带 record_id 批量写入信源明细表
        source_rows = [
            {
                "来源评估": self.client.link_field([record_id]),
                "抓取AI平台": platform,
                "信源平台名称": s.platform,
                "信源标题": s.title or s.url,
                "信源链接": self.client.url_field(s.url),
                "信源质量": s.quality,
                "引用内容": s.quote,
            }
            for s in sources
        ]
        self.client.batch_create_records(self.settings.feishu_source_table_id, source_rows)

        outcome.status = "success"
        return outcome

    # ------------------------------------------------------------ 主入口

    def run(
        self,
        platform: Optional[str] = None,
        brand: Optional[str] = None,
        limit: Optional[int] = None,
        prompt_record_id: Optional[str] = None,
        concurrency: Optional[int] = None,
    ) -> list[JobOutcome]:
        """执行整轮评测，返回逐任务结果列表。"""
        prompts = self.fetch_prompts(
            platform=platform, brand=brand, limit=limit, prompt_record_id=prompt_record_id
        )
        if not prompts:
            self.console.print("[yellow]词库中没有满足条件的启用记录，任务结束。[/yellow]")
            return []

        jobs: list[tuple[PromptRecord, str]] = []
        for prompt in prompts:
            for plat in prompt.platforms:
                jobs.append((prompt, plat))
            unsupported = [p for p in prompt.platforms if p not in SUPPORTED_PLATFORMS]
            if unsupported:
                self.console.print(
                    f"  [yellow]⚠[/yellow] 词库 {prompt.code or prompt.record_id} "
                    f"包含暂不支持的平台: {'、'.join(unsupported)}（已跳过）"
                )

        self.console.print(
            f"[bold]共 {len(prompts)} 条启用词库，拆分为 {len(jobs)} 个采集任务。[/bold]"
        )

        workers = max(
            1,
            concurrency
            or next((p.concurrency for p in prompts if p.concurrency), None)
            or self.settings.default_concurrency,
        )
        outcomes: list[JobOutcome] = []
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(self._process_job_safely, prompt, plat): (prompt, plat)
                for prompt, plat in jobs
            }
            for future in as_completed(futures):
                outcomes.append(future.result())

        self._print_summary(outcomes, prompts)
        return outcomes

    def _process_job_safely(self, prompt: PromptRecord, platform: str) -> JobOutcome:
        """单任务异常隔离：失败不影响其他任务。"""
        self.console.print(
            f"[bold blue]【{prompt.code or prompt.record_id}】[/bold blue] {prompt.prompt[:40]}"
        )
        try:
            return self.process_job(prompt, platform)
        except FeishuAPIError as exc:
            logger.error(f"飞书写入失败: {exc}")
            self.console.print(f"  [red]✘[/red] [{platform}] 飞书写入失败: {exc}")
            return JobOutcome(prompt=prompt, platform=platform, status="failed", message=str(exc))
        except Exception as exc:
            logger.exception(f"任务执行异常: {prompt.record_id} / {platform}")
            self.console.print(f"  [red]✘[/red] [{platform}] 采集失败: {exc}")
            return JobOutcome(prompt=prompt, platform=platform, status="failed", message=str(exc))

    # ------------------------------------------------------------ 结果展示

    def _print_summary(self, outcomes: list[JobOutcome], prompts: list[PromptRecord]) -> None:
        success = sum(1 for o in outcomes if o.status == "success")
        dry_run = sum(1 for o in outcomes if o.status == "dry-run")
        failed = sum(1 for o in outcomes if o.status == "failed")
        skipped = sum(1 for o in outcomes if o.status == "skipped")

        table = Table(title="本轮 GEO 监控结果汇总", show_lines=False)
        for column in ("词库", "平台", "品牌露出", "实体质检", "得分", "信源数", "状态"):
            table.add_column(column)
        for o in sorted(outcomes, key=lambda x: (x.prompt.code, x.platform)):
            table.add_row(
                o.prompt.code or o.prompt.record_id[:10],
                o.platform,
                o.exposure or "-",
                o.entity_qc or "-",
                f"{o.score}★" if o.score else "-",
                str(o.source_count) if o.source_count or o.status != "skipped" else "-",
                o.status,
            )
        self.console.print(table)
        self.console.print(
            f"[bold green]成功写入 {success}[/bold green] / "
            f"[cyan]试运行 {dry_run}[/cyan] / "
            f"[red]失败 {failed}[/red] / "
            f"[yellow]跳过 {skipped}[/yellow]"
        )
        intervals = sorted({p.interval_minutes for p in prompts if p.interval_minutes})
        if intervals:
            self.console.print(f"提示：词库要求调度间隔为 {intervals} 分钟，可用 crontab 定时执行。")

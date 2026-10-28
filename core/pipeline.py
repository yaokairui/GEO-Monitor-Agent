"""主任务编排流水线：读取词库 → 调度 AI 采集 → 质检评估 → 回写飞书。

写入顺序严格遵守规格：先写【AI搜索评估记录表】拿到 record_id，
再携带该 ID 批量写入【信源引用明细表】。
全部字段名来自 core/preflight 产出的 TableSchema 契约，不在本文件裸写。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

from loguru import logger
from rich.console import Console
from rich.table import Table

from collectors import SUPPORTED_PLATFORMS
from collectors.base import BaseCollector
from config.settings import Settings
from core.base_v2_migration import extract_relation_ids
from core.cellvalue import cell_bool, cell_text, cell_text_list
from core.evaluator import (
    answer_body,
    evaluate_brand_exposure,
    evaluate_entity_qc,
    evaluate_score,
    extract_sources,
    parse_dispatch_params,
    summarize_sources,
)
from core.feishu_client import FeishuAPIError, FeishuBitableClient
from core.schema import (
    BRAND_HIT_ENTITY_QC,
    BRAND_HIT_EXPOSURE,
    WRITE_STATUS_OPTIONS,
    PromptFields,
    RecordFields,
    SourceFields,
    TableSchema,
)

V2_ENTITY_KEYWORDS = {
    "赫璞HEPU": ("赫璞", "hepu"),
    "美华康辰": ("美华康辰", "mediste"),
    "弘德堂": ("弘德堂",),
}


def v2_discovery_flags(question: str, answer: str, entity: str) -> tuple[bool, bool]:
    """Return (unbranded_question, spontaneous_discovery) for one V2 monitor."""
    keywords = V2_ENTITY_KEYWORDS.get(entity, (entity,))
    question_text = question or ""
    answer_text = answer_body(answer)
    unbranded = not any(k.casefold() in question_text.casefold() for k in keywords)
    spontaneous = unbranded and any(k.casefold() in answer_text.casefold() for k in keywords)
    return unbranded, spontaneous


def v2_dashboard_values(exposure: str, entity_qc: str, unbranded: bool, spontaneous: bool) -> dict[str, int | None]:
    return {
        "自然发现率值": (100 if spontaneous else 0) if unbranded else None,
        "正向露出率值": 100 if exposure in ("首位推荐", "包含推荐") else 0,
        "首位推荐率值": 100 if exposure == "首位推荐" else 0,
        "未提及率值": 100 if exposure == "未提及" else 0,
        "实体异常率值": 100 if entity_qc in ("误判为代工厂/OEM", "英文拼写错误HERBS") else 0,
    }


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
    interval_minutes: int | None = None
    concurrency: int | None = None
    code: str = ""  # 词库编号（仅用于展示）
    entity_ids: list[str] = field(default_factory=list)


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
    conversation_url: str = ""   # 网页采集时的会话地址（用于跑完自动清理对话）


class GeoMonitorPipeline:
    """GEO 监控主流水线。"""

    def __init__(
        self,
        settings: Settings,
        client: FeishuBitableClient,
        collectors: dict[str, BaseCollector],
        console: Console | None = None,
        dry_run: bool = False,
        schema: TableSchema | None = None,
        capture_observer: Callable | None = None,
    ):
        self.settings = settings
        self.client = client
        self.collectors = collectors
        self.console = console or Console()
        self.dry_run = dry_run
        self.capture_observer = capture_observer
        # 允许不传 schema（旧测试/脚本直用），此时用默认契约
        self.schema = schema or TableSchema()
        self.f: PromptFields = self.schema.prompt
        self.rf: RecordFields = self.schema.record
        self.sf: SourceFields = self.schema.source

    # ------------------------------------------------------------ 词库读取

    def fetch_prompts(
        self,
        platform: str | None = None,
        brand: str | None = None,
        scene: str | None = None,
        limit: int | None = None,
        prompt_record_id: str | None = None,
    ) -> list[PromptRecord]:
        """拉取评测词库，按启用状态与过滤条件筛选。

        过滤分两层：
        1. 能下推的下推——企微源用 filter_spec 让服务端只返回命中行；
        2. 下推不了或飞书源（只能拉全量）时，本地按同样规则再筛一遍。

        两条路径的判定规则必须完全一致，所以本地筛选不能删，只能当兜底。
        """
        f = self.f
        table = self.schema.table_prompt or self.settings.feishu_prompt_table_id
        # 服务端过滤：只有企微源会返回非 None
        server_filter = getattr(self.client, "prompt_filter_spec", None)
        filter_spec = (
            server_filter(f, brand=brand, scene=scene, platform=platform)
            if callable(server_filter)
            else None
        )
        if filter_spec:
            logger.debug(f"[pipeline] 词库过滤下推到服务端: {filter_spec}")

        prompts: list[PromptRecord] = []
        for item in self.client.list_records(table, filter_spec=filter_spec):
            fields = item.get("fields") or {}
            record = PromptRecord(
                record_id=item["record_id"],
                # 企微读回是 CellValue（[{"type":"text","text":...}]），
                # 飞书读回是原生值，统一用 cell_text 解包并去空白
                prompt=cell_text(fields.get(f.prompt)),
                brand=cell_text(fields.get(f.brand)),
                scene=cell_text(fields.get(f.scene)),
                platforms=cell_text_list(fields.get(f.platforms)),
                # 企微布尔是单选文本 "0"/"1"，bool("0") 为 True，必须显式转换
                enabled=cell_bool(fields.get(f.enabled)),
                deep_mode=cell_bool(fields.get(f.deep_mode)),
                web_search=cell_bool(fields.get(f.web_search, True)),
                code=cell_text(fields.get(f.code)),
                entity_ids=self._entity_ids(fields) if f.prompt == "用户问题" else [],
            )
            params = parse_dispatch_params(cell_text(fields.get(f.dispatch_params)))
            record.interval_minutes = params["interval_minutes"]
            record.concurrency = params["concurrency"]

            # 双写模式下登记「飞书词库 record_id → 问题编号/品牌」，
            # 供企微侧把关联 ID 翻译成单选业务编号（企微关联字段写不进去）。
            register = getattr(self.client, "register_prompt", None)
            if callable(register):
                register(item["record_id"], record.code, record.brand, record.entity_ids)

            if prompt_record_id and item["record_id"] != prompt_record_id:
                continue
            if not record.enabled:
                continue
            if not record.prompt:
                continue
            if brand and record.brand != brand:
                continue
            if scene and record.scene != scene:
                continue
            if platform and platform not in record.platforms:
                continue
            prompts.append(record)

        if limit:
            prompts = prompts[:limit]
        return prompts

    @staticmethod
    def _entity_ids(fields: dict) -> list[str]:
        """取「企业」关联 / 编号。

        飞书是双向关联字段 → [{record_ids: [...], text: "ENT-0001"}]；
        企微写不进关联，改成单选存 ENT-000x 文本，extract_relation_ids 取不到，
        因此这里退化读展示文本，保证两种源的 entity_ids 语义一致。
        """
        ids = sorted(extract_relation_ids(fields.get("企业")))
        if ids:
            return ids
        code = cell_text(fields.get("企业"))
        return [code] if code else []

    # ------------------------------------------------------------ 单任务处理

    def _collect(self, prompt: PromptRecord, platform: str) -> tuple[str, BaseCollector | None]:
        """选择采集器；mock 采集器可顶替任意平台。返回 (提示信息, 采集器)。"""
        collector = self.collectors.get(platform)
        if collector:
            return "", collector
        if "Mock" in self.collectors:
            return "(Mock 模拟数据)", self.collectors["Mock"]
        return None, None

    @staticmethod
    def _brand_hit_urls(exposure: str, entity_qc: str, sources: list) -> list[str]:
        """「命中品牌信源网址」的取值：命中品牌露出或质检异常时返回全部信源 URL。

        条件（满足其一即回填）：品牌露出状态 != 未提及，或 实体认知质检 != 其他；
        未命中返回空列表（调用方保持字段为空）。
        """
        if exposure in BRAND_HIT_EXPOSURE or entity_qc in BRAND_HIT_ENTITY_QC:
            return [s.url for s in sources]
        return []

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
        outcome.conversation_url = getattr(result, "conversation_url", "") or ""
        # Durable consumers save the untouched capture before any remote I/O.
        if self.capture_observer is not None:
            self.capture_observer(prompt, platform, result)
        capture_status = getattr(result, "capture_status", "completed")
        if not (getattr(result, "body_answer", None) or result.answer or "").strip():
            raise RuntimeError("平台没有返回可用回答，请检查登录状态、发送结果或重试")
        if capture_status != "completed":
            outcome.status = "partial" if capture_status == "partial" else "failed"
            outcome.message = getattr(result, "capture_error", "") or "回答采集未完整完成"
            return outcome

        # 2) 质检评估
        exposure = evaluate_brand_exposure(result.answer, prompt.brand)
        entity_qc = evaluate_entity_qc(result.answer, prompt.brand)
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
        rf = self.rf
        record_fields = {
            rf.link_prompt: self.client.link_field([prompt.record_id]),
            rf.time: int(time.time() * 1000),
            rf.platform: platform,
            rf.answer: result.answer,
            rf.score: score,
            rf.exposure: exposure.value,
            rf.entity_qc: entity_qc.value,
            rf.summary: summary,
        }
        record_code = getattr(result, "sync_record_code", "")
        if record_code:
            record_fields["监测编号"] = record_code
        if rf.link_prompt == "用户问题":
            record_fields["企业"] = self.client.link_field(prompt.entity_ids)
            record_fields["信源数量"] = len(sources)
            unbranded, spontaneous = v2_discovery_flags(prompt.prompt, result.answer, prompt.brand)
            record_fields["无品牌问题"] = unbranded
            record_fields["自然发现"] = spontaneous
            record_fields.update(v2_dashboard_values(exposure.value, entity_qc.value, unbranded, spontaneous))
        # 命中品牌露出或质检异常时，把回答引用的信源 URL 回填到「命中品牌信源网址」；
        # 未命中则不写该字段（保持为空）。字段写入失败不阻塞主流程，仅告警。
        brand_hit_urls = self._brand_hit_urls(exposure.value, entity_qc.value, sources)
        if brand_hit_urls:
            urls_field = self.client.multi_url_field(brand_hit_urls)
            if urls_field:
                record_fields[rf.brand_source_urls] = urls_field
        record_table = self.schema.table_record or self.settings.feishu_record_table_id
        retry_existing = bool(getattr(result, "sync_retry_existing", False)) and record_code
        existing_id = ""
        writer = getattr(self.client, "wecom", None)
        if retry_existing:
            finder = getattr(writer, "find_record_id", None)
            if not callable(finder):
                raise RuntimeError("当前企微写入端不支持安全补同步")
            existing_id = finder(record_code)
        if existing_id:
            self.client.update_record(record_table, record_code, record_fields)
            record_id = record_code
        else:
            record_id = self.client.create_record(record_table, record_fields)
        outcome.record_id = record_id

        # 4) 携带 record_id 批量写入信源明细表；
        #    评估记录已落库而信源写失败时，回填「写入状态」标记部分写入，
        #    避免记录表里留下查不到信源原因的孤儿记录。
        sf = self.sf
        source_rows = [
            {
                sf.link_eval: self.client.link_field([record_id]),
                sf.ai_platform: platform,
                sf.platform: s.platform,
                sf.title: s.title or s.url,
                sf.url: self.client.url_field(s.url),
                sf.quality: s.quality,
                sf.quote: s.quote,
            }
            for s in sources
        ]
        source_codes = list(getattr(result, "sync_source_codes", []) or [])
        for index, row in enumerate(source_rows):
            if index < len(source_codes):
                row["明细编号"] = source_codes[index]
        if retry_existing and source_codes:
            finder = getattr(writer, "find_source_codes", None)
            if not callable(finder):
                raise RuntimeError("当前企微写入端不支持信源明细幂等补同步")
            present = finder(source_codes)
            source_rows = [row for row in source_rows if row.get("明细编号") not in present]
        try:
            self.client.batch_create_records(
                self.schema.table_source or self.settings.feishu_source_table_id, source_rows
            )
        except FeishuAPIError as exc:
            logger.error(f"信源明细写入失败（评估记录 {record_id} 已写入）: {exc}")
            try:
                self.client.update_record(
                    self.schema.table_record or self.settings.feishu_record_table_id,
                    record_id,
                    {rf.write_status: WRITE_STATUS_OPTIONS[1]},
                )
                self.console.print(
                    f"  [yellow]⚠[/yellow] [{platform}] 信源明细写入失败，已在评估记录标记"
                    f"「{rf.write_status}={WRITE_STATUS_OPTIONS[1]}」: {exc}"
                )
            except FeishuAPIError as mark_exc:
                logger.error(f"写入状态标记也失败（记录 {record_id}）: {mark_exc}")
                raise FeishuAPIError(
                    exc.code, f"{exc}；且写入状态标记失败: {mark_exc}", "pipeline"
                ) from mark_exc
            raise

        outcome.status = "success"
        return outcome

    # ------------------------------------------------------------ 主入口

    def run(
        self,
        platform: str | None = None,
        brand: str | None = None,
        scene: str | None = None,
        limit: int | None = None,
        prompt_record_id: str | None = None,
        concurrency: int | None = None,
    ) -> list[JobOutcome]:
        """执行整轮评测，返回逐任务结果列表。"""
        prompts = self.fetch_prompts(
            platform=platform, brand=brand, scene=scene, limit=limit, prompt_record_id=prompt_record_id
        )
        if not prompts:
            self.console.print("[yellow]词库中没有满足条件的启用记录，任务结束。[/yellow]")
            return []

        jobs: list[tuple[PromptRecord, str]] = []
        for prompt in prompts:
            # When a platform is explicitly requested, it is the complete
            # execution scope for every selected prompt.  Only an unscoped run
            # expands each prompt's configured platform list.
            target_platforms = [platform] if platform else prompt.platforms
            for plat in target_platforms:
                jobs.append((prompt, plat))
            unsupported = [p for p in target_platforms if p not in SUPPORTED_PLATFORMS]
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
        self._cleanup_chats(outcomes)
        return outcomes

    def _cleanup_chats(self, outcomes: list[JobOutcome]) -> None:
        """整轮跑完后清理各平台的本系统对话（AUTO_CLEAN_CHATS 控制，失败不阻塞）。

        识别双轨：
        1. URL 精确删除（主）：网页采集结果里记录的 conversation_url；
        2. 标题前缀匹配（兜底）：历史积压的对话按词库 Prompt 前缀识别
           （DeepSeek/Kimi 为 AI 摘要标题，标题轨命中不了属预期）。
        只在真实跑测（非 dry-run）且平台实际采集成功时才清理该平台。
        """
        if not self.settings.auto_clean_chats:
            return
        if self.dry_run:
            return

        from collections import defaultdict

        from core.chat_cleaner import clean_all

        platform_tasks: dict[str, tuple[list[str], list[str]]] = {}
        prompts_by_platform: dict[str, set[str]] = defaultdict(set)
        urls_by_platform: dict[str, list[str]] = defaultdict(list)
        for o in outcomes:
            if o.status != "success":
                continue
            prompts_by_platform[o.platform].add(o.prompt.prompt)
            url = getattr(o, "conversation_url", "") or ""
            if url:
                urls_by_platform[o.platform].append(url)
        for platform, prompts in prompts_by_platform.items():
            platform_tasks[platform] = (sorted(prompts), urls_by_platform.get(platform, []))

        if not platform_tasks:
            return

        self.console.print("[bold cyan]正在清理各平台跑测对话…[/bold cyan]")
        try:
            reports = clean_all(platform_tasks, auto_clean_enabled=self.settings.auto_clean_chats)
        except Exception as exc:  # noqa: BLE001 - isolate platform failures and preserve the run summary
            logger.warning(f"对话清理整体异常（不影响本轮结果）: {exc}")
            return
        for r in reports:
            if r.matched == 0 and not r.failed_titles:
                self.console.print(f"  [dim]✓[/dim] [{r.platform}] 无需清理")
            elif r.ok:
                self.console.print(
                    f"  [green]✓[/green] [{r.platform}] 已删除 {r.deleted} 条跑测对话"
                )
            else:
                self.console.print(
                    f"  [yellow]⚠[/yellow] [{r.platform}] 删除 {r.deleted} 条，"
                    f"失败 {len(r.failed_titles)} 条（下轮自动补删）："
                    f"{'、'.join(r.failed_titles[:3])}"
                )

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
        except Exception as exc:  # noqa: BLE001 - isolate platform failures and preserve the run summary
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

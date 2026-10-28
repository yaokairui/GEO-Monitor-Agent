"""网页端采集器基类：附身常驻自动化浏览器（真实 Chrome + CDP）。

浏览器由 `scripts/browser.py start` 启动（有头、真实 Chrome、调试端口 9333），
登录一次后长驻保存。采集时通过 connect_over_cdp 开新标签页对话，
对平台而言就是用户真实浏览器里的正常使用，风控识别概率极低。

公共流程：开标签页 → 定位输入框发问 → 等待回答生成结束 → 抽取正文与引用链接。
各平台子类只需实现选择器与页面细节。
"""

from __future__ import annotations

import threading
import time
from abc import abstractmethod
from typing import ClassVar

import requests
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from collectors.base import BaseCollector, CollectedSource, CollectResult
from core.computer_use_guard import ActionRisk, evaluate_step
from core.jev import JevClientError, build_questions, jev_evaluate
from scripts.browser import CDP_URL, attach_playwright

# 回答停止变化的静默时长（秒）：超过即认为生成完毕
_STABLE_SECONDS = 6
# 生成等待总上限（秒）
_MAX_WAIT_SECONDS = 300
# DOM 轮询间隔（秒）
_POLL_SECONDS = 1.5


class PartialCaptureError(TimeoutError):
    """达到生成时限，保留已捕获正文但不把它标记为完整。"""

    def __init__(self, body_answer: str):
        super().__init__("回答生成等待超时")
        self.body_answer = body_answer


class WebCollector(BaseCollector):
    """网页端采集器基类（CDP 附身模式）。"""

    platform = "Web"
    # 子类覆盖：登录页/主页地址
    home_url: str = ""
    # 子类覆盖：登录辅助的平台标识（与 scripts/browser.py PLATFORM_URLS 一致）
    profile_key: str = "web"

    # 同平台同一时刻只允许一个标签页在对话：多个线程并发往同一平台发问时，
    # 回答块计数（before/after）与「最后一个回答节点」的定位会互相串扰，
    # 把别人的回答当成自己的，导致错采/漏采。锁按子类各持一把（实例属性不共享）。
    _platform_locks: ClassVar[dict[type, threading.Lock]] = {}
    _locks_guard = threading.Lock()

    def __init__(self, headless: bool = True):
        super().__init__(api_key="", model=f"web:{self.profile_key}")
        self.headless = headless  # CDP 模式下无实际作用，保留兼容
        with WebCollector._locks_guard:
            cls = type(self)
            if cls not in WebCollector._platform_locks:
                WebCollector._platform_locks[cls] = threading.Lock()
            self._platform_lock = WebCollector._platform_locks[cls]

    @property
    def available(self) -> bool:
        """常驻浏览器在运行即视为可用（登录态在浏览器里，缺失时采集会明确报错）。"""
        try:
            # 环境里可能配了 HTTP_PROXY，本机调试端口必须直连（走代理会拿到 502）
            return requests.get(f"{CDP_URL}/json/version", timeout=2,
                                proxies={"http": None, "https": None}).ok
        except requests.RequestException:
            return False

    # ------------------------------------------------------------ 入口

    def collect(self, prompt: str, deep_mode: bool = False, web_search: bool = True) -> CollectResult:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = attach_playwright(pw)
            context = browser.contexts[0]
            page = context.new_page()
            try:
                with self._platform_lock:
                    capture_status, capture_error = "completed", ""
                    try:
                        answer, links = self._run(page, prompt, deep_mode, web_search)
                    except PartialCaptureError as exc:
                        answer, links = exc.body_answer, []
                        capture_status, capture_error = "partial", str(exc)
                    conversation_url = page.url
                    self._semantic_checkpoint(
                        page=page,
                        prompt=prompt,
                        step="after_platform_action",
                        intended_action="finish",
                        deterministic_complete=bool(answer) and capture_status == "completed",
                        allowed_routes=("finish", "retry", "codex_reasoning", "ask_user"),
                    )
            finally:
                page.close()
        # 页面 DOM 里的引用 <a> 不一定出现在正文文本中，转成 Markdown 链接
        # 追加到回答末尾，供 evaluator.extract_sources 统一提取
        body_answer = answer
        if links:
            md = "\n".join(f"- [{title or url}]({url})" for url, title in links)
            answer = f"{answer}\n\n【候选信源】\n{md}"
        return CollectResult(
            platform=self.platform,
            model=self.model,
            answer=answer,
            deep_mode=deep_mode,
            conversation_url=conversation_url,
            web_search=web_search,
            body_answer=body_answer,
            sources=[CollectedSource(url, title, "candidate") for url, title in links],
            capture_status=capture_status,
            capture_error=capture_error,
        )

    @abstractmethod
    def _run(self, page: Page, prompt: str, deep_mode: bool, web_search: bool) -> tuple[str, list[tuple[str, str]]]:
        """子类实现：驱动单页对话，返回 (回答正文, [(链接URL, 链接标题), ...])。

        web_search 对应词库「开启联网搜索」勾选：平台有显式联网开关时必须跟随；
        无开关的平台（豆包/Kimi 自主决定是否检索）可忽略该参数。
        """
        raise NotImplementedError

    # ------------------------------------------------------------ 公共工具

    @staticmethod
    def _semantic_checkpoint(
        *, page: Page, prompt: str, step: str, intended_action: str,
        allowed_routes: tuple[str, ...], deterministic_complete: bool = False
    ) -> None:
        """Run an optional structured Jev gate without exposing page internals.

        The default is disabled, so existing collectors retain their behavior.
        When enabled, Jev failures stop the action rather than bypassing safety.
        Platform-specific selectors remain inside each collector.
        """
        try:
            visible_text = (page.locator("body").inner_text(timeout=1_000) or "")[:1_000]
        except PlaywrightError:
            visible_text = ""
        state = {
            "task": prompt,
            "platform": page.url.split("/", 3)[2] if "://" in page.url else "",
            "current_page": page.url.split("?", 1)[0],
            "visible_ui": visible_text,
            "previous_action": intended_action,
            "workflow_state": {"step": step},
            "allowed_routes": list(allowed_routes),
        }
        results = jev_evaluate(state, build_questions(allowed_routes))
        if not results:
            return
        decision = evaluate_step(
            state=state,
            intended_action=intended_action,
            risk=ActionRisk.NORMAL,
            jev_results=results,
            deterministic_complete=deterministic_complete,
            allowed_routes=set(allowed_routes),
        )
        if not decision.allowed:
            raise JevClientError(f"Computer Use checkpoint denied: {decision.route}/{decision.reason}")

    @staticmethod
    def open_home(page: Page, url: str, wait_text: str = "") -> None:
        """打开站点首页并等待关键元素出现。"""
        page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        if wait_text:
            page.wait_for_selector(wait_text, timeout=60_000)

    @staticmethod
    def wait_answer_stable(get_text) -> str:
        """轮询回答文本直到连续静默或超时，返回最终文本。

        get_text: 无参函数，返回当前回答全文（生成中也会持续变长）。
        """
        deadline = time.monotonic() + _MAX_WAIT_SECONDS
        last_text, stable_since = "", None
        while time.monotonic() < deadline:
            text = get_text() or ""
            if text and text == last_text:
                if stable_since and time.monotonic() - stable_since >= _STABLE_SECONDS:
                    return text.strip()
                stable_since = stable_since or time.monotonic()
            else:
                last_text, stable_since = text, None
            time.sleep(_POLL_SECONDS)
        raise PartialCaptureError(last_text.strip())

    @staticmethod
    def is_login_page(page: Page, login_marker_selector: str) -> bool:
        """检测当前是否停在登录界面。"""
        try:
            page.wait_for_selector(login_marker_selector, timeout=5_000)
            return True
        except PlaywrightTimeoutError:
            return False

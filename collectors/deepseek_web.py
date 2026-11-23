"""DeepSeek 网页版采集器（chat.deepseek.com，CDP 附身常驻 Chrome）。

页面结构（2026-09 勘察）：
- 输入框: textarea（placeholder「给 DeepSeek 发送消息」），回车发送
- AI 回答: .ds-markdown.ds-assistant-message-main-content（最后一个）
- 深度思考: .ds-toggle-button 文本「深度思考」，aria-pressed / --activated 类切换
- 智能搜索（联网）: 同类开关，跟随词库「开启联网搜索」勾选；开启后右侧滑出
  「搜索结果」面板（f8f8f8 侧栏），内含本次联网引用的全部网页卡片（标题+来源+链接）
- 每条 Prompt 从首页新会话发起，回答 URL 形如 /a/chat/s/{uuid}
"""

from __future__ import annotations

import threading
import time

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page

from collectors.base import CollectResult
from collectors.web_base import (
    _MAX_WAIT_SECONDS,
    _POLL_SECONDS,
    PartialCaptureError,
    WebCollector,
)


class DeepSeekWebCollector(WebCollector):
    platform = "DeepSeek"
    implementation_id = "deepseek-web/v1"
    home_url = "https://chat.deepseek.com/"
    profile_key = "deepseek"

    COMPOSER = "textarea"
    ANSWER = ".ds-markdown.ds-assistant-message-main-content"
    THINK_TOGGLE_TEXT = "深度思考"
    SEARCH_TOGGLE_TEXT = "智能搜索"

    def __init__(self, headless: bool = True):
        super().__init__(headless=headless)
        self._effective_config_context = threading.local()

    def collect(
        self, prompt: str, deep_mode: bool = False, web_search: bool = True
    ) -> CollectResult:
        self._effective_config_context.modes = None
        try:
            result = super().collect(prompt, deep_mode=deep_mode, web_search=web_search)
        except Exception:
            self._effective_config_context.modes = None
            raise
        modes = self._effective_config_context.modes
        self._effective_config_context.modes = None
        if modes is not None:
            result.effective_deep_mode, result.effective_web_search = modes
        result.effective_model = None
        result.collector_implementation_id = self.implementation_id
        return result

    def _run(
        self, page: Page, prompt: str, deep_mode: bool, web_search: bool = True
    ) -> tuple[str, list[tuple[str, str]]]:
        # 从首页新会话发起，保证每条 Prompt 独立会话
        page.goto(self.home_url, wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(3_000)
        self._semantic_checkpoint(
            page=page,
            prompt=prompt,
            step="observed_home",
            intended_action="computer_action",
            allowed_routes=("computer_action", "retry", "ask_user"),
        )

        effective_deep_mode = self._set_toggle(page, self.THINK_TOGGLE_TEXT, deep_mode)
        # 智能搜索 = 联网开关：跟随词库「开启联网搜索」，开启后才会产生引用信源
        effective_web_search = self._set_toggle(
            page, self.SEARCH_TOGGLE_TEXT, web_search
        )
        self._effective_config_context.modes = (
            effective_deep_mode,
            effective_web_search,
        )

        before = page.locator(self.ANSWER).count()
        ta = page.locator(self.COMPOSER).first
        ta.click()
        ta.fill(prompt)
        self._semantic_checkpoint(
            page=page,
            prompt=prompt,
            step="input_ready",
            intended_action="computer_action",
            allowed_routes=("computer_action", "retry", "ask_user"),
        )
        sent = False
        for _ in range(3):  # 回车偶发被吞，重试
            page.keyboard.press("Enter")
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if page.locator(self.ANSWER).count() > before:
                    sent = True
                    break
                page.wait_for_timeout(1_000)
            if sent:
                break
            page.wait_for_timeout(2_000)
        if not sent:
            raise RuntimeError("DeepSeek 发送失败：重试 3 次仍未出现回答块")
        self._semantic_checkpoint(
            page=page,
            prompt=prompt,
            step="submitted",
            intended_action="computer_action",
            allowed_routes=("computer_action", "retry", "codex_reasoning", "ask_user"),
        )

        text = self._wait_answer(page)
        body, links = self._extract_last(page)
        # 联网引用有两处：回答正文的引用角标 a[href]，以及右侧「搜索结果」侧栏
        # （含全部被检索网页卡片，信息比正文角标更全）。两处合并去重。
        if web_search:
            links = self._extract_search_panel(page, links)
        return (body or text), links

    # ------------------------------------------------------------ 内部

    def _extract_search_panel(
        self, page: Page, links: list[tuple[str, str]]
    ) -> list[tuple[str, str]]:
        """抓取右侧「搜索结果」侧栏中的引用网页卡片；面板不存在时静默跳过。"""
        try:
            panel = page.locator("text=搜索结果").first
            panel.wait_for(state="visible", timeout=8_000)
        except PlaywrightError:
            return links
        seen = {u for u, _ in links}
        # 侧栏卡片：来源名 + 标题 + 摘要，外链在 a[href] 中
        for a in page.locator("a[href]").all():
            href = a.get_attribute("href") or ""
            if not href.startswith("http") or "deepseek" in href or href in seen:
                continue
            seen.add(href)
            links.append((href, (a.inner_text() or "").strip()))
        return links

    def _set_toggle(self, page: Page, label: str, want_on: bool) -> bool | None:
        """设置开关并在可读取的 aria 状态确认后返回实际状态。"""
        buttons = page.locator(".ds-toggle-button", has_text=label)
        if buttons.count() == 0:
            return None
        btn = buttons.first
        actual = self._toggle_state(btn)
        if actual is None:
            return None
        if actual != want_on:
            btn.click()
            page.wait_for_timeout(800)
            actual = self._toggle_state(btn)
        return actual

    @staticmethod
    def _toggle_state(button) -> bool | None:
        pressed = button.get_attribute("aria-pressed")
        if pressed == "true":
            return True
        if pressed == "false":
            return False
        if "--activated" in (button.get_attribute("class") or ""):
            return True
        return None

    def _wait_answer(self, page: Page) -> str:
        """轮询最后一个回答文本，连续静默 6 秒视为完成。"""
        deadline = time.monotonic() + _MAX_WAIT_SECONDS
        last, stable_since = "", None
        while time.monotonic() < deadline:
            text = ""
            nodes = page.locator(self.ANSWER)
            if nodes.count() > 0:
                text = (nodes.last.inner_text() or "").strip()
            if text and text == last:
                stable_since = stable_since or time.monotonic()
                if time.monotonic() - stable_since >= 6:
                    return text
            else:
                last, stable_since = text, None
            page.wait_for_timeout(int(_POLL_SECONDS * 1000))
        raise PartialCaptureError(last)

    def _extract_last(self, page: Page) -> tuple[str, list[tuple[str, str]]]:
        nodes = page.locator(self.ANSWER)
        if nodes.count() == 0:
            return "", []
        node = nodes.last
        text = (node.inner_text() or "").strip()
        links: list[tuple[str, str]] = []
        seen: set[str] = set()
        for a in node.locator("a[href]").all():
            href = a.get_attribute("href") or ""
            if not href.startswith("http") or "deepseek" in href or href in seen:
                continue
            seen.add(href)
            links.append((href, (a.inner_text() or "").strip()))
        return text, links

"""通义千问网页版采集器（www.qianwen.com，CDP 附身常驻 Chrome）。

页面结构（2026-09 实测）：
- 输入框: [contenteditable='true']（首页与会话页均存在），回车发送
- 发送后跳转会话页 /chat/{uuid}
- AI 回答: .markdown-pc-special-class（最后一个为最新回答）
- 引用链接不在回答正文内，而在回答块尾部的「N篇来源」引用区
  （[class*='message-select-wrapper-answer'] 内 a[href^='http'] 圆角卡片）
- 深度思考/联网开关未定位到显式按钮（tailwind 动态类名），v1 使用页面默认行为，
  deep_mode/web_search 仅作标记记录；千问默认会自主联网检索（实测参考 8 篇资料）
"""

from __future__ import annotations

import time

from playwright.sync_api import Page

from collectors.web_base import (
    _MAX_WAIT_SECONDS,
    _POLL_SECONDS,
    PartialCaptureError,
    WebCollector,
)


class QianwenWebCollector(WebCollector):
    platform = "千问"
    home_url = "https://www.qianwen.com/"
    profile_key = "qianwen"

    COMPOSER = "[contenteditable='true']"
    ANSWER = ".markdown-pc-special-class"
    ANSWER_WRAPPER = "[class*='message-select-wrapper-answer']"

    def _run(self, page: Page, prompt: str, deep_mode: bool, web_search: bool = True) -> tuple[str, list[tuple[str, str]]]:
        # 从首页新会话发起，保证每条 Prompt 独立会话
        page.goto(self.home_url, wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(3_000)
        self._semantic_checkpoint(page=page, prompt=prompt, step="observed_home", intended_action="computer_action", allowed_routes=("computer_action", "retry", "ask_user"))

        before = page.locator(self.ANSWER).count()
        comp = page.locator(self.COMPOSER).first
        comp.click()
        comp.type(prompt, delay=15)
        self._semantic_checkpoint(page=page, prompt=prompt, step="input_ready", intended_action="computer_action", allowed_routes=("computer_action", "retry", "ask_user"))
        page.wait_for_timeout(500)
        sent = False
        for _ in range(3):  # 回车偶发被吞，重试
            page.keyboard.press("Enter")
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if page.locator(self.ANSWER).count() > before or "/chat/" in page.url:
                    sent = True
                    break
                page.wait_for_timeout(1_000)
            if sent:
                break
            page.wait_for_timeout(2_000)
        if not sent:
            raise RuntimeError("千问发送失败：重试 3 次仍未出现回答块")
        self._semantic_checkpoint(page=page, prompt=prompt, step="submitted", intended_action="computer_action", allowed_routes=("computer_action", "retry", "codex_reasoning", "ask_user"))

        text = self._wait_answer(page)
        body, links = self._extract_last(page)
        return (body or text), links

    # ------------------------------------------------------------ 内部

    def _wait_answer(self, page: Page) -> str:
        """轮询最后一个回答文本，连续静默 8 秒视为完成。"""
        deadline = time.monotonic() + _MAX_WAIT_SECONDS
        last, stable_since = "", None
        while time.monotonic() < deadline:
            text = ""
            nodes = page.locator(self.ANSWER)
            if nodes.count() > 0:
                text = (nodes.last.inner_text() or "").strip()
            if text and text == last:
                stable_since = stable_since or time.monotonic()
                if time.monotonic() - stable_since >= 8:
                    return text
            else:
                last, stable_since = text, None
            page.wait_for_timeout(int(_POLL_SECONDS * 1000))
        raise PartialCaptureError(last)

    def _extract_last(self, page: Page) -> tuple[str, list[tuple[str, str]]]:
        nodes = page.locator(self.ANSWER)
        if nodes.count() == 0:
            return "", []
        text = (nodes.last.inner_text() or "").strip()
        links: list[tuple[str, str]] = []
        seen: set[str] = set()
        # 引用区在回答块尾部「N篇来源」，扫描最后一个回答 wrapper 内全部外链
        wrappers = page.locator(self.ANSWER_WRAPPER)
        if wrappers.count() > 0:
            for a in wrappers.last.locator("a[href]").all():
                href = a.get_attribute("href") or ""
                if not href.startswith("http") or "qianwen.com" in href or href in seen:
                    continue
                seen.add(href)
                links.append((href, (a.inner_text() or "").strip()))
        return text, links

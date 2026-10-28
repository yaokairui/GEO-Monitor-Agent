"""Kimi 网页版采集器（www.kimi.com，CDP 附身常驻 Chrome）。

页面结构（2026-09 勘察）：
- 输入框: div.chat-input-editor（tiptap contenteditable），回车发送
- 会话消息: div.segment-content；用户消息短且含「编辑 复制 分享」，
  AI 回答为最后一个长文本 segment-content（回答期间含「搜索…/思考」过程段，
  完成后合并为最终回答），引用链接在其 a[href] 中
- 每条 Prompt 从首页新会话发起，回答 URL 形如 /chat/{uuid}
- 联网开关藏于二级菜单，Kimi 会根据问题自主决定是否联网，
  v1 使用页面默认行为，deep_mode 仅作标记记录。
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


class KimiWebCollector(WebCollector):
    platform = "Kimi"
    home_url = "https://www.kimi.com/"
    profile_key = "kimi"

    COMPOSER = "div.chat-input-editor"
    SEGMENT = "div.segment-content"

    def _run(self, page: Page, prompt: str, deep_mode: bool, web_search: bool = True) -> tuple[str, list[tuple[str, str]]]:
        # 从首页新会话发起
        page.goto(self.home_url, wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(3_000)
        self._semantic_checkpoint(page=page, prompt=prompt, step="observed_home", intended_action="computer_action", allowed_routes=("computer_action", "retry", "ask_user"))

        before = page.locator(self.SEGMENT).count()
        comp = page.locator(self.COMPOSER).first
        comp.click()
        comp.type(prompt, delay=15)
        self._semantic_checkpoint(page=page, prompt=prompt, step="input_ready", intended_action="computer_action", allowed_routes=("computer_action", "retry", "ask_user"))
        page.wait_for_timeout(400)
        sent = False
        for _ in range(3):  # 回车偶发被吞，重试
            page.keyboard.press("Enter")
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if page.locator(self.SEGMENT).count() > before:
                    sent = True
                    break
                page.wait_for_timeout(1_000)
            if sent:
                break
            page.wait_for_timeout(2_000)
        if not sent:
            raise RuntimeError("Kimi 发送失败：重试 3 次仍未出现消息段")
        self._semantic_checkpoint(page=page, prompt=prompt, step="submitted", intended_action="computer_action", allowed_routes=("computer_action", "retry", "codex_reasoning", "ask_user"))

        text = self._wait_answer(page)
        body, links = self._extract_last(page)
        return (body or text), links

    # ------------------------------------------------------------ 内部

    def _answer_locator(self, page: Page):
        """最后一个长文本 AI 回答段（长度阈值排除用户消息与搜索过程片段）。"""
        segs = page.locator(self.SEGMENT)
        for i in range(segs.count() - 1, -1, -1):
            node = segs.nth(i)
            if len((node.inner_text() or "").strip()) >= 200:
                return node
        return None

    def _wait_answer(self, page: Page) -> str:
        """轮询 AI 回答文本，连续静默 8 秒视为完成（Kimi 生成中会插入搜索过程段）。"""
        deadline = time.monotonic() + _MAX_WAIT_SECONDS
        last, stable_since = "", None
        while time.monotonic() < deadline:
            node = self._answer_locator(page)
            text = (node.inner_text() or "").strip() if node else ""
            if text and text == last:
                stable_since = stable_since or time.monotonic()
                if time.monotonic() - stable_since >= 8:
                    return text
            else:
                last, stable_since = text, None
            page.wait_for_timeout(int(_POLL_SECONDS * 1000))
        raise PartialCaptureError(last)

    def _extract_last(self, page: Page) -> tuple[str, list[tuple[str, str]]]:
        node = self._answer_locator(page)
        if node is None:
            return "", []
        text = (node.inner_text() or "").strip()
        links: list[tuple[str, str]] = []
        seen: set[str] = set()
        for a in node.locator("a[href]").all():
            href = a.get_attribute("href") or ""
            if not href.startswith("http") or "kimi.com" in href or href in seen:
                continue
            seen.add(href)
            links.append((href, (a.inner_text() or "").strip()))
        return text, links

"""DeepSeek 网页版采集器（chat.deepseek.com，CDP 附身常驻 Chrome）。

页面结构（2026-09 勘察）：
- 输入框: textarea（placeholder「给 DeepSeek 发送消息」），回车发送
- AI 回答: .ds-markdown.ds-assistant-message-main-content（最后一个）
- 深度思考: .ds-toggle-button 文本「深度思考」，aria-pressed / --activated 类切换
- 智能搜索: 同类开关「智能搜索」（联网），deep_mode 时一并开启以获取引用链接
- 每条 Prompt 从首页新会话发起，回答 URL 形如 /a/chat/s/{uuid}
"""

from __future__ import annotations

import time

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

from collectors.web_base import _MAX_WAIT_SECONDS, _POLL_SECONDS, WebCollector


class DeepSeekWebCollector(WebCollector):
    platform = "DeepSeek"
    home_url = "https://chat.deepseek.com/"
    profile_key = "deepseek"

    COMPOSER = "textarea"
    ANSWER = ".ds-markdown.ds-assistant-message-main-content"
    THINK_TOGGLE_TEXT = "深度思考"
    SEARCH_TOGGLE_TEXT = "智能搜索"

    def _run(self, page: Page, prompt: str, deep_mode: bool) -> tuple[str, list[tuple[str, str]]]:
        # 从首页新会话发起，保证每条 Prompt 独立会话
        page.goto(self.home_url, wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(3_000)

        self._set_toggle(page, self.THINK_TOGGLE_TEXT, deep_mode)
        # 联网随深度思考档一起开，回答里出现引用链接的概率更高
        self._set_toggle(page, self.SEARCH_TOGGLE_TEXT, deep_mode)

        before = page.locator(self.ANSWER).count()
        ta = page.locator(self.COMPOSER).first
        ta.click()
        ta.fill(prompt)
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

        text = self._wait_answer(page)
        body, links = self._extract_last(page)
        return (body or text), links

    # ------------------------------------------------------------ 内部

    def _set_toggle(self, page: Page, label: str, want_on: bool) -> None:
        """按文本定位 ds-toggle-button 开关并确保目标状态。"""
        buttons = page.locator(".ds-toggle-button", has_text=label)
        if buttons.count() == 0:
            return
        btn = buttons.first
        is_on = btn.get_attribute("aria-pressed") == "true" or "--activated" in (
            btn.get_attribute("class") or ""
        )
        if is_on != want_on:
            btn.click()
            page.wait_for_timeout(800)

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
        return last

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

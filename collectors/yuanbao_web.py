"""腾讯元宝网页版采集器（yuanbao.tencent.com，CDP 附身常驻 Chrome）。

页面结构（2026-09 实测）：
- 输入框: div.ql-editor（Quill 富文本 contenteditable），回车发送
- AI 回答: div.hyc-common-markdown（最后一个）
- 引用链接: 回答末尾「源」按钮点开右侧「引用来源」侧栏（agent-dialogue-references），
  每条引用是 .hyc-common-markdown__ref_card，无 <a> 标签，
  URL 在 data-url 属性、标题在其内 h4 文本
- 登录态由 scripts/browser.py login yuanbao 保存；未登录时输入框不可见
- 元宝默认联网检索（AI 搜索问答均带引用），deep_mode/web_search 仅作标记记录
"""

from __future__ import annotations

import logging
import time

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page

from collectors.web_base import (
    _MAX_WAIT_SECONDS,
    _POLL_SECONDS,
    PartialCaptureError,
    WebCollector,
)


class YuanbaoWebCollector(WebCollector):
    platform = "元宝"
    home_url = "https://yuanbao.tencent.com/chat/naqiviat/chat"
    profile_key = "yuanbao"

    COMPOSER = "div.ql-editor"                   # Quill 富文本输入区
    ANSWER = "div.hyc-common-markdown"          # AI 回答 markdown 容器
    LOGIN_MARKER = "text=登录"                   # 未登录时页面出现「登录」

    def _run(self, page: Page, prompt: str, deep_mode: bool, web_search: bool = True) -> tuple[str, list[tuple[str, str]]]:
        if "yuanbao.tencent.com" not in page.url:
            page.goto(self.home_url, wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_timeout(3_000)
        self._semantic_checkpoint(page=page, prompt=prompt, step="observed_home", intended_action="computer_action", allowed_routes=("computer_action", "retry", "ask_user"))

        before = page.locator(self.ANSWER).count()
        comp = page.locator(self.COMPOSER).first
        comp.click()
        # Quill 富文本：直接键入，避免 innerHTML 注入
        comp.type(prompt, delay=15)
        self._semantic_checkpoint(page=page, prompt=prompt, step="input_ready", intended_action="computer_action", allowed_routes=("computer_action", "retry", "ask_user"))
        page.wait_for_timeout(500)
        sent = False
        for _ in range(3):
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
            raise RuntimeError("元宝发送失败：重试 3 次仍未出现回答块")
        self._semantic_checkpoint(page=page, prompt=prompt, step="submitted", intended_action="computer_action", allowed_routes=("computer_action", "retry", "codex_reasoning", "ask_user"))

        text = self._wait_answer(page)
        body, links = self._extract_last(page)
        # 元宝「引用来源」侧栏可能未自动展开：点击回答末尾「源」按钮触发渲染
        self._open_references(page)
        links = self._extract_reference_cards(page, links)
        return (body or text), links

    # ------------------------------------------------------------ 内部

    def _open_references(self, page: Page) -> None:
        """回答完成后若引用侧栏未渲染，点「源」按钮展开（无按钮则静默跳过）。"""
        if page.locator(".hyc-common-markdown__ref_card").count() > 0:
            return
        try:
            btn = page.get_by_text("源", exact=True).first
            if btn.count() > 0:
                btn.click()
                page.wait_for_timeout(2_000)
        except PlaywrightError as exc:
            logging.getLogger(__name__).warning("无法展开元宝参考来源面板: %s", exc)

    def _extract_reference_cards(self, page: Page, links: list[tuple[str, str]]) -> list[tuple[str, str]]:
        """抓取引用侧栏卡片（URL 在 data-url、标题在卡内 h4），与正文链接合并去重。"""
        seen = {u for u, _ in links}
        cards = page.locator(".hyc-common-markdown__ref_card")
        for i in range(cards.count()):
            card = cards.nth(i)
            href = card.get_attribute("data-url") or ""
            if not href.startswith("http") or href in seen:
                continue
            seen.add(href)
            title = ""
            h4 = card.locator("h4").first
            if h4.count() > 0:
                title = (h4.inner_text() or "").strip()
            links.append((href, title))
        return links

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
        # 回答正文的引用角标 a[href]（部分回答带）
        for a in node.locator("a[href]").all():
            href = a.get_attribute("href") or ""
            if not href.startswith("http") or "tencent.com" in href or href in seen:
                continue
            seen.add(href)
            links.append((href, (a.inner_text() or "").strip()))
        # 「引用来源」侧栏卡片：URL 在 data-url、标题在卡内 h4（无 <a> 标签）
        cards = page.locator(".hyc-common-markdown__ref_card")
        for i in range(cards.count()):
            card = cards.nth(i)
            href = card.get_attribute("data-url") or ""
            if not href.startswith("http") or href in seen:
                continue
            seen.add(href)
            title = ""
            h4 = card.locator("h4").first
            if h4.count() > 0:
                title = (h4.inner_text() or "").strip()
            links.append((href, title))
        return text, links

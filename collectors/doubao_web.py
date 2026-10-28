"""豆包网页版采集器（doubao.com，真实 Chrome + 持久登录态）。

页面结构（2026-09 勘察）：
- 输入框: div.tiptap.ProseMirror（回车发送，发送后跳转 /chat/{id}）
- 消息块: [data-message-id]；用户消息含 justify-end，AI 回答为 grid 布局块
- AI 正文: 块内 .md-box-root；引用链接为块内 a[href]（联网命中时出现）
- 每条 Prompt 新建独立会话，不读取用户既有会话
- 深度思考/联网开关未在当前版页面中定位到（藏在二级菜单），
  v1 使用页面默认行为（豆包会按需自动联网并在回答中给引用），
  deep_mode 仅作为标记记录，不改变页面操作。
"""

from __future__ import annotations

import time

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from collectors.web_base import (
    _MAX_WAIT_SECONDS,
    _POLL_SECONDS,
    PartialCaptureError,
    WebCollector,
)


class DoubaoWebCollector(WebCollector):
    platform = "豆包"
    home_url = "https://www.doubao.com/chat/"
    profile_key = "doubao"

    COMPOSER = "div.tiptap.ProseMirror"
    MESSAGE = "[data-message-id]"
    USER_MARK = "justify-end"
    BODY = ".md-box-root"

    def _run(self, page: Page, prompt: str, deep_mode: bool, web_search: bool = True) -> tuple[str, list[tuple[str, str]]]:
        # 未在豆包页面（首次打开）→ 回首页；在历史会话页 → 回首页，保证新会话隔离
        if "doubao.com" not in page.url or page.url.rstrip("/").split("/")[-1].isdigit():
            page.goto(self.home_url, wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_timeout(3_000)
        self._semantic_checkpoint(page=page, prompt=prompt, step="observed_home", intended_action="computer_action", allowed_routes=("computer_action", "retry", "ask_user"))
        before_count = page.locator(self.MESSAGE).count()
        composer = page.locator(self.COMPOSER).first
        composer.click()
        # tiptap 富文本：直接键入，避免 innerHTML 注入
        composer.type(prompt, delay=15)
        self._semantic_checkpoint(page=page, prompt=prompt, step="input_ready", intended_action="computer_action", allowed_routes=("computer_action", "retry", "ask_user"))
        page.wait_for_timeout(500)
        # 回车偶发被输入法/焦点吞掉：校验输入框已清空（发送成功后 tiptap 会清空），
        # 否则再按一次，最多 3 次
        for _ in range(3):
            page.keyboard.press("Enter")
            deadline = time.monotonic() + 20
            sent = False
            while time.monotonic() < deadline:
                try:
                    if page.locator(self.MESSAGE).count() > before_count:
                        sent = True
                        break
                except PlaywrightTimeoutError:
                    pass
                page.wait_for_timeout(1_000)
            if sent:
                break
            page.wait_for_timeout(2_000)
        else:
            raise RuntimeError("豆包发送失败：重试 3 次仍未检测到新消息块")
        self._semantic_checkpoint(page=page, prompt=prompt, step="submitted", intended_action="computer_action", allowed_routes=("computer_action", "retry", "codex_reasoning", "ask_user"))

        # 等最后一个 AI 回答稳定
        last_text = self._wait_last_answer(page)
        body, links = self._extract_last_answer(page)
        if not body:
            body = last_text
        # 豆包联网检索的引用收纳在「搜索 N 个关键词，参考 M 篇资料」折叠面板里，
        # 展开后才有外链；未展开时回答正文的 a[href] 往往只有站内跳转
        links = self._expand_search_panel(page, links)
        return body, links

    # ------------------------------------------------------------ 内部

    def _expand_search_panel(self, page: Page, links: list[tuple[str, str]]) -> list[tuple[str, str]]:
        """尝试展开搜索资料面板并合并外链；面板不存在时静默跳过。"""
        try:
            panel = page.locator("text=篇资料").first
            panel.wait_for(state="visible", timeout=4_000)
            panel.click()
            page.wait_for_timeout(3_000)
        except PlaywrightError:
            return links
        seen = {u for u, _ in links}
        for a in page.locator("a[href]").all():
            href = a.get_attribute("href") or ""
            if not href.startswith("http") or "doubao.com" in href or href in seen:
                continue
            seen.add(href)
            links.append((href, (a.inner_text() or "").strip()))
        return links

    def _answer_locator(self, page: Page):
        """最后一个 AI 回答块的正文定位器（排除用户消息）。"""
        messages = page.locator(self.MESSAGE)
        for i in range(messages.count() - 1, -1, -1):
            node = messages.nth(i)
            cls = node.get_attribute("class") or ""
            if self.USER_MARK not in cls:
                return node
        return None

    def _wait_last_answer(self, page: Page) -> str:
        """轮询最后一个 AI 回答文本，连续静默 6 秒视为生成完成。"""
        deadline = time.monotonic() + _MAX_WAIT_SECONDS
        last, stable_since = "", None
        while time.monotonic() < deadline:
            node = self._answer_locator(page)
            text = ""
            if node:
                body = node.locator(self.BODY).first
                if body.count() > 0:
                    text = (body.inner_text() or "").strip()
            if text and text == last:
                stable_since = stable_since or time.monotonic()
                if time.monotonic() - stable_since >= 6:
                    return text
            else:
                last, stable_since = text, None
            page.wait_for_timeout(int(_POLL_SECONDS * 1000))
        raise PartialCaptureError(last)

    def _extract_last_answer(self, page: Page) -> tuple[str, list[tuple[str, str]]]:
        node = self._answer_locator(page)
        if node is None:
            return "", []
        body = node.locator(self.BODY).first
        text = (body.inner_text() or "").strip() if body.count() > 0 else ""
        links: list[tuple[str, str]] = []
        seen: set[str] = set()
        for a in node.locator("a[href]").all():
            href = a.get_attribute("href") or ""
            if not href.startswith("http") or "doubao.com" in href or href in seen:
                continue
            seen.add(href)
            links.append((href, (a.inner_text() or "").strip()))
        return text, links

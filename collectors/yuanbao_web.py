"""腾讯元宝网页版采集器（yuanbao.tencent.com，CDP 附身常驻 Chrome）。

页面结构（2026-09 勘察，选择器待首跑核对）：
- 输入框: textarea.hyc-input（回车或点击发送按钮）
- 消息区: div.agent-chat__bubble 也有 hyc-component 风格类，AI 回答为 markdown 容器
- 深度思考/联网: 页面顶部切换按钮（DeepSeek R1 / T1 模型切换即深度思考档）
- 每条 Prompt 从首页新会话发起；登录态由 scripts/browser.py login yuanbao 保存
"""

from __future__ import annotations

import time

from playwright.sync_api import Page

from collectors.web_base import _MAX_WAIT_SECONDS, _POLL_SECONDS, WebCollector


class YuanbaoWebCollector(WebCollector):
    platform = "元宝"
    home_url = "https://yuanbao.tencent.com/chat/naqiviat/chat"
    profile_key = "yuanbao"

    COMPOSER = "textarea"
    ANSWER = "div.hyc-common-markdown"          # AI 回答 markdown 容器
    LOGIN_MARKER = "text=登录"                   # 未登录时页面出现「登录」

    def _run(self, page: Page, prompt: str, deep_mode: bool) -> tuple[str, list[tuple[str, str]]]:
        if "yuanbao.tencent.com" not in page.url:
            page.goto(self.home_url, wait_until="domcontentloaded", timeout=60_000)
            page.wait_for_timeout(3_000)

        before = page.locator(self.ANSWER).count()
        ta = page.locator(self.COMPOSER).first
        ta.click()
        ta.fill(prompt)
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

        text = self._wait_answer(page)
        body, links = self._extract_last(page)
        return (body or text), links

    # ------------------------------------------------------------ 内部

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
            if not href.startswith("http") or "tencent.com" in href or href in seen:
                continue
            seen.add(href)
            links.append((href, (a.inner_text() or "").strip()))
        return text, links

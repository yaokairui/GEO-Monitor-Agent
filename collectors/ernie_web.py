"""百度文心（wenxin.baidu.com AI 搜索）网页版采集器，CDP 附身常驻 Chrome。

页面结构（2026-09 实测）：
- 输入框: textarea（placeholder 为今日热点文案），回车发送
- 发送后跳转 /search/{id} 会话页，AI 回答流式渲染在
  [class*='_chat-container-main-stream']（hash 类名，用 contains 匹配）
- 回答正文: 同容器内文本（含开头「共参考 N 篇资料」引用区）
- 引用链接: 无 <a> 标签！每条引用是 li._reference-item_*，URL 藏在
  data-long-press-ext-info 属性的 JSON 里（{"link": ..., "linkTitle": ...}）
- 深度思考/联网开关: 未定位到显式按钮，文心 AI 搜索默认联网；
  deep_mode/web_search 仅作标记记录。
- 文心正文自带「来源平台-标题」后缀（如「-搜狐新闻」），信源平台分类由
  evaluator 按域名判定，无需额外处理。
"""

from __future__ import annotations

import json
import time

from playwright.sync_api import Page

from collectors.web_base import (
    _MAX_WAIT_SECONDS,
    _POLL_SECONDS,
    PartialCaptureError,
    WebCollector,
)


class ErnieWebCollector(WebCollector):
    platform = "文心一言"
    home_url = "https://wenxin.baidu.com/"
    profile_key = "ernie"

    COMPOSER = "textarea"
    STREAM = "[class*='_chat-container-main-stream']"
    REFERENCE_ITEM = "[class*='_reference-item_']"
    REF_DATA_ATTR = "data-long-press-ext-info"

    def _run(self, page: Page, prompt: str, deep_mode: bool, web_search: bool = True) -> tuple[str, list[tuple[str, str]]]:
        # 从首页新会话发起，保证每条 Prompt 独立会话
        page.goto(self.home_url, wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(3_000)
        self._semantic_checkpoint(page=page, prompt=prompt, step="observed_home", intended_action="computer_action", allowed_routes=("computer_action", "retry", "ask_user"))

        before = page.locator(self.STREAM).count()
        ta = page.locator(self.COMPOSER).first
        ta.click()
        ta.fill(prompt)
        self._semantic_checkpoint(page=page, prompt=prompt, step="input_ready", intended_action="computer_action", allowed_routes=("computer_action", "retry", "ask_user"))
        page.wait_for_timeout(500)
        sent = False
        for _ in range(3):  # 回车偶发被吞，重试
            page.keyboard.press("Enter")
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if page.locator(self.STREAM).count() > before or "/search/" in page.url:
                    sent = True
                    break
                page.wait_for_timeout(1_000)
            if sent:
                break
            page.wait_for_timeout(2_000)
        if not sent:
            raise RuntimeError("文心发送失败：重试 3 次仍未进入会话页")
        self._semantic_checkpoint(page=page, prompt=prompt, step="submitted", intended_action="computer_action", allowed_routes=("computer_action", "retry", "codex_reasoning", "ask_user"))

        text = self._wait_answer(page)
        body, links = self._extract_last(page)
        return (body or text), links

    # ------------------------------------------------------------ 内部

    def _wait_answer(self, page: Page) -> str:
        """轮询 stream 容器文本，连续静默 8 秒视为完成。"""
        deadline = time.monotonic() + _MAX_WAIT_SECONDS
        last, stable_since = "", None
        while time.monotonic() < deadline:
            text = ""
            nodes = page.locator(self.STREAM)
            if nodes.count() > 0:
                text = (nodes.first.inner_text() or "").strip()
            if text and text == last:
                stable_since = stable_since or time.monotonic()
                if time.monotonic() - stable_since >= 8:
                    return text
            else:
                last, stable_since = text, None
            page.wait_for_timeout(int(_POLL_SECONDS * 1000))
        raise PartialCaptureError(last)

    def _extract_last(self, page: Page) -> tuple[str, list[tuple[str, str]]]:
        nodes = page.locator(self.STREAM)
        if nodes.count() == 0:
            return "", []
        text = (nodes.first.inner_text() or "").strip()
        links: list[tuple[str, str]] = []
        seen: set[str] = set()
        items = page.locator(self.REFERENCE_ITEM)
        for i in range(items.count()):
            raw = items.nth(i).get_attribute(self.REF_DATA_ATTR) or ""
            try:
                info = json.loads(raw)
            except ValueError:
                continue
            url, title = info.get("link") or "", (info.get("linkTitle") or "").strip()
            if not url.startswith("http") or url in seen:
                continue
            seen.add(url)
            links.append((url, title))
        return text, links

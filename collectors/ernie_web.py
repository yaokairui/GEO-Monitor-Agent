"""文心一言网页版采集器（yiyan.baidu.com / wenxin.baidu.com，CDP 附身常驻 Chrome）。

选择器基于 2026-09 页面结构勘察后填充。
深度思考/联网：页面开关按钮，采集前按 deep_mode 切换（勘察后固化）。
"""

from __future__ import annotations

import time

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

from collectors.web_base import _MAX_WAIT_SECONDS, _POLL_SECONDS, WebCollector


class ErnieWebCollector(WebCollector):
    platform = "文心一言"
    home_url = "https://yiyan.baidu.com/"
    profile_key = "ernie"

    # ---- 页面结构（勘察后固化） ----
    COMPOSER = ""      # 输入框
    ANSWER = ""        # 回答容器
    THINK_TOGGLE = ""  # 深度思考开关
    SEARCH_TOGGLE = "" # 联网开关
    LOGIN_MARKER = ""  # 登录标志

    def _run(self, page: Page, prompt: str, deep_mode: bool) -> tuple[str, list[tuple[str, str]]]:
        raise NotImplementedError("等待 DOM 勘察后实现")

"""平台登录助手：打开有头浏览器完成人工登录，登录态持久化到 browser_profiles/<platform>。

用法：
    .venv/bin/python scripts/login.py doubao

成功判定：页面出现聊天输入框（textarea 或 contenteditable）且稳定存在。
超时 10 分钟未登录则以失败退出。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

PROJECT_ROOT = Path(__file__).resolve().parent.parent

PLATFORM_URLS = {
    "doubao": "https://www.doubao.com/chat/",
    "deepseek": "https://chat.deepseek.com/",
    "kimi": "https://www.kimi.com/",
    "yuanbao": "https://yuanbao.tencent.com/chat/naqiviat/chat",
    "qianwen": "https://www.tongyi.com/",
}

# 登录成功的标志：出现可输入的编辑区（各家聊天页通用）
_COMPOSER_SELECTOR = "textarea, [contenteditable='true']"


def wait_logged_in(page) -> bool:
    """轮询检测登录完成：页面不再有「登录」按钮（豆包未登录也显示输入框，
    不能以输入框判定），且保持 10 秒。"""
    stable_since = None
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        try:
            login_btn = page.get_by_role("button", name="登录", exact=True)
            logged_out = login_btn.count() > 0 and login_btn.first.is_visible()
            if not logged_out:
                stable_since = stable_since or time.monotonic()
                if time.monotonic() - stable_since >= 10:
                    return True
            else:
                stable_since = None
        except Exception:
            stable_since = None
        time.sleep(2)
    return False


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in PLATFORM_URLS:
        print(f"用法: {sys.argv[0]} <{'|'.join(PLATFORM_URLS)}>")
        return 2
    platform = sys.argv[1]
    profile_dir = PROJECT_ROOT / "browser_profiles" / platform
    profile_dir.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as pw:
        try:
            # 优先用本机真实 Chrome：指纹更真实，降低豆包等平台风控踢登录态的概率
            browser = pw.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                channel="chrome",
                headless=False,
                viewport={"width": 1440, "height": 900},
            )
        except Exception:
            browser = pw.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                headless=False,
                viewport={"width": 1440, "height": 900},
            )
        page = browser.pages[0] if browser.pages else browser.new_page()
        print(f"正在打开 {PLATFORM_URLS[platform]} ，请在窗口中完成登录（10 分钟超时）…")
        page.goto(PLATFORM_URLS[platform], wait_until="domcontentloaded", timeout=60_000)
        ok = wait_logged_in(page)
        browser.close()
    print("登录成功，状态已保存" if ok else "登录超时/未完成")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

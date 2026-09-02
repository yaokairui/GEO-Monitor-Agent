"""常驻自动化浏览器管理（真实 Chrome + CDP 调试端口）。

用法：
    .venv/bin/python scripts/browser.py start            # 启动常驻 Chrome（有头）
    .venv/bin/python scripts/browser.py login doubao     # 在常驻浏览器里打开登录页并等待登录完成
    .venv/bin/python scripts/browser.py status           # 查看是否在运行

采集器通过 http://127.0.0.1:9333 附身该浏览器开标签页采集。
有头 + 真实 Chrome + 长驻会话：对豆包等风控严格的平台最稳。
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import requests

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROFILE_DIR = PROJECT_ROOT / "browser_profiles" / "automation"
CDP_PORT = 9333
CDP_URL = f"http://127.0.0.1:{CDP_PORT}"

PLATFORM_URLS = {
    "doubao": "https://www.doubao.com/chat/",
    "deepseek": "https://chat.deepseek.com/",
    "kimi": "https://www.kimi.com/",
    "yuanbao": "https://yuanbao.tencent.com/chat/naqiviat/chat",
    "qianwen": "https://www.tongyi.com/",
    "ernie": "https://yiyan.baidu.com/",
}

CHROME_MAC = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def cdp_alive() -> bool:
    try:
        return requests.get(f"{CDP_URL}/json/version", timeout=2).ok
    except Exception:
        return False


def start() -> int:
    if cdp_alive():
        print(f"自动化浏览器已在运行（{CDP_URL}）")
        return 0
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    import shutil

    chrome = CHROME_MAC if Path(CHROME_MAC).exists() else shutil.which("google-chrome") or "chrome"
    subprocess.Popen(
        [
            chrome,
            f"--remote-debugging-port={CDP_PORT}",
            f"--user-data-dir={PROFILE_DIR}",
            "--no-first-run",
            "--no-default-browser-check",
            "--window-size=1440,900",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(30):
        if cdp_alive():
            print(f"自动化浏览器已启动（{CDP_URL}），窗口请保持开启（可最小化）")
            return 0
        time.sleep(1)
    print("启动失败：未检测到调试端口")
    return 1


def login(platform: str) -> int:
    if platform not in PLATFORM_URLS:
        print(f"支持的平台: {'、'.join(PLATFORM_URLS)}")
        return 2
    if not cdp_alive():
        print("自动化浏览器未运行，先执行: python scripts/browser.py start")
        return 1

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(CDP_URL)
        context = browser.contexts[0]
        page = context.new_page()
        print(f"打开 {PLATFORM_URLS[platform]} ，请在窗口中完成登录（10 分钟超时）…")
        page.goto(PLATFORM_URLS[platform], wait_until="domcontentloaded", timeout=60_000)

        # 登录成功判定：页面存在输入区，且（豆包）「登录」按钮消失并稳定 10 秒
        stable, deadline = None, time.monotonic() + 600
        ok = False
        while time.monotonic() < deadline:
            try:
                has_composer = page.locator("textarea, [contenteditable='true']").count() > 0
                login_btn = page.get_by_role("button", name="登录", exact=True)
                logged_out = login_btn.count() > 0 and login_btn.first.is_visible()
                if has_composer and not logged_out:
                    stable = stable or time.monotonic()
                    if time.monotonic() - stable >= 10:
                        ok = True
                        break
                else:
                    stable = None
            except Exception:
                stable = None
            time.sleep(2)
        page.close()
    print("登录成功，状态已保存在常驻浏览器中" if ok else "登录超时/未完成")
    return 0 if ok else 1


def status() -> int:
    print("运行中" if cdp_alive() else "未运行")
    return 0


def main() -> int:
    if len(sys.argv) < 2:
        print(f"用法: {sys.argv[0]} start | status | login <{'|'.join(PLATFORM_URLS)}>")
        return 2
    cmd = sys.argv[1]
    if cmd == "start":
        return start()
    if cmd == "status":
        return status()
    if cmd == "login":
        return login(sys.argv[2]) if len(sys.argv) == 3 else (print("缺少平台名"), 2)[1]
    print(f"未知命令: {cmd}")
    return 2


if __name__ == "__main__":
    sys.exit(main())

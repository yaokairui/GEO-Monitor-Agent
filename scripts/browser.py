"""常驻自动化浏览器管理（真实 Chrome + CDP 调试端口）。

用法：
    .venv/bin/python scripts/browser.py start            # 启动常驻 Chrome（默认后台静默，不打扰桌面）
    .venv/bin/python scripts/browser.py start --show     # 启动并显示窗口（也可先 start 后 show）
    .venv/bin/python scripts/browser.py hide             # 隐藏窗口（跑测时不打扰）
    .venv/bin/python scripts/browser.py show             # 显示窗口（登录、人工查看时用）
    .venv/bin/python scripts/browser.py login doubao     # 在常驻浏览器里打开登录页并等待登录完成（自动显示窗口）
    .venv/bin/python scripts/browser.py status           # 查看是否在运行

采集器通过 http://127.0.0.1:9333 附身该浏览器开标签页采集。
有头 + 真实 Chrome + 长驻会话：对豆包等风控严格的平台最稳。

不打扰桌面的实现（默认）：
    Chrome 用 --start-minimized 启动，窗口最小化在程序坞里，不抢占桌面；
    Chrome 渲染进程照常运行，Playwright/CDP 采集不受任何影响。
    不用 headless：风控行为与有头存在差异。show/hide 走 AppleScript「最小化」，
    属尽力而为：若系统未授权「自动化」（首次会弹授权框）或显示器睡眠中会失败，
    失败不阻塞跑测（启动参数已保证最小化，show 只在登录时需要，重跑一次即可）。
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


def _main_pid() -> int | None:
    """自动化 Chrome 主进程 pid（命令行含调试端口），找不到返回 None。"""
    try:
        out = subprocess.run(
            ["pgrep", "-fl", "remote-debugging-port=9333"], capture_output=True, text=True
        )
        for line in out.stdout.splitlines():
            # 只要主进程：路径以 MacOS/Google Chrome 结尾且不是 Helper
            if "MacOS/Google Chrome" in line and "Helper" not in line:
                return int(line.split()[0])
    except Exception:
        pass
    return None


def set_window_visible(visible: bool) -> bool:
    """把自动化 Chrome 的窗口最小化（False）或恢复显示（True）。"""
    if not cdp_alive():
        print("自动化浏览器未运行，先执行: python scripts/browser.py start")
        return False
    pid = _main_pid()
    if pid is None:
        print("未识别到自动化 Chrome 主进程")
        return False
    action = "ax minimized is false" if visible else "ax minimized is true"
    action_desc = "显示" if visible else "最小化"
    script = (
        'tell application "System Events"\n'
        f"    set _app to first process whose unix id is {pid}\n"
        "    repeat with _w in windows of _app\n"
        f'        set value of attribute "AXMinimized" of _w to {str(visible).lower()}\n'
        "    end repeat\n"
        "end tell"
    )
    try:
        result = subprocess.run(
            ["osascript", "-e", script], capture_output=True, text=True, timeout=15
        )
    except subprocess.TimeoutExpired:
        print(f"{action_desc}窗口超时（显示器睡眠/系统授权弹窗未处理时会发生，唤醒屏幕后重试）")
        return False
    if result.returncode != 0:
        msg = result.stderr.strip() or "osascript 未知错误"
        if "-1719" in msg or "-25211" in msg:
            msg += "（需在 系统设置→隐私与安全性→自动化 里允许控制 Google Chrome）"
        print(f"{action_desc}窗口失败: {msg}")
        return False
    print("窗口已显示" if visible else "窗口已最小化到程序坞（跑测不影响你用电脑）")
    return True


def start(show: bool = False) -> int:
    if cdp_alive():
        print(f"自动化浏览器已在运行（{CDP_URL}）")
        if not show:
            set_window_visible(False)  # 尽力最小化；失败不影响跑测
        return 0
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    import shutil

    chrome = CHROME_MAC if Path(CHROME_MAC).exists() else shutil.which("google-chrome") or "chrome"
    argv = [
        chrome,
        f"--remote-debugging-port={CDP_PORT}",
        f"--user-data-dir={PROFILE_DIR}",
        "--no-first-run",
        "--no-default-browser-check",
        "--window-size=1440,900",
        "about:blank",
    ]
    if not show:
        argv.insert(1, "--start-minimized")  # 静默启动：窗口最小化，不抢占桌面
    subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(30):
        if cdp_alive():
            if show:
                set_window_visible(True)
                print(f"自动化浏览器已启动（{CDP_URL}），窗口已显示")
            else:
                print(f"自动化浏览器已启动（{CDP_URL}），最小化在程序坞，不打扰桌面（登录时先执行 show）")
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
    # 登录必须在可见窗口里人工操作。先尝试显示窗口；系统未授权「自动化」时
    # 这里会失败——此时中止并提示，避免用户对着最小化窗口干等 10 分钟。
    if not set_window_visible(True):
        print("无法自动显示窗口：请手动点开程序坞里的 Chrome 窗口，或重跑本命令并在授权弹窗点「允许」")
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
        print(f"用法: {sys.argv[0]} start [--show] | hide | show | status | login <{'|'.join(PLATFORM_URLS)}>")
        return 2
    cmd = sys.argv[1]
    if cmd == "start":
        return start(show="--show" in sys.argv)
    if cmd == "hide":
        return 0 if set_window_visible(False) else 1
    if cmd == "show":
        return 0 if set_window_visible(True) else 1
    if cmd == "status":
        return status()
    if cmd == "login":
        return login(sys.argv[2]) if len(sys.argv) == 3 else (print("缺少平台名"), 2)[1]
    print(f"未知命令: {cmd}")
    return 2


if __name__ == "__main__":
    sys.exit(main())

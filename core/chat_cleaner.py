"""跑测后清理 AI 平台历史对话（按用户确认的设计）。

设计决策（与用户逐项确认过）：
- 只删「系统跑测产生的对话」，用户手动聊的对话一律不碰；
- 删除时机 = 整轮跑完后统一清理（不拖慢采集；中途崩溃留给下一轮补删）；
- 删除失败绝不阻塞采集与回写，只在汇总里列出失败清单；
- 开关 AUTO_CLEAN_CHATS（.env，默认开），关闭后完全不执行清理。

识别采用双轨：
1. **URL 精确删除（主）**：网页采集时记录每次对话的 page.url（CollectResult.
   conversation_url），清理时逐个打开会话页并在该会话内执行删除。
   精确无误伤，是本系统的首选路径。
2. **标题前缀匹配（兜底）**：仅用于「历史积压补删」——豆包/元宝/千问/文心一言的
   会话标题就是 Prompt 开头截断；DeepSeek/Kimi 会用 AI 生成摘要标题，前缀匹配
   命中不了属预期，这两家的积压由 URL 轨（本轮记录）或人工处理。
   手动对话的标题不会命中任何词库 Prompt，天然不被误删。

各平台删除交互（2026-09 实测 DOM）：
- DeepSeek  会话页内或侧边栏：hover 会话项 → [role=button] → [role=menu]「删除」
             → 确认按钮「删除该对话」
- 豆包       hover 会话项 → item 内第 2 个 button → 菜单「删除」→ 确认「删除」
- Kimi       hover → button[aria-label=更多] → 菜单「删除」→ 确认「删除」
- 元宝       右键会话项 → .yb-dropdown__menu「删除」→ 确认「确认删除」
- 千问       hover → item 内 button → 菜单「删除此对话」→ 确认「确定」
- 文心一言   hover → .history-item-more → 菜单「删除」→ 确认「删除」
"""

from __future__ import annotations

import time
import os
from dataclasses import dataclass, field
from urllib.parse import urlparse

from loguru import logger
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

from scripts.browser import CDP_URL
from core.jev import NoulQuestion, THRESHOLDS, jev_evaluate

# 单条对话删除动作的等待上限（秒）
_ITEM_WAIT = 8
# 删除后等待列表刷新的时间（秒）
_AFTER_DELETE_WAIT = 1.5
# 逐条删除限速（秒），避免连续操作触发风控
_THROTTLE_SECONDS = 1.0


def hard_rule_allows_delete(*, auto_clean_enabled: bool, platform: str, target_matches: bool, jev_action_safe: bool = True) -> bool:
    """Deterministic final gate for destructive conversation deletion.

    Jev may provide an additional safety signal, but it can never override this
    predicate. Callers must prove the feature is enabled, the platform is known,
    and the candidate came from a verified URL/title match.
    """
    return auto_clean_enabled and platform in _LISTERS and target_matches and jev_action_safe


def _jev_allows_delete(platform: str, target: str) -> bool:
    """Optional Jev signal for deletion; never replaces deterministic matching."""
    try:
        from config.settings import get_settings
        jev_enabled = get_settings().jev_enabled
    except Exception:
        jev_enabled = os.getenv("JEV_ENABLED", "false").lower() in {"1", "true", "yes", "on"}
    if not jev_enabled:
        return True
    result = jev_evaluate(
        {"platform": platform, "candidate": target[:300], "action": "delete_conversation"},
        (NoulQuestion("action_safe", "Is this exact conversation safe to delete?"),),
    )
    decision = result.get("action_safe")
    return bool(decision and (decision.probability or 0.0) >= THRESHOLDS.high_confidence)


@dataclass
class CleanReport:
    """单平台清理结果。"""

    platform: str
    matched: int = 0      # 识别到的属于本系统的对话数
    deleted: int = 0      # 成功删除数
    failed_titles: list[str] = field(default_factory=list)  # 删除失败的对话标识

    @property
    def ok(self) -> bool:
        return len(self.failed_titles) == 0


# ------------------------------------------------------------ 识别（标题兜底轨）

def _title_matches(title: str, prompts: list[str]) -> bool:
    """会话标题是否属于本系统：标题与某条词库 Prompt 互为前缀（含截断）。

    各平台会话标题通常是对首条消息（Prompt）截断生成的，因此取双方较短的
    长度做前缀比较；手动聊天的标题不会命中任何词库 Prompt。要求至少
    10 个字符的公共前缀，避免短词误判。
    """
    t = " ".join(title.split())
    for p in prompts:
        pp = " ".join(p.split())
        if not pp:
            continue
        n = min(len(t), len(pp))
        if n >= 10 and t[:n] == pp[:n]:
            return True
    return False


def _same_chat(current_url: str, target_url: str, prefix_ok: bool = False) -> bool:
    """两个 URL/ID 是否指向同一会话（容忍 query 差异与平台对 ID 尾部的改写）。

    侧边栏的 href 常是相对路径（/chat/xxx），用 urljoin 以当前页面地址为
    基准补全后比较 host + path。部分平台（Kimi 实测）会把会话 URL 的
    uuid 尾部几位悄悄改写，因此 path 末段做「去尾 4 字符的前缀匹配」：
    uuid 前 30+ 位相同且 host 相同即可视为同一会话，误伤概率可忽略。
    prefix_ok=True（千问）时额外接受「较短方为较长方前缀」——其
    data-session-id 比 URL 末段多一个校验位。
    """
    if not target_url:
        return False
    from urllib.parse import urljoin

    def parts(u: str) -> tuple[str, str]:
        p = urlparse(urljoin(current_url, u))
        return (p.netloc, p.path.rstrip("/"))

    host_a, path_a = parts(current_url)
    host_b, path_b = parts(target_url)
    if host_a != host_b:
        return False
    if path_a == path_b:
        return True
    seg_a, seg_b = path_a.rsplit("/", 1)[-1], path_b.rsplit("/", 1)[-1]
    # prefix_ok（千问）：data-session-id 是 URL 末段再加一个校验位（cf → cf1），
    # 较短方为较长方的前缀即视为同一会话。
    if prefix_ok and (seg_a == seg_b[: len(seg_a)] or seg_b == seg_a[: len(seg_b)]):
        return True
    n = min(len(seg_a), len(seg_b)) - 4  # 容忍尾部 4 字符差异
    return n >= 8 and seg_a[:n] == seg_b[:n]


# ------------------------------------------------------------ 各平台会话列表

def _list_deepseek(page: Page) -> list[tuple[str, object]]:
    page.goto("https://chat.deepseek.com/", wait_until="domcontentloaded", timeout=45_000)
    page.wait_for_timeout(4000)
    out = []
    for a in page.locator('a[href*="/a/chat/s/"]').all():
        title = " ".join((a.inner_text() or "").split())
        url = a.get_attribute("href") or ""
        if title or url:
            out.append((title, (a, url)))
    return out


def _list_doubao(page: Page) -> list[tuple[str, object]]:
    page.goto("https://www.doubao.com/chat/", wait_until="domcontentloaded", timeout=45_000)
    page.wait_for_timeout(4000)
    out = []
    for a in page.locator('a[href^="/chat/"]').all():
        title = " ".join((a.inner_text() or "").split())
        url = a.get_attribute("href") or ""
        if title or url:
            out.append((title, (a, url)))
    return out


def _list_kimi(page: Page) -> list[tuple[str, object]]:
    page.goto("https://www.kimi.com/", wait_until="domcontentloaded", timeout=45_000)
    page.wait_for_timeout(5000)
    out = []
    for li in page.locator('li:has(a[href*="/chat/"])').all():
        a = li.locator("a").first
        title = " ".join((a.inner_text() or "").split())
        url = a.get_attribute("href") or ""
        if title or url:
            out.append((title, (li, url)))
    return out


def _list_yuanbao(page: Page) -> list[tuple[str, object]]:
    page.goto("https://yuanbao.tencent.com/", wait_until="domcontentloaded", timeout=45_000)
    page.wait_for_timeout(5000)
    out = []
    for item in page.locator(".yb-recent-conv-list__item").all():
        name = item.locator(".yb-recent-conv-list__item-name").first
        title = " ".join((name.inner_text() or "").split()) if name.count() else ""
        out.append((title, (item, "")))  # 元宝无 href，URL 轨走「打开会话页后定位」
    return out


def _list_qianwen(page: Page) -> list[tuple[str, object]]:
    page.goto("https://www.qianwen.com/", wait_until="domcontentloaded", timeout=45_000)
    page.wait_for_timeout(5000)
    out = []
    for item in page.locator("div.group").all():
        name = item.locator(".text-ellipsis").first
        title = " ".join((name.inner_text() or "").split()) if name.count() else ""
        link = item.locator("a[href]").first
        url = link.get_attribute("href") or "" if link.count() else ""
        if title or url:
            out.append((title, (item, url)))
    return out


def _list_ernie(page: Page) -> list[tuple[str, object]]:
    page.goto("https://wenxin.baidu.com/", wait_until="domcontentloaded", timeout=45_000)
    page.wait_for_timeout(5000)
    out = []
    for item in page.locator(".chat-side-list-item").all():
        text = " ".join((item.inner_text() or "").split())
        if text:
            out.append((text, (item, "")))
    return out


_LISTERS = {
    "DeepSeek": _list_deepseek,
    "豆包": _list_doubao,
    "Kimi": _list_kimi,
    "元宝": _list_yuanbao,
    "千问": _list_qianwen,
    "文心一言": _list_ernie,
}


# ------------------------------------------------------------ 各平台删除单条

def _confirm_by_button(page: Page, names: list[str]) -> bool:
    """在确认弹窗中按名称点按钮（取最后一个匹配的可见按钮，避开菜单项同名）。"""
    for name in names:
        btn = page.get_by_role("button", name=name, exact=True)
        if btn.count():
            target = btn.last
            try:
                target.click(timeout=_ITEM_WAIT * 1000)
                return True
            except (PlaywrightTimeoutError, Exception):
                box = target.bounding_box()
                if box:
                    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                    return True
    return False


def _delete_deepseek(page: Page, handle) -> bool:
    handle.hover()
    page.wait_for_timeout(600)
    handle.locator("[role=button]").first.click(force=True)
    page.wait_for_timeout(800)
    page.locator("[role=menu]").get_by_text("删除", exact=True).first.click()
    page.wait_for_timeout(800)
    return _confirm_by_button(page, ["删除该对话"])


def _delete_doubao(page: Page, handle) -> bool:
    handle.hover()
    page.wait_for_timeout(600)
    handle.locator("button").nth(1).click(force=True)
    page.wait_for_timeout(800)
    page.get_by_text("删除", exact=True).last.click()
    page.wait_for_timeout(800)
    return _confirm_by_button(page, ["删除"])


def _delete_kimi(page: Page, handle) -> bool:
    handle.hover()
    page.wait_for_timeout(600)
    handle.locator('button[aria-label="更多"]').first.click(force=True)
    page.wait_for_timeout(800)
    page.get_by_text("删除", exact=True).last.click()
    page.wait_for_timeout(800)
    return _confirm_by_button(page, ["删除"])


def _delete_yuanbao(page: Page, handle) -> bool:
    handle.hover()
    page.wait_for_timeout(600)
    handle.click(button="right")
    page.wait_for_timeout(1200)
    menu = page.locator(".yb-dropdown__menu").first
    del_item = menu.get_by_text("删除", exact=True).first
    box = del_item.bounding_box()
    if box:
        page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    else:
        del_item.click()
    page.wait_for_timeout(1200)
    return _confirm_by_button(page, ["确认删除"])


def _delete_qianwen(page: Page, handle) -> bool:
    handle.hover()
    page.wait_for_timeout(600)
    handle.locator("button").first.click(force=True)
    page.wait_for_timeout(1000)
    page.get_by_text("删除此对话", exact=True).first.click()
    page.wait_for_timeout(800)
    return _confirm_by_button(page, ["确定"])


def _delete_ernie(page: Page, handle) -> bool:
    handle.hover()
    page.wait_for_timeout(600)
    handle.locator(".history-item-more").first.click(force=True)
    page.wait_for_timeout(1200)
    page.locator("[class*=_menu-text_]", has_text="删除").first.click()
    page.wait_for_timeout(1000)
    return _confirm_by_button(page, ["删除"])


# 各平台列表页地址（清理入口）
_HOME_URLS = {
    "DeepSeek": "https://chat.deepseek.com/",
    "豆包": "https://www.doubao.com/chat/",
    "Kimi": "https://www.kimi.com/",
    "元宝": "https://yuanbao.tencent.com/",
    "千问": "https://www.qianwen.com/",
    "文心一言": "https://wenxin.baidu.com/",
}

_DELETERS = {
    "DeepSeek": _delete_deepseek,
    "豆包": _delete_doubao,
    "Kimi": _delete_kimi,
    "元宝": _delete_yuanbao,
    "千问": _delete_qianwen,
    "文心一言": _delete_ernie,
}


# ------------------------------------------------------------ 单平台清理

# 各平台侧边栏会话项选择器
_ITEM_SELECTORS = {
    "DeepSeek": 'a[href*="/a/chat/s/"]',
    "豆包": 'a[href^="/chat/"]',
    "Kimi": 'li:has(a[href*="/chat/"])',
    "元宝": ".yb-recent-conv-list__item",
    "千问": "div.group",
    "文心一言": ".chat-side-list-item",
}


def _item_href(platform: str, item) -> str:
    """取会话项的会话标识（href 或 data-session-id/data-conversation-id，无则空串）。"""
    if platform in ("DeepSeek", "豆包"):
        return item.get_attribute("href") or ""
    if platform == "Kimi":
        a = item.locator("a[href]").first
        return a.get_attribute("href") or "" if a.count() else ""
    if platform == "千问":
        # 千问无 <a>，会话 ID 存在 data-session-id 属性
        return item.get_attribute("data-session-id") or ""
    if platform == "元宝":
        # 元宝无 <a>，会话 ID 存在 data-conversation-id 属性
        cid = item.get_attribute("data-conversation-id") or ""
        agent = item.get_attribute("dt-agent-id") or ""
        return f"/chat/{agent}/{cid}" if cid and agent else ""
    return ""


def _delete_by_urls(platform: str, page: Page, urls: list[str], *, auto_clean_enabled: bool = True) -> tuple[int, list[str]]:
    """URL 轨：在列表页按「会话 ID 前缀」匹配侧栏会话项后逐条删除。

    不 goto 会话页：部分平台（Kimi 实测）新建会话后 URL 的 ID 尾部会被服务端
    改写，旧地址会重定向回首页；改用记录 URL 的 path 末段与侧栏 href 的
    末段做前缀比较（_same_chat 的容尾逻辑），既稳又免去逐页加载。
    每条删除后重新加载列表（删除会重排 DOM，旧 handle 失效）。
    """
    deleted, failed = 0, []
    pending = list(dict.fromkeys(urls))
    for url in pending:
        try:
            page.goto(_HOME_URLS[platform], wait_until="domcontentloaded", timeout=45_000)
            page.wait_for_timeout(4000)
            target = None
            for item in page.locator(_ITEM_SELECTORS[platform]).all():
                href = _item_href(platform, item)
                if href and _same_chat(url, href, prefix_ok=(platform == "千问")):
                    target = item
                    break
            if target is None:
                failed.append(url[:60])
                continue
            jev_safe = _jev_allows_delete(platform, url) if target is not None else False
            if hard_rule_allows_delete(auto_clean_enabled=auto_clean_enabled, platform=platform, target_matches=target is not None, jev_action_safe=jev_safe) and _DELETERS[platform](page, target):
                deleted += 1
                page.wait_for_timeout(int(_AFTER_DELETE_WAIT * 1000))
            else:
                failed.append(url[:60])
        except Exception as exc:
            logger.debug(f"[{platform}] URL 删除失败 {url[:50]}: {exc}")
            failed.append(url[:60])
        page.wait_for_timeout(int(_THROTTLE_SECONDS * 1000))
    return deleted, failed


def _delete_by_titles(platform: str, page: Page, prompts: list[str], *, auto_clean_enabled: bool = True) -> tuple[int, int, list[str]]:
    """标题轨（历史积压兜底）：列表页按标题前缀匹配后逐条删除。

    每删一条就重新列表拿 fresh handles：删除后列表会重排，旧 handle 会
    失效（文心一言实测连续第二次必超时），fresh 列表是唯一可靠做法。
    """
    matched, deleted, failed = 0, 0, []
    guard = len(prompts) * 3 + 50  # 防呆上限：避免异常时死循环
    while guard > 0:
        guard -= 1
        pairs = _LISTERS[platform](page)
        target = next(((t, h) for t, (h, _u) in pairs if _title_matches(t, prompts)), None)
        if target is None:
            break
        title, handle = target
        matched += 1
        try:
            jev_safe = _jev_allows_delete(platform, title)
            if hard_rule_allows_delete(auto_clean_enabled=auto_clean_enabled, platform=platform, target_matches=True, jev_action_safe=jev_safe) and _DELETERS[platform](page, handle):
                deleted += 1
                page.wait_for_timeout(int(_AFTER_DELETE_WAIT * 1000))
            else:
                failed.append(title[:40])
                break  # 同一条删不动，重列表也还是它，退出防死循环
        except Exception as exc:
            logger.debug(f"[{platform}] 删除「{title[:30]}」异常: {exc}")
            failed.append(title[:40])
            break
        page.wait_for_timeout(int(_THROTTLE_SECONDS * 1000))
    return matched, deleted, failed


def clean_platform(platform: str, prompts: list[str], urls: list[str] | None = None, *, auto_clean_enabled: bool = True) -> CleanReport:
    """清理单平台历史对话。

    urls: 本轮跑测记录的会话 URL（主轨，精确删除）。
    prompts: 该平台跑过的词库 Prompt（兜底轨，用于历史积压按标题匹配）。
    文心一言只走标题轨：其会话项无 href/ID 属性、标题就是 Prompt 前缀，
    标题轨即可全覆盖，URL 反而因跳转型路由匹配不稳定。
    """
    report = CleanReport(platform=platform)
    if platform not in _LISTERS or (not prompts and not urls):
        return report

    from playwright.sync_api import sync_playwright

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(CDP_URL)
            context = browser.contexts[0]
            page = context.new_page()
            try:
                # 主轨：URL 精确删除（文心一言除外）
                if urls and platform != "文心一言":
                    d, f = _delete_by_urls(platform, page, urls, auto_clean_enabled=auto_clean_enabled)
                    report.deleted += d
                    report.failed_titles.extend(f)
                # 兜底轨：历史积压按标题匹配（仅前缀型标题的平台有效）
                if prompts:
                    m, d, f = _delete_by_titles(platform, page, prompts, auto_clean_enabled=auto_clean_enabled)
                    report.matched += m
                    report.deleted += d
                    report.failed_titles.extend(f)
                report.matched = report.matched or (report.deleted + len(report.failed_titles))
            finally:
                page.close()
    except Exception as exc:
        logger.warning(f"[{platform}] 清理器初始化失败（浏览器未运行/页面异常）: {exc}")
        report.failed_titles.append(f"(平台整体不可达: {exc})"[:40])
    return report


def clean_all(platform_tasks: dict[str, tuple[list[str], list[str]]], *, auto_clean_enabled: bool = True) -> list[CleanReport]:
    """跑完一轮后统一清理。platform_tasks: platform → (prompts, urls)。"""
    reports: list[CleanReport] = []
    for platform, (prompts, urls) in platform_tasks.items():
        report = clean_platform(platform, prompts, urls, auto_clean_enabled=auto_clean_enabled)
        reports.append(report)
        if report.matched == 0 and not report.failed_titles:
            status = "无需清理"
        elif report.ok:
            status = f"已删除 {report.deleted} 条"
        else:
            status = f"删除 {report.deleted} 条，失败 {len(report.failed_titles)} 条（下轮补删）"
        logger.info(f"[清理] {platform}: {status}")
    return reports

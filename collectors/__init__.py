"""采集器注册表：按配置构建可用采集器集合。

采集策略（用户指定）：三家平台一律优先网页采集（零 API 费用），
常驻浏览器未运行或平台未登录时回落到 API 采集器（需密钥）。
"""

from __future__ import annotations

from loguru import logger

from collectors.base import BaseCollector
from collectors.deepseek import DeepSeekCollector
from collectors.deepseek_web import DeepSeekWebCollector
from collectors.doubao import DoubaoCollector
from collectors.doubao_web import DoubaoWebCollector
from collectors.ernie_web import ErnieWebCollector
from collectors.kimi import KimiCollector
from collectors.kimi_web import KimiWebCollector
from collectors.mock import MockCollector
from collectors.qianwen_web import QianwenWebCollector
from collectors.yuanbao_web import YuanbaoWebCollector
from config.settings import Settings

__all__ = ["SUPPORTED_PLATFORMS", "BaseCollector", "build_collectors"]

SUPPORTED_PLATFORMS = ("DeepSeek", "豆包", "Kimi", "元宝", "千问", "文心一言")

WEB_FIRST = True  # 网页采集优先开关


def build_collectors(
    settings: Settings, mock: bool = False
) -> dict[str, BaseCollector]:
    """构建平台名 → 采集器映射。

    mock=True 时仅返回 Mock 采集器；
    否则每平台按「网页优先、API 回落」选择第一个可用的采集器。
    """
    if mock:
        return {MockCollector.platform: MockCollector("", settings.llm_timeout_seconds)}

    timeout = settings.llm_timeout_seconds
    collectors: dict[str, BaseCollector] = {}

    def register(platform: str, candidates: list[BaseCollector], note: str) -> None:
        if WEB_FIRST:
            candidates.sort(key=lambda c: 0 if isinstance(c, WebCollectorLazy) else 1)
        for collector in candidates:
            if collector.available:
                collectors[platform] = collector
                return
        logger.warning(note)

    from collectors.web_base import WebCollector as WebCollectorLazy

    deepseek_candidates: list[BaseCollector] = [DeepSeekWebCollector()]
    if settings.is_key_configured(settings.deepseek_api_key):
        deepseek_candidates.append(
            DeepSeekCollector(
                api_key=settings.deepseek_api_key,
                model=settings.deepseek_model,
                timeout=timeout,
            )
        )
    register(
        "DeepSeek",
        deepseek_candidates,
        "[DeepSeek] 网页采集不可用（常驻浏览器未运行/未登录）且 API Key 未配置，跳过",
    )
    doubao_candidates: list[BaseCollector] = [DoubaoWebCollector()]
    if settings.is_key_configured(settings.doubao_api_key):
        doubao_candidates.append(
            DoubaoCollector(
                api_key=settings.doubao_api_key,
                model=settings.doubao_model,
                base_url=settings.doubao_base_url,
                timeout=timeout,
            )
        )
    register(
        "豆包",
        doubao_candidates,
        "[豆包] 网页采集不可用（常驻浏览器未运行/未登录）且 API Key 未配置，跳过",
    )
    kimi_candidates: list[BaseCollector] = [KimiWebCollector()]
    if settings.is_key_configured(settings.kimi_api_key):
        kimi_candidates.append(
            KimiCollector(
                api_key=settings.kimi_api_key,
                model=settings.kimi_model,
                base_url=settings.kimi_base_url,
                timeout=timeout,
            )
        )
    register(
        "Kimi",
        kimi_candidates,
        "[Kimi] 网页采集不可用（常驻浏览器未运行/未登录）且 API Key 未配置，跳过",
    )
    register(
        "千问",
        [QianwenWebCollector()],
        "[千问] 网页采集不可用（常驻浏览器未运行/未登录），跳过",
    )
    register(
        "元宝",
        [YuanbaoWebCollector()],
        "[元宝] 网页采集不可用（常驻浏览器未运行/未登录），跳过",
    )
    register(
        "文心一言",
        [ErnieWebCollector()],
        "[文心一言] 网页采集不可用（常驻浏览器未运行/未登录），跳过",
    )
    return collectors

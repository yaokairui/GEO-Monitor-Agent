"""采集器抽象基类与公共数据结构。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class CollectResult:
    """单次 AI 采集结果。"""

    platform: str       # 平台名（与飞书「测试平台」单选一致）
    model: str          # 实际使用的模型/接入点
    answer: str         # AI 原始回答文本
    deep_mode: bool     # 是否启用深度思考
    web_search: bool = False  # 是否启用联网搜索（决定是否产生引用信源）
    conversation_url: str = ""  # 网页采集模式下的会话地址（用于跑完自动清理对话）


class BaseCollector(ABC):
    """大模型采集器基类。

    子类只需实现 collect()；发请求统一走 OpenAI 兼容 SDK。
    注意：采集时不附加任何 system prompt，保证拿到的是真实用户视角的原始回答。
    """

    platform: str = "Base"

    def __init__(self, api_key: str, model: str, timeout: int = 180):
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    @property
    def available(self) -> bool:
        """API 密钥是否已配置（占位符视为未配置）。"""
        return bool(self.api_key) and not self.api_key.startswith("your_")

    @abstractmethod
    def collect(self, prompt: str, deep_mode: bool = False) -> CollectResult:
        """向目标平台发送评测 Prompt 并返回原始回答。"""
        raise NotImplementedError

"""豆包 / 火山方舟采集器（OpenAI 兼容）。

深度思考与联网搜索为独立开关：深度思考通过 thinking 参数控制，
联网搜索通过 enable_search 参数控制。若所选模型/接入点不支持对应参数导致 400，
自动降级为普通对话重试一次。
"""

from __future__ import annotations

from loguru import logger
from openai import OpenAI

from collectors.base import BaseCollector, CollectResult


class DoubaoCollector(BaseCollector):
    platform = "豆包"
    implementation_id = "doubao-api/v1"

    def __init__(self, api_key: str, model: str, base_url: str, timeout: int = 180):
        super().__init__(api_key, model, timeout)
        self._client = OpenAI(base_url=base_url, api_key=api_key, timeout=timeout)

    def collect(
        self, prompt: str, deep_mode: bool = False, web_search: bool = False
    ) -> CollectResult:
        try:
            return self._chat(prompt, deep_mode=deep_mode, web_search=web_search)
        except Exception as exc:
            # 若传入 extra_body 导致 400（模型不支持），降级为空搜/空思考重试
            if deep_mode or web_search:
                logger.warning(f"[豆包] 高级参数不受支持，降级重试: {exc}")
                return self._chat(prompt, deep_mode=False, web_search=False)
            raise

    @staticmethod
    def _extra_body(deep_mode: bool, web_search: bool) -> dict | None:
        parts: dict = {}
        if deep_mode:
            parts["thinking"] = {"type": "enabled"}
        if web_search:
            parts["enable_search"] = True
        return parts if parts else None

    def _chat(self, prompt: str, deep_mode: bool, web_search: bool) -> CollectResult:
        extra_body = self._extra_body(deep_mode, web_search)
        kwargs: dict = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.3,
        }
        if extra_body:
            kwargs["extra_body"] = extra_body
        resp = self._client.chat.completions.create(**kwargs)
        result = CollectResult(
            platform=self.platform,
            model=self.model,
            answer=resp.choices[0].message.content or "",
            deep_mode=deep_mode,
            web_search=web_search,
            effective_model=_response_model(resp),
            collector_implementation_id=self.implementation_id,
            effective_deep_mode=True if deep_mode else None,
            effective_web_search=True if web_search else None,
        )
        if result.capture_status != "completed":
            result.effective_model = None
            result.effective_deep_mode = None
            result.effective_web_search = None
        return result


def _response_model(response) -> str | None:
    model = getattr(response, "model", None)
    return model.strip() if isinstance(model, str) and model.strip() else None

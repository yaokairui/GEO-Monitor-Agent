"""DeepSeek 采集器（OpenAI 兼容，V4 单模型 + 思考模式开关）。

V4 世代不再用 deepseek-chat / deepseek-reasoner 两个模型名（已于 2026-07 弃用），
改为同一个模型通过 extra_body 的 thinking 参数切换思考/非思考模式（默认 enabled）。
DeepSeek 官方 API 不提供联网搜索；思考档反映模型深度推理认知，
非思考档对应网页版普通对话，两者都是 GEO 监控的有效观测口径。
web_search 参数在此 API 上无效（被静默忽略）。
"""

from __future__ import annotations

from openai import OpenAI

from collectors.base import BaseCollector, CollectResult


class DeepSeekCollector(BaseCollector):
    platform = "DeepSeek"
    implementation_id = "deepseek-api/v1"

    def __init__(self, api_key: str, model: str, timeout: int = 180):
        super().__init__(api_key, model, timeout)
        self._client = OpenAI(
            base_url="https://api.deepseek.com", api_key=api_key, timeout=timeout
        )

    def collect(
        self, prompt: str, deep_mode: bool = False, web_search: bool = False
    ) -> CollectResult:
        resp = self._client.chat.completions.create(
            model=self.model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.3,
            extra_body={"thinking": {"type": "enabled" if deep_mode else "disabled"}},
        )
        result = CollectResult(
            platform=self.platform,
            model=self.model,
            answer=resp.choices[0].message.content or "",
            deep_mode=deep_mode,
            web_search=web_search,
            effective_model=_response_model(resp),
            collector_implementation_id=self.implementation_id,
            effective_deep_mode=deep_mode,
        )
        if result.capture_status != "completed":
            result.effective_model = None
            result.effective_deep_mode = None
            result.effective_web_search = None
        return result


def _response_model(response) -> str | None:
    model = getattr(response, "model", None)
    return model.strip() if isinstance(model, str) and model.strip() else None

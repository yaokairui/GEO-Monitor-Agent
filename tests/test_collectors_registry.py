from types import SimpleNamespace

import pytest

import collectors
from collectors.web_base import WebCollector


def test_build_collectors_does_not_construct_unconfigured_api_fallbacks(monkeypatch):
    class AvailableWebCollector(WebCollector):
        def _run(self, page, prompt, deep_mode, web_search=True):
            return "", []

        @property
        def available(self):
            return True

    for name in (
        "DeepSeekWebCollector",
        "DoubaoWebCollector",
        "KimiWebCollector",
        "QianwenWebCollector",
        "YuanbaoWebCollector",
        "ErnieWebCollector",
    ):
        monkeypatch.setattr(collectors, name, AvailableWebCollector)

    def reject_api_construction(*args, **kwargs):
        pytest.fail("未配置 API key 时不应初始化 API 回退采集器")

    for name in ("DeepSeekCollector", "DoubaoCollector", "KimiCollector"):
        monkeypatch.setattr(collectors, name, reject_api_construction)

    settings = SimpleNamespace(
        llm_timeout_seconds=30,
        deepseek_api_key="",
        deepseek_model="model",
        doubao_api_key="",
        doubao_model="model",
        doubao_base_url="https://example.invalid",
        kimi_api_key="",
        kimi_model="model",
        kimi_base_url="https://example.invalid",
        is_key_configured=lambda key: bool(key) and not key.startswith("your_"),
    )

    result = collectors.build_collectors(settings)

    assert set(result) == set(collectors.SUPPORTED_PLATFORMS)

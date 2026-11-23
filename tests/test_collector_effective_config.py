import threading
from types import SimpleNamespace

import pytest

from collectors.base import CollectResult
from collectors.deepseek import DeepSeekCollector
from collectors.deepseek_web import DeepSeekWebCollector
from collectors.doubao import DoubaoCollector
from collectors.kimi import KimiCollector
from collectors.web_base import WebCollector


def api_response(
    content="回答", model="actual-model", finish_reason="stop", tool_calls=None
):
    return SimpleNamespace(
        model=model,
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=content, tool_calls=tool_calls),
                finish_reason=finish_reason,
            )
        ],
    )


def collector_without_network(cls, **attributes):
    collector = cls.__new__(cls)
    collector.model = "requested-model"
    collector.__dict__.update(attributes)
    return collector


@pytest.mark.parametrize("deep_mode", [False, True])
def test_deepseek_records_explicit_thinking_and_response_model(deep_mode):
    calls = []

    class Completions:
        def create(self, **kwargs):
            calls.append(kwargs)
            return api_response()

    collector = collector_without_network(
        DeepSeekCollector,
        _client=SimpleNamespace(chat=SimpleNamespace(completions=Completions())),
    )

    result = collector.collect("问题", deep_mode=deep_mode, web_search=True)

    assert calls[0]["extra_body"]["thinking"]["type"] == (
        "enabled" if deep_mode else "disabled"
    )
    assert result.effective_model == "actual-model"
    assert result.collector_implementation_id == "deepseek-api/v1"
    assert result.effective_deep_mode is deep_mode
    assert result.effective_web_search is None


def test_deepseek_does_not_infer_effective_model_from_request():
    class Completions:
        def create(self, **kwargs):
            return api_response(model=None)

    collector = collector_without_network(
        DeepSeekCollector,
        _client=SimpleNamespace(chat=SimpleNamespace(completions=Completions())),
    )

    result = collector.collect("问题", deep_mode=False)

    assert result.model == "requested-model"
    assert result.effective_model is None


def test_deepseek_empty_primary_answer_has_no_effective_evidence():
    class Completions:
        def create(self, **kwargs):
            return api_response(content="")

    collector = collector_without_network(
        DeepSeekCollector,
        _client=SimpleNamespace(chat=SimpleNamespace(completions=Completions())),
    )

    result = collector.collect("问题", deep_mode=True)

    assert result.capture_status == "failed"
    assert result.effective_model is None
    assert result.effective_deep_mode is None
    assert result.effective_web_search is None


def test_doubao_omitted_modes_remain_unknown():
    calls = []

    class Completions:
        def create(self, **kwargs):
            calls.append(kwargs)
            return api_response()

    collector = collector_without_network(
        DoubaoCollector,
        _client=SimpleNamespace(chat=SimpleNamespace(completions=Completions())),
    )

    result = collector.collect("问题", deep_mode=False, web_search=False)

    assert "extra_body" not in calls[0]
    assert result.effective_deep_mode is None
    assert result.effective_web_search is None
    assert result.effective_model == "actual-model"
    assert result.collector_implementation_id == "doubao-api/v1"


def test_doubao_records_only_true_modes_that_were_explicitly_sent():
    calls = []

    class Completions:
        def create(self, **kwargs):
            calls.append(kwargs)
            return api_response()

    collector = collector_without_network(
        DoubaoCollector,
        _client=SimpleNamespace(chat=SimpleNamespace(completions=Completions())),
    )

    result = collector.collect("问题", deep_mode=True, web_search=True)

    assert calls[0]["extra_body"] == {
        "thinking": {"type": "enabled"},
        "enable_search": True,
    }
    assert result.effective_deep_mode is True
    assert result.effective_web_search is True


def test_doubao_fallback_keeps_advanced_modes_unknown():
    calls = []

    class Completions:
        def create(self, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                raise RuntimeError("unsupported advanced options")
            return api_response()

    collector = collector_without_network(
        DoubaoCollector,
        _client=SimpleNamespace(chat=SimpleNamespace(completions=Completions())),
    )

    result = collector.collect("问题", deep_mode=True, web_search=True)

    assert "extra_body" in calls[0]
    assert "extra_body" not in calls[1]
    assert result.effective_deep_mode is None
    assert result.effective_web_search is None
    assert result.effective_model == "actual-model"


def test_doubao_empty_primary_answer_has_no_effective_evidence():
    class Completions:
        def create(self, **kwargs):
            return api_response(content="")

    collector = collector_without_network(
        DoubaoCollector,
        _client=SimpleNamespace(chat=SimpleNamespace(completions=Completions())),
    )

    result = collector.collect("问题", deep_mode=True, web_search=True)

    assert result.capture_status == "failed"
    assert result.effective_model is None
    assert result.effective_deep_mode is None
    assert result.effective_web_search is None


def test_doubao_empty_fallback_answer_has_no_effective_evidence():
    calls = []

    class Completions:
        def create(self, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                raise RuntimeError("unsupported advanced options")
            return api_response(content="")

    collector = collector_without_network(
        DoubaoCollector,
        _client=SimpleNamespace(chat=SimpleNamespace(completions=Completions())),
    )

    result = collector.collect("问题", deep_mode=True, web_search=True)

    assert result.capture_status == "failed"
    assert result.effective_model is None
    assert result.effective_deep_mode is None
    assert result.effective_web_search is None


def test_kimi_search_and_model_evidence_come_from_primary_answer():
    primary = api_response(model="primary-model")
    citation = api_response(content="引用", model="citation-model")
    collector = collector_without_network(KimiCollector)
    calls = []

    def create_with_retry(kwargs, attempts=5):
        calls.append(kwargs.copy())
        return primary if len(calls) == 1 else citation

    collector._create_with_retry = create_with_retry
    collector._min_interval = 0
    collector._serial_lock = threading.Lock()
    collector._last_call_at = 0

    result = collector.collect("问题", deep_mode=True, web_search=True)

    assert calls[0]["tools"] == [
        {"type": "builtin_function", "function": {"name": "$web_search"}}
    ]
    assert result.effective_model == "primary-model"
    assert result.effective_deep_mode is None
    assert result.effective_web_search is True
    assert result.collector_implementation_id == "kimi-api/v1"


def test_kimi_search_fallback_keeps_search_mode_unknown():
    collector = collector_without_network(KimiCollector)
    collector._min_interval = 0
    collector._serial_lock = threading.Lock()
    collector._last_call_at = 0
    search_modes = iter([True, False])

    def chat(messages, with_search):
        if next(search_modes):
            raise RuntimeError("unsupported tool")
        return "回答", "fallback-model"

    collector._chat = chat
    result = collector.collect("问题", deep_mode=False, web_search=True)

    assert result.effective_web_search is None
    assert result.effective_model == "fallback-model"


def test_kimi_empty_primary_answer_has_no_effective_evidence():
    collector = collector_without_network(KimiCollector)
    collector._min_interval = 0
    collector._serial_lock = threading.Lock()
    collector._last_call_at = 0
    responses = iter(
        [api_response(content="", model="primary-model"), api_response(content="引用")]
    )
    collector._create_with_retry = lambda kwargs, attempts=5: next(responses)

    result = collector.collect("问题", deep_mode=True, web_search=True)

    assert result.capture_status == "failed"
    assert result.effective_model is None
    assert result.effective_deep_mode is None
    assert result.effective_web_search is None


class Toggle:
    def __init__(self, state=None):
        self.state = state
        self.clicks = 0

    def count(self):
        return int(self.state is not None)

    @property
    def first(self):
        return self

    def get_attribute(self, name):
        if self.state is None:
            return None
        if name == "aria-pressed":
            return "true" if self.state else "false"
        return "ds-toggle-button"

    def click(self):
        self.clicks += 1
        self.state = not self.state


class FakePage:
    def __init__(self, toggle):
        self.toggle = toggle

    def locator(self, selector, **kwargs):
        return self.toggle

    def wait_for_timeout(self, milliseconds):
        return None


@pytest.mark.parametrize(
    "initial,wanted", [(False, False), (False, True), (True, False)]
)
def test_deepseek_web_toggle_returns_verified_state(initial, wanted):
    toggle = Toggle(initial)

    actual = DeepSeekWebCollector()._set_toggle(FakePage(toggle), "深度思考", wanted)

    assert actual is wanted
    assert toggle.state is wanted


def test_deepseek_web_missing_toggle_is_unknown():
    actual = DeepSeekWebCollector()._set_toggle(
        FakePage(Toggle(None)), "深度思考", True
    )

    assert actual is None


def test_deepseek_web_clicked_toggle_without_verifiable_result_is_unknown():
    class UnverifiableAfterClick(Toggle):
        def count(self):
            return 1

        def get_attribute(self, name):
            if self.clicks:
                return None if name == "aria-pressed" else "ds-toggle-button"
            return super().get_attribute(name)

    toggle = UnverifiableAfterClick(False)
    actual = DeepSeekWebCollector()._set_toggle(FakePage(toggle), "深度思考", True)

    assert toggle.clicks == 1
    assert actual is None


def test_deepseek_web_collect_metadata_is_isolated_between_threads(monkeypatch):
    collector = DeepSeekWebCollector()
    barrier = threading.Barrier(2)

    def run_without_browser(self, page, prompt, deep_mode, web_search):
        self._effective_config_context.modes = (prompt == "deep", prompt == "search")
        barrier.wait(timeout=2)
        return "回答", []

    def collect_without_browser(self, prompt, deep_mode=False, web_search=True):
        self._run(None, prompt, deep_mode, web_search)
        return CollectResult(self.platform, self.model, "回答", deep_mode, web_search)

    monkeypatch.setattr(DeepSeekWebCollector, "_run", run_without_browser)
    monkeypatch.setattr(WebCollector, "collect", collect_without_browser)

    results = {}

    def collect(prompt):
        results[prompt] = collector.collect(prompt)

    threads = [
        threading.Thread(target=collect, args=(prompt,))
        for prompt in ("deep", "search")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3)

    assert all(not thread.is_alive() for thread in threads)
    assert results["deep"].effective_deep_mode is True
    assert results["deep"].effective_web_search is False
    assert results["search"].effective_deep_mode is False
    assert results["search"].effective_web_search is True


def test_covered_collectors_have_stable_implementation_ids():
    assert DeepSeekCollector.implementation_id == "deepseek-api/v1"
    assert DoubaoCollector.implementation_id == "doubao-api/v1"
    assert KimiCollector.implementation_id == "kimi-api/v1"
    assert DeepSeekWebCollector.implementation_id == "deepseek-web/v1"


def test_collect_result_metadata_defaults_preserve_existing_positional_arguments():
    result = CollectResult("DeepSeek", "requested", "回答", False, True, "https://chat")

    assert result.model == "requested"
    assert result.web_search is True
    assert result.conversation_url == "https://chat"
    assert result.effective_model is None
    assert result.collector_implementation_id is None
    assert result.effective_deep_mode is None
    assert result.effective_web_search is None

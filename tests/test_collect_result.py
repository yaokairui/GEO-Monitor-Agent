from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from collectors.base import CollectResult
from collectors.web_base import WebCollector
from core.evaluator import extract_sources


def test_body_does_not_include_appended_candidate_links():
    result = CollectResult('test', 'model', '正文\n\n【引用信源】\n- [品牌](https://a.com)', False)
    assert result.body_answer == '正文'
    assert result.capture_status == 'completed'


def test_markdown_link_quote_preserves_surrounding_text():
    source = extract_sources('根据[研究](https://example.com/a)，结论是有效。')[0]
    assert '结论是有效' in source.quote
    assert source.quality_basis == 'domain_heuristic'
    assert source.kind == 'body_link'


def test_web_collect_captures_url_before_close_and_keeps_candidates_separate(monkeypatch):
    class Page:
        closed = False
        @property
        def url(self):
            assert not self.closed
            return 'https://example.com/chat/123'
        def close(self): self.closed = True
    page = Page()
    connect_calls = []
    def connect(url, **kwargs):
        connect_calls.append((url, kwargs))
        return SimpleNamespace(contexts=[SimpleNamespace(new_page=lambda: page)])
    pw = SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=connect))
    monkeypatch.setattr('playwright.sync_api.sync_playwright', lambda: nullcontext(pw))
    class Collector(WebCollector):
        def _run(self, page, prompt, deep_mode, web_search):
            assert web_search is False
            return '正文', [('https://example.com/a', '品牌')]
        def _semantic_checkpoint(self, **kwargs): pass
    result = Collector().collect('问题', web_search=False)
    assert connect_calls[0][1] == {'no_defaults': True}
    assert result.body_answer == '正文'
    assert result.sources[0].kind == 'candidate'
    assert result.web_search is False
    assert result.effective_web_search is None
    assert result.conversation_url.endswith('/123')


def test_answer_poll_timeout_is_not_completed(monkeypatch):
    monkeypatch.setattr('collectors.web_base._MAX_WAIT_SECONDS', 0)
    with pytest.raises(TimeoutError):
        WebCollector.wait_answer_stable(lambda: '未完成')


@pytest.mark.parametrize('module_name,method_name', [
    ('deepseek_web', '_wait_answer'), ('kimi_web', '_wait_answer'),
    ('qianwen_web', '_wait_answer'), ('ernie_web', '_wait_answer'),
    ('yuanbao_web', '_wait_answer'), ('doubao_web', '_wait_last_answer'),
])
def test_platform_poll_timeout_preserves_incomplete_status(monkeypatch, module_name, method_name):
    import importlib
    module = importlib.import_module('collectors.' + module_name)
    monkeypatch.setattr(module, '_MAX_WAIT_SECONDS', 0)
    cls = next(value for name, value in vars(module).items() if name.endswith('WebCollector') and value is not WebCollector)
    with pytest.raises(TimeoutError):
        getattr(cls(), method_name)(None)


def test_candidate_appendix_is_not_classified_as_body_citation():
    sources = extract_sources('正文没有品牌\n【候选信源】\n- [HEPU](https://example.com)')
    assert sources[0].kind == 'candidate'
    from core.evaluator import evaluate_brand_exposure
    assert evaluate_brand_exposure('正文没有品牌\n【候选信源】\n- [HEPU](https://example.com)', '赫璞HEPU').value == '未提及'

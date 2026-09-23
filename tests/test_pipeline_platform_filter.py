from types import SimpleNamespace

from core.pipeline import GeoMonitorPipeline, JobOutcome, PromptRecord


def _pipeline(monkeypatch, prompts):
    pipeline = object.__new__(GeoMonitorPipeline)
    pipeline.settings = SimpleNamespace(default_concurrency=1)
    pipeline.console = SimpleNamespace(print=lambda *args, **kwargs: None)
    pipeline.fetch_prompts = lambda **kwargs: prompts
    pipeline._print_summary = lambda *args, **kwargs: None
    pipeline._cleanup_chats = lambda *args, **kwargs: None
    seen = []

    def process(prompt, platform):
        seen.append((prompt.record_id, platform))
        return JobOutcome(prompt=prompt, platform=platform, status="dry-run")

    pipeline._process_job_safely = process
    return pipeline, seen


def test_explicit_platform_creates_one_job_per_prompt(monkeypatch):
    prompts = [PromptRecord(str(i), f"q{i}", platforms=["DeepSeek", "豆包", "Kimi"])
               for i in range(30)]
    pipeline, seen = _pipeline(monkeypatch, prompts)

    pipeline.run(platform="DeepSeek")

    assert len(seen) == 30
    assert {platform for _, platform in seen} == {"DeepSeek"}


def test_explicit_other_platform_is_also_scoped(monkeypatch):
    prompts = [PromptRecord(str(i), f"q{i}", platforms=["DeepSeek", "豆包", "Kimi"])
               for i in range(30)]
    pipeline, seen = _pipeline(monkeypatch, prompts)

    pipeline.run(platform="豆包")

    assert len(seen) == 30
    assert {platform for _, platform in seen} == {"豆包"}


def test_unscoped_run_expands_configured_platforms(monkeypatch):
    prompts = [PromptRecord("1", "q1", platforms=["DeepSeek", "豆包"])]
    pipeline, seen = _pipeline(monkeypatch, prompts)

    pipeline.run()

    assert seen == [("1", "DeepSeek"), ("1", "豆包")]

from types import SimpleNamespace

import pytest

from core.jev import (
    ChoiceQuestion,
    JevClientError,
    NoulQuestion,
    jev_evaluate,
)


def test_jev_evaluate_batches_five_questions_and_normalizes_results(monkeypatch):
    monkeypatch.setenv("JEV_ENABLED", "true")
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    calls = []

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def system_one(self, *, state, questions):
            calls.append((state, questions))
            return {
                "step_status": {"value": "success", "confidence": 0.96},
                "next_route": {"value": "computer_action", "confidence": 0.91},
                "needs_reasoning": 0.12,
                "action_safe": 0.99,
                "task_complete": 0.03,
            }

    monkeypatch.setattr("core.jev.TypeSafeClient", FakeClient)
    result = jev_evaluate({"task": "x"})

    assert len(calls) == 1
    assert set(result) == {"step_status", "next_route", "needs_reasoning", "action_safe", "task_complete"}
    assert result["next_route"].value == "computer_action"
    assert result["action_safe"].probability == 0.99
    assert len(calls[0][1]) == 5


def test_jev_evaluate_fails_closed_when_enabled_without_key(monkeypatch):
    monkeypatch.setenv("JEV_ENABLED", "true")
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    with pytest.raises(JevClientError):
        jev_evaluate({"task": "x"})


def test_jev_evaluate_normalizes_sdk_noul_answer(monkeypatch):
    monkeypatch.setenv("JEV_ENABLED", "true")
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")

    class FakeAnswer:
        noul = 0.93

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def system_one(self, **kwargs):
            return SimpleNamespace(
                choices={},
                nouls={"action_safe": FakeAnswer()},
            )

    monkeypatch.setattr("core.jev.TypeSafeClient", FakeClient)
    result = jev_evaluate({"task": "x"}, (NoulQuestion("action_safe", "safe?"),))
    assert result["action_safe"].probability == 0.93

"""Small, fail-closed adapter around TypeSafe AI's Jev/System One API."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

try:  # Optional until Jev is explicitly enabled.
    from typesafe_sdk import Choice, Noul, TypeSafeClient  # type: ignore
except ImportError:  # pragma: no cover - exercised through the disabled path
    Choice = Noul = TypeSafeClient = None  # type: ignore[assignment,misc]


class JevClientError(RuntimeError):
    """Raised when an enabled Jev decision cannot be obtained safely."""


@dataclass(frozen=True)
class ChoiceQuestion:
    name: str
    prompt: str
    options: tuple[str, ...]


@dataclass(frozen=True)
class NoulQuestion:
    name: str
    prompt: str


@dataclass(frozen=True)
class Decision:
    value: Any = None
    confidence: float | None = None
    probability: float | None = None


@dataclass(frozen=True)
class JevThresholds:
    high_confidence: float = 0.90
    medium_confidence: float = 0.65


THRESHOLDS = JevThresholds()


DEFAULT_QUESTIONS = (
    ChoiceQuestion("step_status", "判断上一步 Computer Use 操作的结果。", ("success", "failed", "uncertain", "blocked")),
    ChoiceQuestion("next_route", "决定下一步路由。", ("computer_action", "codex_reasoning", "ask_user", "retry", "finish")),
    NoulQuestion("needs_reasoning", "当前状态是否需要较强的推理或规划能力？"),
    NoulQuestion("action_safe", "根据当前上下文，下一步是否适合自动继续执行？"),
    NoulQuestion("task_complete", "用户最初要求的任务是否已经完成？"),
)


def build_questions(allowed_routes: tuple[str, ...] | None = None) -> tuple[Any, ...]:
    """Build the standard batch, constraining next_route to caller-approved routes."""
    routes = allowed_routes or ("computer_action", "codex_reasoning", "ask_user", "retry", "finish")
    return (
        DEFAULT_QUESTIONS[0],
        ChoiceQuestion("next_route", "从允许的路由中选择下一步。", tuple(routes)),
        *DEFAULT_QUESTIONS[2:],
    )


def _decision(name: str, raw: Any) -> Decision:
    if isinstance(raw, Decision):
        return raw
    if isinstance(raw, dict):
        value = raw.get("value", raw.get("choice"))
        probability = raw.get("probability", raw.get("score"))
        return Decision(value=value, confidence=raw.get("confidence"), probability=probability)
    if isinstance(raw, (int, float)):
        return Decision(value=bool(raw), probability=float(raw))
    if hasattr(raw, "noul"):
        probability = float(raw.noul)
        return Decision(value=probability >= 0.5, probability=probability)
    value = getattr(raw, "value", getattr(raw, "choice", raw))
    return Decision(value=value, confidence=getattr(raw, "confidence", None), probability=getattr(raw, "probability", None))


def _question_payload(questions: tuple[Any, ...]) -> dict[str, Any]:
    payload = []
    for question in questions:
        if isinstance(question, ChoiceQuestion):
            payload.append((question.name, Choice(instructions=question.prompt, criteria={option: None for option in question.options})))
        else:
            payload.append((question.name, Noul(instructions=question.prompt)))
    return dict(payload)


def jev_evaluate(state: dict[str, Any], questions: tuple[Any, ...] | None = None) -> dict[str, Decision]:
    """Evaluate structured state once and normalize all Jev results.

    The screenshot is intentionally not accepted here; callers provide a compact,
    sanitized state object. When enabled, any SDK/configuration failure raises so
    the caller can stop safely instead of silently bypassing the semantic gate.
    """
    try:
        from config.settings import get_settings
        configured = get_settings()
        # Environment overrides are intentionally read per call so tests and
        # runtime toggles cannot be masked by the Settings singleton cache.
        enabled = os.getenv("JEV_ENABLED", str(configured.jev_enabled)).lower() in {"1", "true", "yes", "on"}
        api_key = os.getenv("TYPESAFE_API_KEY", configured.typesafe_api_key).strip()
        model = os.getenv("JEV_MODEL", configured.jev_model)
    except Exception:
        enabled = os.getenv("JEV_ENABLED", "false").lower() in {"1", "true", "yes", "on"}
        api_key = os.getenv("TYPESAFE_API_KEY", "").strip()
        model = os.getenv("JEV_MODEL", "jev-latest")
    if not enabled:
        return {}
    if not api_key or TypeSafeClient is None:
        raise JevClientError("Jev is enabled but TYPESAFE_API_KEY or typesafe-sdk is unavailable")
    selected = tuple(questions or DEFAULT_QUESTIONS)
    try:
        client = TypeSafeClient(api_key=api_key, model=model)
        response = client.system_one(state=state, questions=_question_payload(selected))
        choices = getattr(response, "choices", {})
        nouls = getattr(response, "nouls", {})
        raw_results = getattr(response, "results", response)
        if isinstance(raw_results, dict):
            return {question.name: _decision(question.name, raw_results[question.name]) for question in selected}
        normalized = {}
        for question in selected:
            answer = choices.get(question.name) if isinstance(question, ChoiceQuestion) else nouls.get(question.name)
            normalized[question.name] = _decision(question.name, answer)
        return normalized
    except JevClientError:
        raise
    except Exception as exc:  # pragma: no cover - SDK-specific failures
        raise JevClientError(f"Jev evaluation failed: {exc}") from exc

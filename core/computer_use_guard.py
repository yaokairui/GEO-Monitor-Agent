"""Policy layer combining Jev hints with deterministic safety rules."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any

from core.jev import Decision, THRESHOLDS


class ActionRisk(str, Enum):
    NORMAL = "normal"
    HIGH = "high"


@dataclass(frozen=True)
class StepDecision:
    allowed: bool
    route: str
    reason: str = ""


def _probability(decision: Decision | None) -> float:
    if decision is None:
        return 0.0
    if decision.probability is not None:
        return float(decision.probability)
    return float(decision.value) if isinstance(decision.value, (int, float, bool)) else 0.0


def evaluate_step(
    *, state: dict[str, Any], intended_action: str, risk: ActionRisk,
    jev_results: dict[str, Decision], hard_rule_allows: bool = True,
    deterministic_complete: bool = False,
    allowed_routes: set[str] | None = None,
) -> StepDecision:
    del state, intended_action
    if risk is ActionRisk.HIGH and not hard_rule_allows:
        return StepDecision(False, "ask_user", "hard_rule_denied")
    status = jev_results.get("step_status")
    if status and status.value in {"failed", "blocked"}:
        return StepDecision(False, "retry", "step_failed_or_blocked")
    if status and (status.value == "uncertain" or (status.confidence is not None and status.confidence < THRESHOLDS.medium_confidence)):
        return StepDecision(False, "reobserve", "step_uncertain")
    if _probability(jev_results.get("needs_reasoning")) >= THRESHOLDS.medium_confidence:
        return StepDecision(False, "codex_reasoning", "needs_reasoning")
    if _probability(jev_results.get("action_safe")) < THRESHOLDS.high_confidence:
        return StepDecision(False, "ask_user", "action_not_safe")
    route = jev_results.get("next_route")
    if route is None or (route.confidence is not None and route.confidence < THRESHOLDS.medium_confidence):
        return StepDecision(False, "reobserve", "low_route_confidence")
    if allowed_routes is not None and route.value not in allowed_routes:
        return StepDecision(False, "reobserve", "route_not_allowed")
    if route.value == "finish" and not deterministic_complete:
        return StepDecision(False, "reobserve", "completion_not_deterministic")
    if route.value == "finish" and _probability(jev_results.get("task_complete")) < THRESHOLDS.high_confidence:
        return StepDecision(False, "reobserve", "task_not_complete")
    if route.value in {"ask_user", "codex_reasoning", "retry", "reobserve"}:
        return StepDecision(False, str(route.value), "jev_route")
    return StepDecision(True, str(route.value or "computer_action"))

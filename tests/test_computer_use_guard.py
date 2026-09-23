from core.computer_use_guard import ActionRisk, evaluate_step
from core.chat_cleaner import hard_rule_allows_delete
from core.jev import Decision


def test_low_confidence_route_requires_reobserve():
    decision = evaluate_step(
        state={"task": "x"},
        intended_action="click",
        risk=ActionRisk.NORMAL,
        jev_results={
            "next_route": Decision("computer_action", confidence=0.5),
            "needs_reasoning": Decision(0.1),
            "action_safe": Decision(0.99),
        },
    )
    assert decision.allowed is False
    assert decision.route == "reobserve"


def test_high_risk_action_requires_hard_rule_even_when_jev_says_safe():
    decision = evaluate_step(
        state={"task": "x"},
        intended_action="delete",
        risk=ActionRisk.HIGH,
        jev_results={"action_safe": Decision(1.0)},
        hard_rule_allows=False,
    )
    assert decision.allowed is False
    assert decision.reason == "hard_rule_denied"


def test_reasoning_and_task_completion_are_conservative():
    decision = evaluate_step(
        state={"task": "x"},
        intended_action="click",
        risk=ActionRisk.NORMAL,
        jev_results={
            "next_route": Decision("computer_action", confidence=0.99),
            "needs_reasoning": Decision(0.9),
            "action_safe": Decision(0.99),
            "task_complete": Decision(0.99),
        },
        deterministic_complete=False,
    )
    assert decision.allowed is False
    assert decision.route == "codex_reasoning"


def test_delete_hard_rule_rejects_unknown_or_unmatched_target():
    assert hard_rule_allows_delete(auto_clean_enabled=True, platform="unknown", target_matches=True) is False
    assert hard_rule_allows_delete(auto_clean_enabled=True, platform="DeepSeek", target_matches=False) is False


def test_failed_or_blocked_step_status_never_allows_action():
    decision = evaluate_step(
        state={}, intended_action="click", risk=ActionRisk.NORMAL,
        jev_results={
            "step_status": Decision("failed", confidence=0.99),
            "next_route": Decision("computer_action", confidence=0.99),
            "action_safe": Decision(1.0),
        },
    )
    assert decision.allowed is False
    assert decision.route == "retry"


def test_task_complete_requires_jev_and_deterministic_completion():
    decision = evaluate_step(
        state={}, intended_action="finish", risk=ActionRisk.NORMAL,
        jev_results={
            "step_status": Decision("success", confidence=0.99),
            "next_route": Decision("finish", confidence=0.99),
            "action_safe": Decision(1.0),
            "task_complete": Decision(0.95),
        }, deterministic_complete=True,
    )
    assert decision.allowed is True

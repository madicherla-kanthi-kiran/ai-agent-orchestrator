import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))

from orchestrator.guardrails import (
    BudgetTracker,
    GuardrailPolicy,
    classify,
    redact,
    redact_obj,
    worst_risk,
)
from orchestrator.models import Step
from orchestrator.tools import Tool, ToolError, ToolRegistry, default_registry


def test_registry_call_and_schemas():
    registry = default_registry()
    assert registry.call("calculator", {"expression": "2 + 3 * 4"}) == "14"
    assert registry.call("word_count", {"text": "a b c"}) == "3"
    names = [s["name"] for s in registry.schemas()]
    assert "send_message" in names and names == sorted(names)


def test_registry_validation_errors():
    registry = default_registry()
    with pytest.raises(ToolError, match="missing required"):
        registry.call("echo", {})
    with pytest.raises(ToolError, match="must be string"):
        registry.call("echo", {"text": 42})
    with pytest.raises(ToolError, match="unexpected"):
        registry.call("echo", {"text": "hi", "extra": 1})
    with pytest.raises(ToolError, match="unknown tool"):
        registry.call("nope", {})


def test_registry_enum_and_duplicate():
    registry = ToolRegistry()
    tool = Tool(
        "pick", "pick one", lambda choice: choice,
        {"type": "object",
         "properties": {"choice": {"type": "string", "enum": ["a", "b"]}},
         "required": ["choice"], "additionalProperties": False},
    )
    registry.register(tool)
    assert registry.call("pick", {"choice": "a"}) == "a"
    with pytest.raises(ToolError, match="must be one of"):
        registry.call("pick", {"choice": "z"})
    with pytest.raises(ToolError, match="already registered"):
        registry.register(tool)


def test_calculator_rejects_code_and_division_by_zero():
    registry = default_registry()
    with pytest.raises(ToolError):
        registry.call("calculator", {"expression": "__import__('os').system('x')"})
    with pytest.raises(ToolError, match="division by zero"):
        registry.call("calculator", {"expression": "1 / 0"})


def test_classify_and_worst_risk():
    assert classify("open notes") == "safe"
    assert classify("send the file") == "risky"
    assert classify("drop table users") == "blocked"
    assert worst_risk("safe", "risky") == "risky"
    assert worst_risk("risky", "blocked", "safe") == "blocked"


def test_redact_secrets_and_pii():
    fake_key = "sk-" + "a" * 24
    text = f"key {fake_key} mail demo.user@example.com token=abc123"
    out = redact(text)
    assert fake_key not in out
    assert "demo.user@example.com" not in out
    assert "abc123" not in out
    assert "[REDACTED" in out
    assert redact_obj({"nested": ["demo.user@example.com"]}) == {
        "nested": ["[REDACTED:email]"]
    }


def test_policy_allowlist_denylist_and_arg_size():
    policy = GuardrailPolicy(allowed_tools={"echo"}, max_arg_chars=10)
    assert policy.check_tool("echo").allowed
    assert not policy.check_tool("calculator").allowed
    assert not GuardrailPolicy(denied_tools={"echo"}).check_tool("echo").allowed
    big = Step("echo x", args={"text": "x" * 50}, tool="echo")
    assert not policy.check_step(big).allowed


def test_budget_tracker_limits():
    budget = BudgetTracker(GuardrailPolicy(max_steps=2, max_total_cost=1.5))
    assert budget.consume(1.0).allowed
    assert not budget.consume(1.0).allowed  # would exceed cost
    assert budget.consume(0.5).allowed
    assert not budget.consume(0.1).allowed  # step limit reached
    assert budget.remaining_cost == 0.0

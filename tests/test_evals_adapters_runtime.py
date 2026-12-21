import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))

from orchestrator import adapters
from orchestrator.agent import AgentRuntime, make_runtime
from orchestrator.approval import ApprovalGate
from orchestrator.evals import EvalCase, EvalRunner, default_cases
from orchestrator.guardrails import GuardrailPolicy
from orchestrator.tools import Tool, default_registry


def test_runtime_end_to_end():
    runtime = make_runtime()
    report = runtime.run_goal("calculate 6 * 7 then echo done")
    assert report.statuses == ["ok", "ok"]
    assert report.results[0].detail == "42"
    assert report.results[0].agent == "analyst"
    assert runtime.memory.get("last_goal").startswith("calculate")
    assert runtime.audit.verify() is True
    events = [e["event"] for e in runtime.audit.events]
    assert events[0] == "plan_created"
    assert "routed" in events and "executed" in events


def test_runtime_approval_resume_and_deny():
    runtime = AgentRuntime(approval=ApprovalGate())
    report = runtime.run_goal("send message to team: hi")
    assert report.statuses == ["needs-confirmation"]
    request = runtime.approval.pending()[0]
    assert runtime.resume(request.id).status == "needs-confirmation"
    runtime.approval.approve(request.id, decided_by="tester")
    resumed = runtime.resume(request.id)
    assert resumed.status == "ok"
    assert "queued message to team" in resumed.detail

    runtime = AgentRuntime(approval=ApprovalGate())
    runtime.run_goal("delete note shopping")
    request = runtime.approval.pending()[0]
    runtime.approval.deny(request.id, decided_by="tester")
    assert runtime.resume(request.id).status == "blocked"
    assert runtime.resume("req-999").status == "failed"


def test_runtime_guardrails_budget_and_allowlist():
    runtime = AgentRuntime(policy=GuardrailPolicy(max_total_cost=1.5))
    report = runtime.run_goal("echo one then echo two then echo three")
    assert report.statuses == ["ok", "blocked"]
    assert "budget" in report.results[1].detail

    runtime = AgentRuntime(policy=GuardrailPolicy(allowed_tools={"echo"}))
    report = runtime.run_goal("calculate 2 + 2")
    assert report.statuses == ["blocked"]
    assert "allowlist" in report.results[0].detail


def test_runtime_dry_run_and_tool_failure_stops_plan():
    runtime = make_runtime(dry_run=True)
    assert runtime.run_goal("echo hi").statuses == ["dry-run"]

    runtime = make_runtime()
    report = runtime.run_goal("calculate 1 / 0 then echo never")
    assert report.statuses == ["failed"]


def test_runtime_custom_tool_and_audit_redaction():
    registry = default_registry()
    registry.register(Tool(
        "shout", "Uppercase text.", lambda text: text.upper(),
        {"type": "object", "properties": {"text": {"type": "string"}},
         "required": ["text"], "additionalProperties": False},
    ))
    runtime = AgentRuntime(registry=registry)
    step_report = runtime.run_goal("echo mail demo.user@example.com")
    assert step_report.statuses == ["ok"]
    assert "demo.user@example.com" not in runtime.audit.to_json()
    assert "demo.user@example.com" not in str(runtime.memory.search())


def test_eval_harness_default_cases_pass():
    report = EvalRunner(lambda approve: make_runtime(approve)).run(default_cases())
    assert report.pass_rate == 1.0
    assert report.mean_score == 1.0
    data = report.to_dict()
    assert data["total"] == len(default_cases())
    assert data["passed"] == data["total"]


def test_eval_harness_scores_partial_failure():
    case = EvalCase("wrong", "echo hello", ("ok",), ("goodbye",))
    report = EvalRunner(lambda approve: make_runtime(approve)).run([case])
    assert report.pass_rate == 0.0
    assert 0.0 < report.results[0].score < 1.0
    assert report.results[0].failures


def test_adapters_mcp_schema_and_optional_imports():
    tools = adapters.to_mcp_tools(default_registry())
    calculator = next(t for t in tools if t["name"] == "calculator")
    assert calculator["inputSchema"]["required"] == ["expression"]
    availability = adapters.available_adapters()
    assert set(availability) == {"langgraph", "crewai", "mcp"}
    if not availability["langgraph"]:
        with pytest.raises(ImportError, match="langgraph is not installed"):
            adapters.langgraph_node(make_runtime())
    if not availability["crewai"]:
        tool = default_registry().get("echo")
        with pytest.raises(ImportError, match="crewai is not installed"):
            adapters.crewai_tool(tool)

"""Agent runtime: plan -> route -> guardrails -> approval -> execute.

This is the integrated path that ties the pieces together:

1. **Planner** breaks the goal into structured steps.
2. **Router** assigns each step an agent and tool, with a reason.
3. **Guardrails** check the tool allowlist, argument size and the
   run budget (step limit + total cost), and redact secrets/PII.
4. **Approval gate** pauses risky steps for a human; a pending step
   can be resumed after ``approve()`` without re-running the plan.
5. **Tool registry** validates arguments against the tool schema
   before the handler runs.
6. **Memory** stores the (redacted) goal and outcome; **audit log**
   hash-chains every transition.

A step only calls a tool when the planner produced arguments for it
(or the tool needs none); a bare verb like "summarise" with no text is
recorded as a plain completed action, matching the original core.
Blocked and failed steps stop the plan; steps waiting on approval do
not block later independent steps.
"""
import json
from dataclasses import dataclass, field

from .approval import ApprovalGate
from .audit import AuditLog
from .guardrails import BudgetTracker, GuardrailPolicy, classify, redact, worst_risk
from .memory import InMemoryMemory
from .models import Result
from .planner import Planner
from .router import Router
from .tools import ToolError, default_registry


@dataclass
class RunReport:
    goal: str
    results: list = field(default_factory=list)

    @property
    def statuses(self):
        return [r.status for r in self.results]

    @property
    def ok(self):
        return all(r.status in ("ok", "dry-run") for r in self.results)


class AgentRuntime:
    def __init__(
        self,
        registry=None,
        planner=None,
        router=None,
        memory=None,
        audit=None,
        policy=None,
        approval=None,
        dry_run=False,
    ):
        self.registry = registry or default_registry()
        self.planner = planner or Planner()
        self.router = router or Router()
        self.memory = memory or InMemoryMemory()
        self.audit = audit or AuditLog()
        self.policy = policy or GuardrailPolicy()
        self.approval = approval or ApprovalGate()
        self.dry_run = dry_run
        self._pending = {}  # request_id -> (step, budget)
        self._run_count = 0

    # -- main entry point --
    def run_goal(self, goal):
        self._run_count += 1
        plan = self.planner.make_plan(goal)
        problems = self.planner.validate_plan(plan.steps)
        self.audit.record(
            "plan_created", goal=goal, steps=len(plan.steps), problems=problems
        )
        budget = BudgetTracker(self.policy)
        results = []
        for step in plan.steps:
            result = self._run_step(step, budget)
            results.append(result)
            if result.status in ("blocked", "failed"):
                break
        report = RunReport(goal=goal, results=results)
        self.memory.put(
            f"run:{self._run_count}",
            {"goal": goal, "statuses": report.statuses},
            tags=("run",),
        )
        self.memory.put("last_goal", goal, tags=("run",))
        self.audit.record("run_finished", goal=goal, statuses=report.statuses)
        return report

    def resume(self, request_id):
        """Execute a step whose approval request has been approved."""
        request = self.approval.requests.get(request_id)
        if request is None or request_id not in self._pending:
            return Result(
                step=_placeholder(request_id), status="failed",
                detail=f"no pending step for {request_id}",
            )
        if request.status == "pending":
            step, _ = self._pending[request_id]
            return Result(step, "needs-confirmation",
                          f"approval {request_id} still pending",
                          tool=step.tool, agent=step.agent)
        if request.status == "denied":
            step, _ = self._pending.pop(request_id)
            self.audit.record("approval_denied", request=request_id,
                              action=step.action)
            return Result(step, "blocked",
                          f"approval {request_id} denied by {request.decided_by}",
                          tool=step.tool, agent=step.agent)
        step, budget = self._pending.pop(request_id)
        self.audit.record("approval_granted", request=request_id,
                          action=step.action, decided_by=request.decided_by)
        return self._execute(step, budget)

    # -- internals --
    def _run_step(self, step, budget):
        decision = self.router.route(step)
        step.agent = decision.agent
        if step.tool is None:
            step.tool = decision.tool
        self.audit.record(
            "routed", action=step.action, agent=decision.agent,
            tool=step.tool, score=decision.score, reason=decision.reason,
        )

        guardrail = self.policy.check_step(step)
        if not guardrail.allowed:
            self.audit.record("guardrail_blocked", action=step.action,
                              reason=guardrail.reason)
            return Result(step, "blocked", guardrail.reason,
                          tool=step.tool, agent=step.agent)

        tool = self.registry.get(step.tool) if step.tool else None
        text_risk = classify(step.action + " " + json.dumps(step.args, default=str))
        risk = worst_risk(text_risk, tool.risk if tool else "safe")
        approval = self.approval.decide(
            step, risk, reason=f"risk={risk} tool={step.tool}"
        )
        if approval.status == "blocked":
            self.audit.record("blocked", action=step.action, risk=risk)
            return Result(step, "blocked", f"decider={risk}",
                          tool=step.tool, agent=step.agent)
        if not approval.allowed:
            self._pending[approval.request.id] = (step, budget)
            self.audit.record(
                "approval_requested", request=approval.request.id,
                action=step.action, tool=step.tool, risk=risk,
            )
            return Result(
                step, "needs-confirmation",
                f"{approval.reason} ({approval.request.id})",
                tool=step.tool, agent=step.agent,
            )
        return self._execute(step, budget)

    def _execute(self, step, budget):
        charge = budget.consume(step.cost)
        if not charge.allowed:
            self.audit.record("budget_exceeded", action=step.action,
                              reason=charge.reason)
            return Result(step, "blocked", charge.reason,
                          tool=step.tool, agent=step.agent)
        if self.dry_run:
            self.audit.record("dry_run", action=step.action, tool=step.tool)
            return Result(step, "dry-run", "would execute",
                          tool=step.tool, agent=step.agent)
        tool = self.registry.get(step.tool) if step.tool else None
        required = (tool.parameters or {}).get("required", []) if tool else []
        try:
            if tool is not None and (step.args or not required):
                detail = self.registry.call(step.tool, step.args)
            else:
                detail = f"done: {step.action}"
        except ToolError as exc:
            self.audit.record("tool_failed", action=step.action,
                              tool=step.tool, error=str(exc))
            return Result(step, "failed", redact(str(exc)),
                          tool=step.tool, agent=step.agent)
        except Exception as exc:  # handler bug: record, stop the plan
            self.audit.record("tool_failed", action=step.action,
                              tool=step.tool, error=str(exc))
            return Result(step, "failed", redact(str(exc)),
                          tool=step.tool, agent=step.agent)
        detail = redact(detail)
        self.memory.put("last_result", detail, tags=("result",))
        self.audit.record("executed", action=step.action, tool=step.tool,
                          agent=step.agent, detail=detail)
        return Result(step, "ok", detail, tool=step.tool, agent=step.agent)


def _placeholder(request_id):
    from .models import Step

    return Step(action=f"resume {request_id}")


def make_runtime(approve_risky=False, **kwargs):
    """Fresh runtime; risky steps auto-approve or wait for a human."""
    if "approval" not in kwargs:
        kwargs["approval"] = ApprovalGate(
            approver=(lambda request: True) if approve_risky else None
        )
    return AgentRuntime(**kwargs)

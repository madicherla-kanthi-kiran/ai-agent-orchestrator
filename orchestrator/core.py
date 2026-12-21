"""Original lightweight core: Planner -> Decider -> SafetyGate -> Executor.

Kept as the simple, dependency-free entry point with the same public
API as the first version. The planner, risk classification and
redaction now come from the shared modules, and audit entries are
redacted before they are stored. For routing, tool schemas, memory,
budgets and resumable approvals, use ``orchestrator.agent.AgentRuntime``.
"""
import json
import time
from dataclasses import dataclass, field

from .guardrails import classify, redact
from .models import Result, Step
from .planner import Planner

__all__ = [
    "Step", "Result", "Planner", "Decider", "SafetyGate", "Executor",
    "Orchestrator",
]


class Decider:
    """Fast local judgment before the planner's step runs."""

    def judge(self, step):
        return classify(step.action + " " + json.dumps(step.args, default=str))


class SafetyGate:
    """Blocked actions never run; risky ones need confirmation."""

    def __init__(self, confirm=None):
        self.confirm = confirm or (lambda step: False)

    def check(self, step, verdict):
        if verdict == "blocked":
            return "blocked"
        if verdict == "risky" and not self.confirm(step):
            return "needs-confirmation"
        return "ok"


class Executor:
    """Dispatch table of tools by first verb of the action."""

    def __init__(self, tools=None):
        self.tools = tools or {}

    def run(self, step):
        fn = self.tools.get(step.action.split()[0].lower()) if step.action else None
        if fn:
            return str(fn(**step.args))
        return f"done: {step.action}"


@dataclass
class Orchestrator:
    planner: object = field(default_factory=Planner)
    decider: object = field(default_factory=Decider)
    gate: object = field(default_factory=SafetyGate)
    executor: object = field(default_factory=Executor)
    dry_run: bool = False
    max_steps: int = 25
    max_retries: int = 0
    retry_delay_s: float = 0.0
    audit: list = field(default_factory=list)

    def run_goal(self, goal):
        results = []
        for idx, step in enumerate(self.planner.plan(goal)):
            start = time.perf_counter()
            if idx >= self.max_steps:
                result = Result(step, "budget-exceeded",
                                f"step limit {self.max_steps} reached", attempts=0)
                self._record(result)
                results.append(result)
                break
            verdict = self.decider.judge(step)
            gate = self.gate.check(step, verdict)
            if gate != "ok":
                result = Result(step, gate, f"decider={verdict}", attempts=0)
            elif self.dry_run:
                result = Result(step, "dry-run", "would execute", attempts=0)
            else:
                attempts = 0
                while True:
                    attempts += 1
                    try:
                        result = Result(step, "ok", redact(self.executor.run(step)),
                                        attempts=attempts)
                        break
                    except Exception as exc:
                        if attempts > self.max_retries:
                            result = Result(step, "failed", redact(str(exc)),
                                            attempts=attempts)
                            break
                        if self.retry_delay_s:
                            time.sleep(self.retry_delay_s)
            result.duration_ms = (time.perf_counter() - start) * 1000.0
            self._record(result)
            results.append(result)
            if result.status in ("blocked", "failed"):
                break
        return results

    def _record(self, result):
        self.audit.append({
            "ts": time.time(),
            "action": redact(result.step.action),
            "status": result.status,
            "detail": result.detail,
            "attempts": result.attempts,
        })

    def summary(self):
        by_status = {}
        for entry in self.audit:
            by_status[entry["status"]] = by_status.get(entry["status"], 0) + 1
        return {"total": len(self.audit), "by_status": by_status}

    def audit_json(self):
        return json.dumps(self.audit, indent=2)

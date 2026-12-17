"""Planner -> Decider -> Safety gate -> Executor, with dry-run and audit log."""
from dataclasses import dataclass, field
import json, re, time

RISKY = re.compile(r"\b(delete|remove|pay|send|publish|deploy|password|secret|transfer)\b", re.I)
BLOCKED = re.compile(r"\b(rm\s+-rf|drop\s+table|format\s+disk)\b", re.I)

@dataclass
class Step:
    action: str
    args: dict = field(default_factory=dict)

@dataclass
class Result:
    step: Step
    status: str  # ok | dry-run | blocked | needs-confirmation | failed | budget-exceeded
    detail: str = ""
    attempts: int = 1
    duration_ms: float = 0.0

class Decider:
    """Fast local judgment before the planner's step runs."""
    def judge(self, step):
        text=step.action+" "+json.dumps(step.args)
        if BLOCKED.search(text): return "blocked"
        if RISKY.search(text): return "risky"
        return "safe"

class SafetyGate:
    def __init__(self, confirm=None):
        self.confirm=confirm or (lambda step: False)
    def check(self, step, verdict):
        if verdict=="blocked": return "blocked"
        if verdict=="risky" and not self.confirm(step): return "needs-confirmation"
        return "ok"

class Planner:
    """Turns a goal into ordered steps. Swap with a model-backed planner."""
    def plan(self, goal):
        parts=[p.strip() for p in re.split(r"\bthen\b|;", goal) if p.strip()]
        return [Step(action=p) for p in parts] or [Step(action=goal)]

class Executor:
    def __init__(self, tools=None):
        self.tools=tools or {}
    def run(self, step):
        fn=self.tools.get(step.action.split()[0].lower())
        if fn: return str(fn(**step.args))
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
        steps = self.planner.plan(goal)
        for idx, step in enumerate(steps):
            t0 = time.perf_counter()
            if idx >= self.max_steps:
                r = Result(step, "budget-exceeded", f"step limit {self.max_steps} reached", attempts=0, duration_ms=0.0)
                self.audit.append({"ts": time.time(), "action": step.action, "status": r.status, "detail": r.detail, "attempts": 0})
                results.append(r)
                break
            verdict = self.decider.judge(step)
            gate = self.gate.check(step, verdict)
            attempts = 0
            if gate != "ok":
                r = Result(step, gate, f"decider={verdict}", attempts=0)
            elif self.dry_run:
                r = Result(step, "dry-run", "would execute", attempts=0)
            else:
                last_err = None
                out = None
                for attempt in range(self.max_retries + 1):
                    attempts = attempt + 1
                    try:
                        out = self.executor.run(step)
                        last_err = None
                        break
                    except Exception as exc:
                        last_err = exc
                        if attempt < self.max_retries and self.retry_delay_s > 0:
                            time.sleep(self.retry_delay_s * (2 ** attempt))
                if last_err is None:
                    r = Result(step, "ok", str(out), attempts=attempts)
                else:
                    r = Result(step, "failed", str(last_err), attempts=attempts)
            r.duration_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            self.audit.append({
                "ts": time.time(),
                "action": step.action,
                "status": r.status,
                "detail": r.detail,
                "attempts": r.attempts,
                "duration_ms": r.duration_ms,
            })
            results.append(r)
            if r.status in ("blocked", "failed", "budget-exceeded"):
                break
        return results

    def summary(self) -> dict:
        counts: dict[str, int] = {}
        for entry in self.audit:
            st = entry["status"]
            counts[st] = counts.get(st, 0) + 1
        return {"total_events": len(self.audit), "by_status": counts}

    def audit_json(self):
        return json.dumps(self.audit, indent=2)

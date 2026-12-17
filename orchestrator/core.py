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
    status: str  # ok | dry-run | blocked | needs-confirmation | failed
    detail: str = ""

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
    audit: list = field(default_factory=list)
    def run_goal(self, goal):
        results=[]
        for step in self.planner.plan(goal):
            verdict=self.decider.judge(step)
            gate=self.gate.check(step, verdict)
            if gate!="ok":
                r=Result(step, gate, f"decider={verdict}")
            elif self.dry_run:
                r=Result(step, "dry-run", "would execute")
            else:
                try: r=Result(step, "ok", self.executor.run(step))
                except Exception as e: r=Result(step, "failed", str(e))
            self.audit.append({"ts":time.time(),"action":step.action,"status":r.status,"detail":r.detail})
            results.append(r)
            if r.status in ("blocked","failed"): break
        return results
    def audit_json(self): return json.dumps(self.audit, indent=2)

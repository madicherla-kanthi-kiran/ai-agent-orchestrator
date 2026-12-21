"""End-to-end demo: plan -> route -> guardrail -> approval -> audit.

    python -m orchestrator.demo      (or: python demo.py)

Everything is local and deterministic: the "send" tool only simulates
sending, and the email/token below are fake examples used to show
redaction. No network, no API keys.
"""
from .agent import AgentRuntime, make_runtime
from .approval import ApprovalGate
from .evals import EvalRunner, default_cases
from .guardrails import GuardrailPolicy, redact
from .memory import SqliteMemory


def main():
    print("=== 1. Plan -> route -> tool (safe steps run immediately) ===")
    runtime = AgentRuntime(memory=SqliteMemory(":memory:"))
    goal = "calculate 12 * (3 + 4) then count words in agents plan and act"
    plan = runtime.planner.make_plan(goal)
    for index, step in enumerate(plan.steps):
        route = runtime.router.route(step)
        print(f"  step {index}: {step.action!r} tool={step.tool} "
              f"args={step.args} -> agent={route.agent} ({route.reason})")
    report = runtime.run_goal(goal)
    for result in report.results:
        print(f"  [{result.status}] agent={result.agent} tool={result.tool} "
              f"-> {result.detail}")

    print("\n=== 2. Guardrails: redaction + allowlist ===")
    sample = "mail me at demo.user@example.com with token=example-secret-value"
    print(f"  before: {sample}")
    print(f"  after:  {redact(sample)}")
    restricted = AgentRuntime(policy=GuardrailPolicy(allowed_tools={"echo"}))
    blocked = restricted.run_goal("calculate 2 + 2")
    print(f"  allowlist={{'echo'}} on calculator -> "
          f"[{blocked.results[0].status}] {blocked.results[0].detail}")

    print("\n=== 3. Human approval gate (risky step waits, then resumes) ===")
    gated = AgentRuntime(approval=ApprovalGate())  # no auto-approver
    report = gated.run_goal("send message to team: standup moved to 10am")
    result = report.results[0]
    print(f"  [{result.status}] {result.detail}")
    request = gated.approval.pending()[0]
    print(f"  pending request {request.id}: {request.action!r} risk={request.risk}")
    gated.approval.approve(request.id, decided_by="demo-human")
    resumed = gated.resume(request.id)
    print(f"  after approval -> [{resumed.status}] {resumed.detail}")

    print("\n=== 4. Blocked action stops the plan ===")
    report = gated.run_goal("rm -rf / then echo never runs")
    for result in report.results:
        print(f"  [{result.status}] {result.step.action} -> {result.detail}")

    print("\n=== 5. Memory + audit ===")
    print(f"  memory keys: {runtime.memory.keys()}")
    print(f"  last_goal: {runtime.memory.get('last_goal')!r}")
    print(f"  audit events: {len(gated.audit)}  "
          f"hash chain valid: {gated.audit.verify()}")
    for event in gated.audit.events:
        print(f"    #{event['seq']} {event['event']:<18} "
              f"hash={event['hash'][:12]}...")

    print("\n=== 6. Eval harness (deterministic cases) ===")
    eval_report = EvalRunner(lambda approve: make_runtime(approve)).run(
        default_cases()
    )
    print(eval_report.summary())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

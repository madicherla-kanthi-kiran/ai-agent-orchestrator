"""CLI.

    python -m orchestrator.cli "open notes then summarise"
    python -m orchestrator.cli "calculate 6 * 7" --advanced
    python -m orchestrator.cli "send message to team: hi" --advanced --yes

Default mode is the original lightweight core. ``--advanced`` runs the
full runtime (planner -> router -> guardrails -> approval -> tools ->
memory -> audit) and shows the agent/tool chosen for each step.
``--yes`` approves risky steps; without it they wait for confirmation.
"""
import argparse


def main(argv=None):
    parser = argparse.ArgumentParser(prog="orchestrator")
    parser.add_argument("goal")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--yes", action="store_true", help="confirm risky steps")
    parser.add_argument(
        "--advanced", action="store_true",
        help="use the full agent runtime with routing, tools and audit",
    )
    parser.add_argument(
        "--audit", action="store_true",
        help="with --advanced, also print the audit log as JSON",
    )
    args = parser.parse_args(argv)

    if args.advanced:
        from .agent import make_runtime

        runtime = make_runtime(approve_risky=args.yes, dry_run=args.dry_run)
        report = runtime.run_goal(args.goal)
        for result in report.results:
            route = f" agent={result.agent} tool={result.tool}"
            print(f"[{result.status}] {result.step.action} —{route} — {result.detail}")
        if args.audit:
            print(runtime.audit.to_json())
        return 0

    from .core import Orchestrator, SafetyGate

    orch = Orchestrator(
        dry_run=args.dry_run, gate=SafetyGate(confirm=lambda step: args.yes)
    )
    for result in orch.run_goal(args.goal):
        print(f"[{result.status}] {result.step.action} — {result.detail}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

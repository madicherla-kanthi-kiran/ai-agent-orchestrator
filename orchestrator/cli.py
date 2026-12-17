"""CLI: python -m orchestrator.cli "open notes then summarise" [--dry-run]"""
import argparse
from .core import Orchestrator
def main(argv=None):
    p=argparse.ArgumentParser(prog="orchestrator")
    p.add_argument("goal"); p.add_argument("--dry-run",action="store_true")
    p.add_argument("--yes",action="store_true",help="confirm risky steps")
    a=p.parse_args(argv)
    from .core import SafetyGate
    orch=Orchestrator(dry_run=a.dry_run, gate=SafetyGate(confirm=lambda s: a.yes))
    for r in orch.run_goal(a.goal):
        print(f"[{r.status}] {r.step.action} — {r.detail}")
    return 0
if __name__=="__main__": raise SystemExit(main())

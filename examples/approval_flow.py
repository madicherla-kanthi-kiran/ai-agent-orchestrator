"""Runnable example: a risky step waits, then resumes after approval.

Run from the repository root:  python examples/approval_flow.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orchestrator import AgentRuntime, ApprovalGate


def main() -> None:
    runtime = AgentRuntime(approval=ApprovalGate())
    report = runtime.run_goal(
        "calculate 12 * (3 + 4) then send message to team: result ready")
    print("statuses:", report.statuses)
    pending = runtime.approval.pending()
    if pending:
        runtime.approval.approve(pending[0].id, decided_by="example")
        print("resumed:", runtime.resume(pending[0].id))
    print("audit valid:", runtime.audit.verify())


if __name__ == "__main__":
    main()

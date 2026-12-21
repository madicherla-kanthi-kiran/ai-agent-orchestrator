"""Checkpoint a run, simulate a restart, and resume from disk.

Run from the repository root:  python examples/checkpoint_resume.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import tempfile

from orchestrator import CheckpointStore, SlidingWindowLimiter


def main() -> None:
    with tempfile.TemporaryDirectory() as directory:
        store = CheckpointStore(directory)
        # A long run saves progress after each step.
        for step in range(1, 4):
            store.save("demo-run", {"goal": "summarise report",
                                    "completed_steps": step})
        # ... process restarts here; a fresh store sees the same files.
        resumed = CheckpointStore(directory).load("demo-run")
        print(f"resumed at step {resumed.state['completed_steps']} "
              f"of goal {resumed.state['goal']!r}")

    limiter = SlidingWindowLimiter(limit=2, window_seconds=60)
    for attempt in range(1, 4):
        decision = limiter.try_acquire("search-tool")
        print(f"call {attempt}: allowed={decision.allowed} "
              f"retry_after={decision.retry_after_seconds:.0f}s")


if __name__ == "__main__":
    main()

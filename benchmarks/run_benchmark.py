"""Benchmark: deterministic eval tasks + runtime throughput.

    python benchmarks/run_benchmark.py

Part 1 runs the eval case set (fixed goals, expected statuses/output)
and reports the pass rate — this is the correctness number. Part 2
measures how fast the full runtime (plan, route, guardrails, approval,
tool call, memory, audit) processes goals locally. Exits non-zero if
any eval case fails, so it can gate CI.
"""
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))

from orchestrator.agent import make_runtime
from orchestrator.evals import EvalRunner, default_cases


def main():
    report = EvalRunner(lambda approve: make_runtime(approve)).run(default_cases())
    print("== deterministic tasks ==")
    print(report.summary())

    print("\n== throughput (full runtime, in-memory memory/audit) ==")
    runtime = make_runtime(approve_risky=True)
    goal = "calculate 12 * (3 + 4) then echo done then count words in a b c"
    n = 1000
    start = time.perf_counter()
    for _ in range(n):
        runtime.run_goal(goal)
    elapsed = time.perf_counter() - start
    print(f"{n} goals (3 steps each) in {elapsed:.3f}s = {n / elapsed:.0f} goals/s")
    print(f"audit events recorded: {len(runtime.audit)} "
          f"(hash chain valid: {runtime.audit.verify()})")

    return 0 if report.pass_rate == 1.0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

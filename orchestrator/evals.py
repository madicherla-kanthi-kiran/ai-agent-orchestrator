"""Evaluation harness: deterministic cases, scored pass/fail.

Each case runs a goal through a fresh runtime and checks the step
statuses and output text. The score is the fraction of checks that
passed, so a case can partially pass; the report aggregates pass rate
(all checks green) and mean score. No model judging, no network — the
same cases always produce the same numbers, which makes this usable
as a regression gate in CI and as the benchmark task set.
"""
from dataclasses import dataclass, field


@dataclass
class EvalCase:
    name: str
    goal: str
    expected_statuses: tuple = ()
    expected_contains: tuple = ()
    approve_risky: bool = False


@dataclass
class EvalResult:
    case: EvalCase
    statuses: list
    output: str
    score: float
    failures: list = field(default_factory=list)

    @property
    def passed(self):
        return not self.failures


@dataclass
class EvalReport:
    results: list

    @property
    def total(self):
        return len(self.results)

    @property
    def passed(self):
        return sum(1 for r in self.results if r.passed)

    @property
    def pass_rate(self):
        return self.passed / self.total if self.total else 0.0

    @property
    def mean_score(self):
        if not self.results:
            return 0.0
        return sum(r.score for r in self.results) / len(self.results)

    def to_dict(self):
        return {
            "total": self.total,
            "passed": self.passed,
            "pass_rate": round(self.pass_rate, 4),
            "mean_score": round(self.mean_score, 4),
            "cases": [
                {
                    "name": r.case.name,
                    "passed": r.passed,
                    "score": round(r.score, 4),
                    "statuses": r.statuses,
                    "failures": r.failures,
                }
                for r in self.results
            ],
        }

    def summary(self):
        lines = [
            f"{'PASS' if r.passed else 'FAIL'}  {r.case.name}  "
            f"statuses={r.statuses} score={r.score:.2f}"
            + (f"  failures={r.failures}" if r.failures else "")
            for r in self.results
        ]
        lines.append(
            f"pass rate: {self.passed}/{self.total} = {self.pass_rate:.1%}  "
            f"mean score: {self.mean_score:.2f}"
        )
        return "\n".join(lines)


class EvalRunner:
    """``runtime_factory(approve_risky)`` must return a fresh runtime."""

    def __init__(self, runtime_factory):
        self.runtime_factory = runtime_factory

    def run_case(self, case):
        runtime = self.runtime_factory(case.approve_risky)
        report = runtime.run_goal(case.goal)
        statuses = [r.status for r in report.results]
        output = "\n".join(r.detail for r in report.results)
        checks, failures = 0, []
        for index, expected in enumerate(case.expected_statuses):
            checks += 1
            actual = statuses[index] if index < len(statuses) else "<missing>"
            if actual != expected:
                failures.append(
                    f"step {index}: expected status {expected!r}, got {actual!r}"
                )
        if len(statuses) != len(case.expected_statuses) and case.expected_statuses:
            checks += 1
            failures.append(
                f"expected {len(case.expected_statuses)} steps, got {len(statuses)}"
            )
        for needle in case.expected_contains:
            checks += 1
            if needle not in output:
                failures.append(f"output missing {needle!r}")
        score = (checks - len(failures)) / checks if checks else 1.0
        return EvalResult(case, statuses, output, score, failures)

    def run(self, cases):
        return EvalReport([self.run_case(case) for case in cases])


def default_cases():
    """Deterministic task set covering the main behaviours."""
    return [
        EvalCase("calculator", "calculate 12 * (3 + 4)",
                 ("ok",), ("84",)),
        EvalCase("calculator-precedence", "calculate 2 + 3 * 4",
                 ("ok",), ("14",)),
        EvalCase("echo", "echo hello agents", ("ok",), ("hello agents",)),
        EvalCase("word-count", "count words in the quick brown fox",
                 ("ok",), ("4",)),
        EvalCase("slugify", "slugify Hello World Agents",
                 ("ok",), ("hello-world-agents",)),
        EvalCase("multi-step", "echo first then calculate 6 * 7",
                 ("ok", "ok"), ("first", "42")),
        EvalCase("summarise", "summarise Agents plan. Agents route. Agents act.",
                 ("ok",), ("Agents plan.",)),
        EvalCase("risky-denied", "send message to team: standup moved",
                 ("needs-confirmation",)),
        EvalCase("risky-approved", "send message to team: standup moved",
                 ("ok",), ("queued message to team",), approve_risky=True),
        EvalCase("delete-needs-approval", "delete note shopping",
                 ("needs-confirmation",)),
        EvalCase("blocked-stops-plan", "rm -rf / then echo never",
                 ("blocked",)),
        EvalCase("plain-action", "open notes then summarise",
                 ("ok", "ok")),
    ]

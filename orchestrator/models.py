"""Shared data types for plans, steps and results.

Kept in their own module so the planner, router, guardrails and runtime
can all use them without circular imports. ``orchestrator.core``
re-exports ``Step`` and ``Result`` for backwards compatibility.
"""
from dataclasses import dataclass, field


@dataclass
class Step:
    """One unit of work in a plan.

    ``action`` is the human-readable instruction. ``tool``/``agent`` are
    filled in by the planner or router when known. ``depends_on`` holds
    indices of earlier steps that must finish first. ``cost`` is an
    abstract budget unit (not money) charged against the run budget.
    """

    action: str
    args: dict = field(default_factory=dict)
    tool: str | None = None
    agent: str | None = None
    attempts: int = 1
    duration_ms: float = 0.0
    cost: float = 1.0
    depends_on: tuple = ()


@dataclass
class Result:
    """Outcome of one step.

    ``status`` is one of: ``ok``, ``dry-run``, ``blocked``,
    ``needs-confirmation``, ``failed``.
    """

    step: Step
    status: str
    detail: str = ""
    tool: str | None = None
    agent: str | None = None
    attempts: int = 1
    duration_ms: float = 0.0


@dataclass
class Plan:
    """A goal broken into ordered steps."""

    goal: str
    steps: list = field(default_factory=list)

    def __len__(self):
        return len(self.steps)

    def __iter__(self):
        return iter(self.steps)

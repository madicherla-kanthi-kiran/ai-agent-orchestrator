"""Planner: turn a goal into ordered, structured steps.

The built-in planner is rule-based and deterministic: it splits a goal
on ``then`` / ``;`` / newlines and recognises a few common intents
(calculate, echo, count words, summarise, slugify, send, delete note),
filling in the tool name and arguments for those. Anything else stays
as a plain action for the router/executor. A model-backed planner can
replace this class behind the same ``plan(goal) -> list[Step]``
interface; the rest of the system does not care where steps came from
because guardrails, approval and budgets check every step anyway.
"""
import re

from .models import Plan, Step

_SPLIT = re.compile(r"\bthen\b|;|\n", re.I)

_INTENTS = [
    (re.compile(r"^(?:calculate|compute|evaluate)\s+(.+)$", re.I),
     "calculator", lambda m: {"expression": m.group(1).strip()}),
    (re.compile(r"^echo\s+(.+)$", re.I),
     "echo", lambda m: {"text": m.group(1).strip()}),
    (re.compile(r"^count\s+(?:the\s+)?words?\s+(?:in|of)\s+(.+)$", re.I),
     "word_count", lambda m: {"text": m.group(1).strip()}),
    (re.compile(r"^(?:summarise|summarize)\s+(.+)$", re.I),
     "summarise", lambda m: {"text": m.group(1).strip()}),
    (re.compile(r"^slugify\s+(.+)$", re.I),
     "slugify", lambda m: {"text": m.group(1).strip()}),
    (re.compile(r"^send\s+(?:a\s+)?message\s+to\s+(.+?)\s*:\s*(.+)$", re.I),
     "send_message",
     lambda m: {"recipient": m.group(1).strip(), "message": m.group(2).strip()}),
    (re.compile(r"^delete\s+(?:the\s+)?note\s+(.+)$", re.I),
     "delete_note", lambda m: {"name": m.group(1).strip().strip("'\"")}),
]


class Planner:
    def __init__(self, max_steps=50):
        self.max_steps = max_steps

    def plan(self, goal):
        parts = [p.strip() for p in _SPLIT.split(goal) if p.strip()]
        steps = [self._step_for(part) for part in parts] or [Step(action=goal)]
        # Steps run in order; each depends on the previous one so a
        # failure can prune its dependents during replanning.
        for index, step in enumerate(steps):
            if index and not step.depends_on:
                step.depends_on = (index - 1,)
        return steps[: self.max_steps]

    def make_plan(self, goal):
        return Plan(goal=goal, steps=self.plan(goal))

    def _step_for(self, text):
        for pattern, tool, make_args in _INTENTS:
            match = pattern.match(text)
            if match:
                return Step(action=text, tool=tool, args=make_args(match))
        return Step(action=text)

    @staticmethod
    def validate_plan(steps):
        """Return a list of problems with a plan (empty means valid)."""
        problems = []
        if not steps:
            problems.append("plan has no steps")
        for index, step in enumerate(steps):
            if not step.action.strip():
                problems.append(f"step {index}: empty action")
            if step.cost <= 0:
                problems.append(f"step {index}: cost must be positive")
            for dep in step.depends_on:
                if dep < 0 or dep >= len(steps):
                    problems.append(f"step {index}: dependency {dep} out of range")
                elif dep >= index:
                    problems.append(
                        f"step {index}: dependency {dep} is not an earlier step"
                    )
        return problems

    @staticmethod
    def replan_after_failure(steps, failed_index):
        """Steps that can still run after ``failed_index`` failed.

        The failed step and anything that (transitively) depends on it
        are dropped; independent later steps are kept, with dependency
        indices remapped to the new list.
        """
        dropped = {failed_index}
        changed = True
        while changed:
            changed = False
            for index, step in enumerate(steps):
                if index not in dropped and dropped.intersection(step.depends_on):
                    dropped.add(index)
                    changed = True
        kept = [i for i in range(len(steps)) if i not in dropped]
        remap = {old: new for new, old in enumerate(kept)}
        result = []
        for old in kept:
            step = steps[old]
            result.append(Step(
                action=step.action,
                args=dict(step.args),
                tool=step.tool,
                agent=step.agent,
                cost=step.cost,
                depends_on=tuple(remap[d] for d in step.depends_on if d in remap),
            ))
        return result

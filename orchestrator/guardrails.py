"""Guardrails: risk classification, redaction, allowlists and budgets.

Everything here is deterministic and standard-library only, so the same
input always gets the same verdict. Redaction runs before anything is
written to the audit log or memory, so secrets and personal data that
appear in a goal or a tool result do not get persisted verbatim.
"""
import json
import re
from dataclasses import dataclass, field

RISKY = re.compile(
    r"\b(delete|remove|pay|send|publish|deploy|password|secret|transfer)\b", re.I
)
BLOCKED = re.compile(r"\b(rm\s+-rf|drop\s+table|format\s+disk)\b", re.I)

# Ordered so specific secret shapes are redacted before generic ones.
_REDACTIONS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
     "[REDACTED:private-key]"),
    (re.compile(r"\b(?:sk|pk)-[A-Za-z0-9_-]{8,}\b"), "[REDACTED:api-key]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "[REDACTED:api-key]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[REDACTED:api-key]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED:api-key]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"), "[REDACTED:api-key]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"), "[REDACTED:token]"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._-]{8,}"), "Bearer [REDACTED:token]"),
    (re.compile(r"(?i)\b(password|passwd|secret|token|api[_-]?key)\s*[:=]\s*\S+"),
     r"\1=[REDACTED]"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED:email]"),
    (re.compile(r"\b(?:\d[ -]?){12,18}\d\b"), "[REDACTED:number]"),
    (re.compile(r"(?<!\d)(?:\+\d{1,3}[ -]?)?(?:\d[ -]?){9}\d(?!\d)"), "[REDACTED:phone]"),
]


def redact(text):
    """Replace secrets and obvious personal data in ``text`` with markers."""
    if not isinstance(text, str):
        text = str(text)
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text


def redact_obj(value):
    """Recursively redact strings inside dicts/lists/tuples."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: redact_obj(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_obj(v) for v in value]
    return value


def classify(text):
    """Return ``blocked``, ``risky`` or ``safe`` for a piece of text."""
    if BLOCKED.search(text):
        return "blocked"
    if RISKY.search(text):
        return "risky"
    return "safe"


_RISK_ORDER = {"safe": 0, "risky": 1, "blocked": 2}


def worst_risk(*risks):
    """The most severe of several risk labels."""
    return max(risks, key=lambda r: _RISK_ORDER.get(r, 0))


@dataclass
class GuardrailDecision:
    allowed: bool
    reason: str = ""


@dataclass
class GuardrailPolicy:
    """Limits applied to every run.

    ``allowed_tools=None`` means any registered tool may run;
    ``denied_tools`` always wins. ``max_steps`` and ``max_total_cost``
    bound a single run so a looping or oversized plan stops instead of
    running away.
    """

    allowed_tools: set | None = None
    denied_tools: set = field(default_factory=set)
    max_steps: int = 50
    max_total_cost: float = 100.0
    max_arg_chars: int = 4000

    def check_tool(self, tool_name):
        if tool_name is None:
            return GuardrailDecision(True)
        if tool_name in self.denied_tools:
            return GuardrailDecision(False, f"tool '{tool_name}' is denied by policy")
        if self.allowed_tools is not None and tool_name not in self.allowed_tools:
            return GuardrailDecision(False, f"tool '{tool_name}' is not in the allowlist")
        return GuardrailDecision(True)

    def check_step(self, step):
        decision = self.check_tool(step.tool)
        if not decision.allowed:
            return decision
        size = len(json.dumps(step.args, default=str))
        if size > self.max_arg_chars:
            return GuardrailDecision(
                False, f"arguments too large ({size} > {self.max_arg_chars} chars)"
            )
        if step.cost <= 0:
            return GuardrailDecision(False, "step cost must be positive")
        return GuardrailDecision(True)


class BudgetTracker:
    """Charges steps and cost against a policy for one run."""

    def __init__(self, policy):
        self.policy = policy
        self.steps_used = 0
        self.cost_used = 0.0

    @property
    def remaining_cost(self):
        return self.policy.max_total_cost - self.cost_used

    def consume(self, cost=1.0):
        """Charge one step. Returns a GuardrailDecision."""
        if self.steps_used + 1 > self.policy.max_steps:
            return GuardrailDecision(
                False, f"step limit reached ({self.policy.max_steps})"
            )
        if self.cost_used + cost > self.policy.max_total_cost:
            return GuardrailDecision(
                False,
                f"budget exceeded (cost {self.cost_used + cost:g} > "
                f"{self.policy.max_total_cost:g})",
            )
        self.steps_used += 1
        self.cost_used += cost
        return GuardrailDecision(True)

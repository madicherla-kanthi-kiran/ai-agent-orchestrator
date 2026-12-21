"""Human approval gate for risky actions.

Safe steps pass straight through. Blocked steps never pass. Risky
steps create an approval request: if an ``approver`` callback is
configured (CLI prompt, chat button, test double) it decides
immediately; otherwise the request stays ``pending`` until a human
calls ``approve()``/``deny()`` — the runtime can then resume the step.
An approver that raises is treated as a denial, never as approval.
"""
from dataclasses import dataclass, field

from .guardrails import redact


@dataclass
class ApprovalRequest:
    id: str
    action: str
    tool: str | None
    risk: str
    reason: str = ""
    status: str = "pending"  # pending | approved | denied
    decided_by: str = ""


@dataclass
class ApprovalDecision:
    allowed: bool
    status: str  # approved | denied | pending | blocked
    request: ApprovalRequest | None = None
    reason: str = ""


@dataclass
class ApprovalGate:
    approver: object = None  # callable(ApprovalRequest) -> bool
    requests: dict = field(default_factory=dict)
    _counter: int = 0

    def decide(self, step, risk, reason=""):
        if risk == "blocked":
            return ApprovalDecision(False, "blocked", reason="blocked by policy")
        if risk == "safe":
            return ApprovalDecision(True, "approved", reason="safe step")
        self._counter += 1
        request = ApprovalRequest(
            id=f"req-{self._counter}",
            action=redact(step.action),
            tool=step.tool,
            risk=risk,
            reason=reason,
        )
        self.requests[request.id] = request
        if self.approver is None:
            return ApprovalDecision(
                False, "pending", request, "waiting for human approval"
            )
        try:
            approved = bool(self.approver(request))
        except Exception as exc:  # a broken approver must not approve
            request.status = "denied"
            request.decided_by = "approver-error"
            return ApprovalDecision(
                False, "denied", request, f"approver error: {exc}"
            )
        request.status = "approved" if approved else "denied"
        request.decided_by = "approver"
        return ApprovalDecision(
            approved, request.status, request,
            "approved by approver" if approved else "denied by approver",
        )

    def approve(self, request_id, decided_by="human"):
        request = self.requests[request_id]
        request.status = "approved"
        request.decided_by = decided_by
        return request

    def deny(self, request_id, decided_by="human"):
        request = self.requests[request_id]
        request.status = "denied"
        request.decided_by = decided_by
        return request

    def pending(self):
        return [r for r in self.requests.values() if r.status == "pending"]

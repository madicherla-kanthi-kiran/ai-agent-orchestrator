"""Identity-aware gateway in front of a tool registry (MCP-style).

Opt-in and additive: nothing here runs unless a caller constructs a
``McpGateway``. It adds the three checks a shared tool server needs
before a tool executes, in a fixed order:

1. **Authentication** -- each caller presents an API key. Only the
   SHA-256 hash of a key is stored, comparisons use
   ``hmac.compare_digest``, and unknown, revoked and expired keys all
   fail with the same generic message so callers cannot probe which
   identities exist.
2. **Authorisation** -- an identity carries an explicit tool
   allowlist (``"*"`` means every registered tool) and a maximum tool
   risk it may invoke. A tool outside the allowlist and a tool that
   does not exist produce the same denial, so the gateway does not
   leak which tools are registered to callers who may not use them.
3. **Rate limiting** -- a per-identity sliding window, plus an
   optional stricter per-identity-per-tool window, reusing
   ``SlidingWindowLimiter``. Limits are per identity, so one noisy
   caller cannot exhaust another caller's quota.

Every decision -- allowed, denied or rate-limited -- is written to
the hash-chained ``AuditLog`` with the caller id, tool name, outcome
and argument *keys* only. Argument values and API keys are never
recorded. Tool execution itself is delegated to the registry, so
schema validation still applies exactly as it does locally.

The gateway speaks plain dicts shaped like MCP / JSON-RPC 2.0
(``tools/list``, ``tools/call``, ``ping``) but opens no socket and
needs no third-party package; a transport can wrap ``handle()``.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from dataclasses import dataclass, field

from .audit import AuditLog
from .ratelimit import SlidingWindowLimiter
from .tools import ToolError

__all__ = [
    "GatewayError", "GatewayIdentity", "GatewayResult", "McpGateway",
    "generate_api_key", "hash_api_key",
]

_RISK_ORDER = {"safe": 0, "risky": 1, "blocked": 2}
_GENERIC_AUTH_ERROR = "invalid credentials"
_GENERIC_FORBIDDEN = "tool not available to this identity"


class GatewayError(Exception):
    """Invalid gateway configuration (never raised for a bad call)."""


def hash_api_key(api_key: str) -> str:
    """SHA-256 hex digest of an API key; this is all that is stored."""
    if not isinstance(api_key, str) or not api_key:
        raise GatewayError("api_key must be a non-empty string")
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def generate_api_key() -> str:
    """A fresh random API key. Shown to the caller once, never stored."""
    return "gw_" + secrets.token_urlsafe(32)


@dataclass
class GatewayIdentity:
    """One authenticated caller and what it may do.

    ``allowed_tools`` is an explicit set of tool names, or ``{"*"}``
    for every registered tool. ``max_risk`` caps the risk label of
    tools this identity may call (``safe`` < ``risky`` < ``blocked``);
    blocked tools are refused for every identity regardless.
    ``rate_limit`` / ``window_seconds`` set the per-identity quota and
    ``per_tool_rate_limit`` an optional tighter per-tool quota.
    ``expires_at`` is a wall-clock timestamp (same clock the gateway
    was given) after which the key stops working.
    """

    caller_id: str
    allowed_tools: frozenset = frozenset()
    max_risk: str = "safe"
    rate_limit: int = 60
    window_seconds: float = 60.0
    per_tool_rate_limit: int | None = None
    expires_at: float | None = None
    _key_hash: str = field(default="", repr=False)
    _revoked: bool = field(default=False, repr=False)

    def may_use(self, tool_name: str) -> bool:
        return "*" in self.allowed_tools or tool_name in self.allowed_tools


@dataclass(frozen=True)
class GatewayResult:
    ok: bool
    output: str = ""
    error: str = ""
    code: str = ""  # ok | unauthenticated | forbidden | rate_limited | tool_error
    caller_id: str = ""
    retry_after_seconds: float = 0.0
    remaining: int = 0


class McpGateway:
    """Authenticate, authorise, rate-limit and audit registry calls."""

    def __init__(self, registry, audit=None, clock=time.time):
        self.registry = registry
        self.audit = audit if audit is not None else AuditLog(clock=clock)
        self._clock = clock
        self._identities: dict[str, GatewayIdentity] = {}
        self._limiters: dict[str, SlidingWindowLimiter] = {}
        self._lock = threading.Lock()

    # -- identity management -------------------------------------------

    def add_identity(self, caller_id, api_key, allowed_tools=(),
                     max_risk="safe", rate_limit=60, window_seconds=60.0,
                     per_tool_rate_limit=None, expires_at=None):
        """Register a caller. Only the key's hash is kept."""
        if not caller_id or not isinstance(caller_id, str):
            raise GatewayError("caller_id must be a non-empty string")
        if max_risk not in _RISK_ORDER:
            raise GatewayError(f"unknown max_risk '{max_risk}'")
        if rate_limit < 1 or window_seconds <= 0:
            raise GatewayError("rate_limit/window_seconds must be positive")
        if per_tool_rate_limit is not None and per_tool_rate_limit < 1:
            raise GatewayError("per_tool_rate_limit must be positive")
        identity = GatewayIdentity(
            caller_id=caller_id,
            allowed_tools=frozenset(allowed_tools),
            max_risk=max_risk,
            rate_limit=int(rate_limit),
            window_seconds=float(window_seconds),
            per_tool_rate_limit=per_tool_rate_limit,
            expires_at=expires_at,
            _key_hash=hash_api_key(api_key),
        )
        with self._lock:
            if caller_id in self._identities:
                raise GatewayError(f"identity '{caller_id}' already exists")
            if any(hmac.compare_digest(other._key_hash, identity._key_hash)
                   for other in self._identities.values()):
                raise GatewayError("api_key is already assigned to an identity")
            self._identities[caller_id] = identity
            self._limiters[caller_id] = SlidingWindowLimiter(
                identity.rate_limit, identity.window_seconds, clock=self._clock)
            if per_tool_rate_limit is not None:
                self._limiters[caller_id + "\x00tool"] = SlidingWindowLimiter(
                    per_tool_rate_limit, identity.window_seconds,
                    clock=self._clock)
        self.audit.record("gateway_identity_added", caller_id=caller_id,
                          allowed_tools=sorted(identity.allowed_tools),
                          max_risk=max_risk)
        return identity

    def revoke_identity(self, caller_id) -> bool:
        """Disable a caller's key immediately. True if it existed."""
        with self._lock:
            identity = self._identities.get(caller_id)
            if identity is None or identity._revoked:
                return False
            identity._revoked = True
        self.audit.record("gateway_identity_revoked", caller_id=caller_id)
        return True

    def caller_ids(self):
        with self._lock:
            return sorted(self._identities)

    # -- authentication --------------------------------------------------

    def _authenticate(self, api_key):
        """(identity, audit_reason). Identity is None on any failure."""
        if not isinstance(api_key, str) or not api_key:
            return None, "missing_key"
        presented = hash_api_key(api_key)
        with self._lock:
            identities = list(self._identities.values())
        for identity in identities:
            if hmac.compare_digest(identity._key_hash, presented):
                if identity._revoked:
                    return None, "revoked_key"
                if (identity.expires_at is not None
                        and self._clock() >= identity.expires_at):
                    return None, "expired_key"
                return identity, ""
        return None, "unknown_key"

    # -- tool listing ------------------------------------------------------

    def list_tools(self, api_key):
        """MCP-style definitions for only the tools this caller may use.

        Returns ``(tools, error)``; on authentication failure ``tools``
        is empty and ``error`` is the generic credential message.
        """
        identity, reason = self._authenticate(api_key)
        if identity is None:
            self.audit.record("gateway_list_tools", outcome="unauthenticated",
                              reason=reason)
            return [], _GENERIC_AUTH_ERROR
        tools = [
            {"name": schema["name"], "description": schema["description"],
             "inputSchema": schema["parameters"]}
            for schema in self.registry.schemas()
            if identity.may_use(schema["name"])
            and _RISK_ORDER[schema["risk"]] <= _RISK_ORDER[identity.max_risk]
            and schema["risk"] != "blocked"
        ]
        self.audit.record("gateway_list_tools", caller_id=identity.caller_id,
                          outcome="ok", tool_count=len(tools))
        return tools, ""

    # -- tool calls --------------------------------------------------------

    def call_tool(self, api_key, tool_name, args=None) -> GatewayResult:
        args = dict(args or {})
        identity, reason = self._authenticate(api_key)
        if identity is None:
            self.audit.record("gateway_call", outcome="unauthenticated",
                              reason=reason, tool=tool_name)
            return GatewayResult(False, error=_GENERIC_AUTH_ERROR,
                                 code="unauthenticated")

        tool = self.registry.get(tool_name)
        if (tool is None or not identity.may_use(tool_name)
                or tool.risk == "blocked"
                or _RISK_ORDER[tool.risk] > _RISK_ORDER[identity.max_risk]):
            self.audit.record("gateway_call", caller_id=identity.caller_id,
                              outcome="forbidden", tool=tool_name,
                              arg_keys=sorted(args))
            return GatewayResult(False, error=_GENERIC_FORBIDDEN,
                                 code="forbidden", caller_id=identity.caller_id)

        decision = self._limiters[identity.caller_id].try_acquire(
            identity.caller_id)
        if decision.allowed and identity.per_tool_rate_limit is not None:
            decision = self._limiters[identity.caller_id + "\x00tool"] \
                .try_acquire(tool_name)
        if not decision.allowed:
            self.audit.record("gateway_call", caller_id=identity.caller_id,
                              outcome="rate_limited", tool=tool_name,
                              retry_after_seconds=round(
                                  decision.retry_after_seconds, 3))
            return GatewayResult(
                False, error="rate limit exceeded", code="rate_limited",
                caller_id=identity.caller_id,
                retry_after_seconds=decision.retry_after_seconds)

        try:
            output = self.registry.call(tool_name, args)
        except ToolError as exc:
            self.audit.record("gateway_call", caller_id=identity.caller_id,
                              outcome="tool_error", tool=tool_name,
                              arg_keys=sorted(args), detail=str(exc))
            return GatewayResult(False, error=str(exc), code="tool_error",
                                 caller_id=identity.caller_id,
                                 remaining=decision.remaining)
        self.audit.record("gateway_call", caller_id=identity.caller_id,
                          outcome="ok", tool=tool_name,
                          arg_keys=sorted(args),
                          remaining=decision.remaining)
        return GatewayResult(True, output=output, code="ok",
                             caller_id=identity.caller_id,
                             remaining=decision.remaining)

    # -- MCP / JSON-RPC-shaped dispatch ------------------------------------

    def handle(self, request, api_key=None):
        """Handle one JSON-RPC 2.0 request dict; always returns a dict."""
        request = request if isinstance(request, dict) else {}
        request_id = request.get("id")
        method = request.get("method")
        params = request.get("params") or {}

        def error(code, message, data=None):
            body = {"code": code, "message": message}
            if data:
                body["data"] = data
            return {"jsonrpc": "2.0", "id": request_id, "error": body}

        if method == "ping":
            return {"jsonrpc": "2.0", "id": request_id, "result": {}}
        if method == "tools/list":
            tools, auth_error = self.list_tools(api_key)
            if auth_error:
                return error(-32001, auth_error)
            return {"jsonrpc": "2.0", "id": request_id,
                    "result": {"tools": tools}}
        if method == "tools/call":
            name = params.get("name")
            if not isinstance(name, str) or not name:
                return error(-32602, "params.name is required")
            arguments = params.get("arguments") or {}
            if not isinstance(arguments, dict):
                return error(-32602, "params.arguments must be an object")
            result = self.call_tool(api_key, name, arguments)
            if result.ok:
                return {"jsonrpc": "2.0", "id": request_id, "result": {
                    "content": [{"type": "text", "text": result.output}],
                    "isError": False}}
            codes = {"unauthenticated": -32001, "forbidden": -32002,
                     "rate_limited": -32003, "tool_error": -32602}
            data = ({"retry_after_seconds": result.retry_after_seconds}
                    if result.code == "rate_limited" else None)
            return error(codes.get(result.code, -32603), result.error, data)
        return error(-32601, f"method not found: {method}")

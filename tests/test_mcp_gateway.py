import json

import pytest

from orchestrator.mcp_gateway import (
    GatewayError, McpGateway, generate_api_key, hash_api_key,
)
from orchestrator.tools import Tool, default_registry

KEY_A = "test-key-alpha-0001"
KEY_B = "test-key-beta-0002"


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def make_gateway(clock=None):
    gateway = McpGateway(default_registry(), clock=clock or FakeClock())
    gateway.add_identity("alice", KEY_A, allowed_tools={"echo", "calculator"},
                         rate_limit=3, window_seconds=60)
    gateway.add_identity("bob", KEY_B, allowed_tools={"*"}, max_risk="risky",
                         rate_limit=100, window_seconds=60)
    return gateway


# -- authentication -----------------------------------------------------

def test_valid_key_calls_allowed_tool():
    result = make_gateway().call_tool(KEY_A, "echo", {"text": "hi"})
    assert result.ok and result.output == "hi" and result.caller_id == "alice"


def test_unknown_missing_and_revoked_keys_share_generic_error():
    gateway = make_gateway()
    errors = {
        gateway.call_tool("wrong-key", "echo", {"text": "x"}).error,
        gateway.call_tool(None, "echo", {"text": "x"}).error,
        gateway.call_tool("", "echo", {"text": "x"}).error,
    }
    gateway.revoke_identity("alice")
    errors.add(gateway.call_tool(KEY_A, "echo", {"text": "x"}).error)
    assert errors == {"invalid credentials"}


def test_expired_key_is_rejected():
    clock = FakeClock()
    gateway = McpGateway(default_registry(), clock=clock)
    gateway.add_identity("temp", KEY_A, allowed_tools={"echo"},
                         expires_at=clock.now + 10)
    assert gateway.call_tool(KEY_A, "echo", {"text": "x"}).ok
    clock.advance(11)
    result = gateway.call_tool(KEY_A, "echo", {"text": "x"})
    assert not result.ok and result.code == "unauthenticated"


def test_only_key_hash_is_stored():
    gateway = make_gateway()
    stored = json.dumps([vars(i) for i in gateway._identities.values()],
                        default=str)
    assert KEY_A not in stored and KEY_B not in stored
    assert hash_api_key(KEY_A) in stored
    assert KEY_A not in gateway.audit.to_json()


def test_duplicate_identity_and_duplicate_key_rejected():
    gateway = make_gateway()
    with pytest.raises(GatewayError):
        gateway.add_identity("alice", "another-key-123")
    with pytest.raises(GatewayError):
        gateway.add_identity("carol", KEY_A)


def test_generate_api_key_is_unique_and_hashable():
    keys = {generate_api_key() for _ in range(20)}
    assert len(keys) == 20
    assert all(len(hash_api_key(k)) == 64 for k in keys)


# -- authorisation -------------------------------------------------------

def test_tool_outside_allowlist_is_forbidden():
    result = make_gateway().call_tool(KEY_A, "word_count", {"text": "a b"})
    assert not result.ok and result.code == "forbidden"


def test_unknown_tool_looks_the_same_as_forbidden_tool():
    gateway = make_gateway()
    unknown = gateway.call_tool(KEY_A, "no_such_tool", {})
    forbidden = gateway.call_tool(KEY_A, "word_count", {"text": "a"})
    assert unknown.error == forbidden.error
    assert unknown.code == forbidden.code == "forbidden"


def test_risky_tool_needs_risky_max_risk():
    gateway = McpGateway(default_registry(), clock=FakeClock())
    gateway.add_identity("safe-only", KEY_A, allowed_tools={"*"})
    args = {"recipient": "team", "message": "hi"}
    assert gateway.call_tool(KEY_A, "send_message", args).code == "forbidden"
    # bob has max_risk="risky" in the shared fixture
    assert make_gateway().call_tool(KEY_B, "send_message", args).ok


def test_blocked_tool_refused_for_every_identity():
    registry = default_registry()
    registry.register(Tool("wipe", "Blocked tool.", lambda: "wiped",
                           risk="blocked"))
    gateway = McpGateway(registry, clock=FakeClock())
    gateway.add_identity("admin", KEY_A, allowed_tools={"*"},
                         max_risk="blocked")
    assert gateway.call_tool(KEY_A, "wipe", {}).code == "forbidden"
    tools, _ = gateway.list_tools(KEY_A)
    assert "wipe" not in {t["name"] for t in tools}


def test_list_tools_only_shows_permitted_tools():
    gateway = make_gateway()
    tools, error = gateway.list_tools(KEY_A)
    assert error == ""
    assert {t["name"] for t in tools} == {"echo", "calculator"}
    assert all("inputSchema" in t for t in tools)
    tools, error = gateway.list_tools("wrong-key")
    assert tools == [] and error == "invalid credentials"


# -- rate limiting --------------------------------------------------------

def test_rate_limit_is_per_identity_and_recovers():
    clock = FakeClock()
    gateway = make_gateway(clock)
    for _ in range(3):
        assert gateway.call_tool(KEY_A, "echo", {"text": "x"}).ok
    limited = gateway.call_tool(KEY_A, "echo", {"text": "x"})
    assert limited.code == "rate_limited"
    assert limited.retry_after_seconds == pytest.approx(60.0)
    # bob's quota is untouched by alice's usage
    assert gateway.call_tool(KEY_B, "echo", {"text": "x"}).ok
    clock.advance(61)
    assert gateway.call_tool(KEY_A, "echo", {"text": "x"}).ok


def test_per_tool_rate_limit_is_tighter_than_identity_limit():
    gateway = McpGateway(default_registry(), clock=FakeClock())
    gateway.add_identity("alice", KEY_A, allowed_tools={"echo", "calculator"},
                         rate_limit=100, window_seconds=60,
                         per_tool_rate_limit=1)
    assert gateway.call_tool(KEY_A, "echo", {"text": "x"}).ok
    assert gateway.call_tool(KEY_A, "echo", {"text": "x"}).code == "rate_limited"
    assert gateway.call_tool(KEY_A, "calculator",
                             {"expression": "1+1"}).ok


def test_denied_calls_do_not_consume_quota():
    gateway = make_gateway()  # alice: limit 3
    for _ in range(5):
        gateway.call_tool(KEY_A, "word_count", {"text": "a"})
        gateway.call_tool("wrong-key", "echo", {"text": "x"})
    assert gateway.call_tool(KEY_A, "echo", {"text": "x"}).ok


# -- audit -----------------------------------------------------------------

def test_every_decision_is_audited_and_chain_verifies():
    gateway = make_gateway()
    gateway.call_tool(KEY_A, "echo", {"text": "secret-value-here"})
    gateway.call_tool(KEY_A, "word_count", {"text": "a"})
    gateway.call_tool("wrong-key", "echo", {"text": "x"})
    outcomes = [e["outcome"] for e in gateway.audit.filter("gateway_call")]
    assert outcomes == ["ok", "forbidden", "unauthenticated"]
    assert gateway.audit.verify() is True
    # argument values and keys never land in the log, only arg names
    log = gateway.audit.to_json()
    assert "secret-value-here" not in log and KEY_A not in log
    ok_event = gateway.audit.filter("gateway_call")[0]
    assert ok_event["caller_id"] == "alice" and ok_event["arg_keys"] == ["text"]


def test_tool_schema_error_is_reported_and_audited():
    gateway = make_gateway()
    result = gateway.call_tool(KEY_A, "calculator", {"expression": 42})
    assert not result.ok and result.code == "tool_error"
    assert gateway.audit.filter("gateway_call")[-1]["outcome"] == "tool_error"


def test_revoke_is_audited_and_idempotent():
    gateway = make_gateway()
    assert gateway.revoke_identity("alice") is True
    assert gateway.revoke_identity("alice") is False
    assert gateway.revoke_identity("nobody") is False
    assert gateway.audit.filter("gateway_identity_revoked")


# -- JSON-RPC-shaped dispatch ----------------------------------------------

def test_handle_tools_list_and_call():
    gateway = make_gateway()
    listed = gateway.handle({"jsonrpc": "2.0", "id": 1,
                             "method": "tools/list"}, api_key=KEY_A)
    assert {t["name"] for t in listed["result"]["tools"]} == {
        "echo", "calculator"}
    called = gateway.handle(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
         "params": {"name": "calculator",
                    "arguments": {"expression": "6 * 7"}}}, api_key=KEY_A)
    assert called["result"]["content"][0]["text"] == "42"
    assert called["result"]["isError"] is False


def test_handle_error_codes():
    gateway = make_gateway()
    unauth = gateway.handle({"id": 1, "method": "tools/list"},
                            api_key="wrong-key")
    assert unauth["error"]["code"] == -32001
    forbidden = gateway.handle(
        {"id": 2, "method": "tools/call",
         "params": {"name": "word_count", "arguments": {"text": "a"}}},
        api_key=KEY_A)
    assert forbidden["error"]["code"] == -32002
    missing = gateway.handle({"id": 3, "method": "tools/call", "params": {}},
                             api_key=KEY_A)
    assert missing["error"]["code"] == -32602
    unknown = gateway.handle({"id": 4, "method": "resources/list"},
                             api_key=KEY_A)
    assert unknown["error"]["code"] == -32601
    assert gateway.handle({"id": 5, "method": "ping"})["result"] == {}

"""Identity-aware gateway demo: auth, scope, rate limit, audit.

Run from the repository root:  python examples/mcp_gateway.py
The demo keys below are throwaway values for this script only; a real
deployment issues a key per caller (``generate_api_key()``) and passes
it over its transport, never hard-coding it.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orchestrator.mcp_gateway import McpGateway
from orchestrator.tools import default_registry

gateway = McpGateway(default_registry())
gateway.add_identity("reader", "demo-reader-key", allowed_tools={"echo"},
                     rate_limit=2, window_seconds=60)
gateway.add_identity("operator", "demo-operator-key", allowed_tools={"*"},
                     max_risk="risky", rate_limit=60, window_seconds=60)

print("reader tools:", [t["name"] for t in gateway.list_tools("demo-reader-key")[0]])
print("reader echo:", gateway.call_tool("demo-reader-key", "echo",
                                        {"text": "hello"}).output)
print("reader calculator (not in scope):",
      gateway.call_tool("demo-reader-key", "calculator",
                        {"expression": "1+1"}).code)
print("unknown key:", gateway.call_tool("nope", "echo", {"text": "x"}).code)
gateway.call_tool("demo-reader-key", "echo", {"text": "again"})
print("reader third call in window:",
      gateway.call_tool("demo-reader-key", "echo", {"text": "x"}).code)
print("operator calculator:",
      gateway.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                      "params": {"name": "calculator",
                                 "arguments": {"expression": "6 * 7"}}},
                     api_key="demo-operator-key")["result"]["content"][0]["text"])
print("audit events:", len(gateway.audit), "chain valid:", gateway.audit.verify())

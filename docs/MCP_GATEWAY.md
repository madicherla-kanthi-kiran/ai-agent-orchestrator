# MCP gateway: identity-aware auth, rate limits, audit

`orchestrator/mcp_gateway.py` is an opt-in layer in front of a
`ToolRegistry` for serving tools to more than one caller. Nothing
changes for local use: the gateway only exists when code constructs
one. It opens no socket and needs no third-party package; a transport
(stdio, HTTP, a framework server) wraps `handle()` or `call_tool()`.

## Checks, in order

1. **Authentication.** Each identity has an API key; only its SHA-256
   hash is stored and comparison uses `hmac.compare_digest`. Unknown,
   missing, revoked and expired keys all return the same
   `invalid credentials` error. `generate_api_key()` mints a key to
   hand to a caller once; `revoke_identity()` disables it immediately;
   `expires_at` gives a key a fixed lifetime.
2. **Authorisation.** An identity lists the tools it may use
   (`{"*"}` for all) and the maximum tool risk it may invoke
   (`safe` by default). Blocked tools are refused for every identity.
   A tool outside the allowlist and a non-existent tool return the
   same denial, and `list_tools()` only shows permitted tools, so
   callers cannot enumerate tools they may not use.
3. **Rate limiting.** A per-identity sliding window
   (`rate_limit` per `window_seconds`), with an optional tighter
   per-identity-per-tool window (`per_tool_rate_limit`). Quotas are
   independent per identity. Denied calls (bad key, out of scope) do
   not consume quota; calls that reach the tool do, even if the tool
   then reports a schema error.
4. **Audit.** Every decision is written to the hash-chained
   `AuditLog`: caller id, tool, outcome (`ok`, `unauthenticated`,
   `forbidden`, `rate_limited`, `tool_error`) and argument *keys*
   only. Argument values and API keys are never recorded, and
   `audit.verify()` detects later tampering with the record.

Tool execution is delegated to the registry, so argument schema
validation applies exactly as it does for local calls.

## Use

```python
from orchestrator.mcp_gateway import McpGateway, generate_api_key
from orchestrator.tools import default_registry

gateway = McpGateway(default_registry())
reader_key = generate_api_key()          # hand to the caller once
gateway.add_identity("reader", reader_key, allowed_tools={"echo"},
                     rate_limit=60, window_seconds=60)

result = gateway.call_tool(reader_key, "echo", {"text": "hello"})
result.ok, result.output                 # True, "hello"
gateway.call_tool(reader_key, "calculator", {"expression": "1+1"}).code
# "forbidden" -- outside this identity's allowlist
```

`handle()` accepts MCP / JSON-RPC 2.0 shaped requests
(`tools/list`, `tools/call`, `ping`) and returns the matching
response dict. Error codes: `-32001` unauthenticated, `-32002`
forbidden, `-32003` rate limited (with `retry_after_seconds` in
`error.data`), `-32602` invalid params / tool argument error,
`-32601` unknown method.

## Limits

- Keys are bearer credentials: whoever holds a key is that identity.
  A network transport must protect them in transit (for example TLS)
  and keys should be rotated by adding a new identity and revoking
  the old one.
- State (identities, rate-limit windows) is in-memory per process.
  Multiple gateway processes do not share quotas or revocations.
- The audit chain detects tampering; it does not prove who wrote an
  event. See the audit notes in the README trade-offs section.

Runnable demo: `python examples/mcp_gateway.py`.

# AI Agent Orchestrator

[![CI](https://github.com/madicherla-kanthi-kiran/ai-agent-orchestrator/actions/workflows/ci.yml/badge.svg)](https://github.com/madicherla-kanthi-kiran/ai-agent-orchestrator/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

A dependency-free Python framework for running agent tasks safely.
A planner breaks a goal into structured steps, a router assigns each
step to an agent and tool, guardrails and a human approval gate check
every step before it runs, and everything lands in a tamper-evident
audit log. The core is standard library only — no API keys, no
network, no paid services — so the full test suite, demo and
benchmark run anywhere Python 3.10+ runs.

## Problem

Agent frameworks usually hand a model direct tool access and hope the
prompt keeps it safe. One bad step — a destructive command, an
unapproved send, a runaway loop, a secret copied into a log — is
enough to cause real damage, and afterwards there is often no
reliable record of what ran or why.

This project explores the opposite default: every step is planned,
routed, checked against guardrails and budgets, and gated by human
approval when it is risky, before any tool runs. Blocked actions
never execute, secrets and PII are redacted before storage, and each
transition is written to a hash-chained audit log that can be
verified later. Because the core is deterministic and
dependency-free, that safety behaviour is fully testable offline —
164 tests, no API keys — instead of depending on a live model
behaving well.

## Architecture

```mermaid
flowchart LR
    Goal --> Planner --> Router --> Guardrails --> Approval{Approval gate}
    Approval -->|safe / approved| Tools[Tool registry]
    Approval -->|risky| Human[Human review] --> Approval
    Approval -->|blocked| Stop[Never runs]
    Tools --> Memory[(Memory: in-memory / JSON / SQLite)]
    Tools --> Audit[Hash-chained audit log]
```

```
goal
  -> Planner        goal -> ordered steps (tool + args when recognised)
  -> Router         step -> agent + tool, with score and reason
  -> Guardrails     tool allowlist, argument size, step/cost budget,
                    secret + PII redaction
  -> Approval gate  safe runs, risky waits for a human, blocked never runs
  -> Tool registry  arguments validated against the tool schema, then run
  -> Memory         redacted goal/outcome stored (in-memory, JSON, SQLite)
  -> Audit log      every transition, hash-chained, optional JSONL file
```

| Module | What it does |
| --- | --- |
| `orchestrator/planner.py` | Splits goals on `then`/`;`/newlines, recognises common intents (calculate, echo, count words, summarise, slugify, send, delete note), validates plans, replans around failures |
| `orchestrator/router.py` | Deterministic keyword scoring to agents (analyst, writer, communicator, operator, generalist) with an explained decision |
| `orchestrator/tools.py` | Tool registry with JSON-schema-style argument validation, risk labels and budget costs; built-in local tools, risky ones simulated |
| `orchestrator/guardrails.py` | Risk classification, secret/PII redaction, allowlist/denylist policy, per-run step and cost budgets |
| `orchestrator/approval.py` | Human approval requests for risky steps; approve/deny later and resume the step |
| `orchestrator/memory.py` | One API over in-memory, JSON-file and SQLite backends; tags, TTL, search, redaction on write |
| `orchestrator/audit.py` | Hash-chained audit events; tampering breaks `verify()`; optional JSONL persistence |
| `orchestrator/evals.py` | Deterministic eval cases with per-check scoring, pass rate and mean score |
| `orchestrator/agent.py` | `AgentRuntime` wiring all of the above together |
| `orchestrator/adapters.py` | Optional LangGraph / CrewAI / MCP adapters behind import checks |
| `orchestrator/core.py` | Original lightweight Planner → Decider → SafetyGate → Executor, same API as v0.1 |
| `orchestrator/providers.py` | Provider router with ordered fallback and rate-limit cooldown |
| `orchestrator/free_lanes.py` | Groq / Cloudflare Workers AI free lanes: env-presence gating, injectable transport, cache-first `LaneRouter` with a per-run 429 hard stop (never retried, fallback to a different lane) |
| `orchestrator/routines.py` | Saved named goals, replayed through the same gate |
| `orchestrator/retrieval.py` | Hybrid BM25 + TF-IDF memory retrieval with reciprocal rank fusion |
| `orchestrator/critic.py` | Multi-critic debate: proposer/critics/judge, disagreement + confidence |
| `orchestrator/observability.py` | Traces/spans, counters, histograms, latency percentiles, JSON export |
| `orchestrator/api.py` | Stdlib HTTP JSON API + dashboard (`/health` `/metrics` `/traces` `/run`) |
| `orchestrator/resilience.py` | Deterministic retry/backoff, circuit breaker, token-cost budget, timeout |
| `orchestrator/dag.py` | Parallel DAG scheduler: dependencies, cycle detection, critical path |
| `orchestrator/mcp_gateway.py` | Opt-in identity-aware gateway: hashed API keys, per-identity tool allowlist + max risk, per-identity/per-tool rate limits, every decision audited (arg keys only) |

## Quickstart

```bash
python demo.py                       # full walkthrough, see below
python -m orchestrator.demo          # same demo as a module
python -m orchestrator.cli "calculate 6 * 7 then echo done" --advanced
python -m orchestrator.cli "send message to team: hi" --advanced        # waits for approval
python -m orchestrator.cli "send message to team: hi" --advanced --yes  # approved
python -m orchestrator.cli "open notes then summarise"                  # original core
python -m pytest tests -q
python benchmarks/run_benchmark.py
python examples/approval_flow.py
python examples/custom_tool.py
python examples/mcp_gateway.py
make check
```

The demo shows the whole flow: plan → route → tool, redaction and the
allowlist blocking a tool, a risky step pausing for human approval and
resuming after it, a blocked action stopping the plan, memory keys,
the hash-chained audit trail, and the eval harness result.

```python
from orchestrator import AgentRuntime, ApprovalGate

runtime = AgentRuntime(approval=ApprovalGate())  # risky steps wait for a human
report = runtime.run_goal("calculate 12 * (3 + 4) then send message to team: result ready")
print(report.statuses)                 # ['ok', 'needs-confirmation']
request = runtime.approval.pending()[0]
runtime.approval.approve(request.id, decided_by="me")
print(runtime.resume(request.id))      # executes the waiting step
print(runtime.audit.verify())          # True — hash chain intact
```

## Safety model

- **Blocked** actions (`rm -rf`, `drop table`, `format disk`) never run
  and stop the plan.
- **Risky** actions (send, delete, pay, publish, deploy, …) and tools
  labelled risky need human approval. With no approver configured the
  step waits as a pending request; a broken approver counts as denial.
- **Guardrails** bound every run: optional tool allowlist/denylist,
  maximum argument size, maximum steps and total cost budget.
- **Redaction** runs before audit/memory storage and on tool output:
  API-key shapes, bearer tokens, `password=`/`token=` values, emails,
  phone numbers and long digit sequences (card-like numbers).
- **Dry-run** previews steps and executes nothing.
- Built-in `send_message` / `delete_note` tools only *simulate* the
  action, so the approval flow can be exercised with no side effects.

## Evals and benchmark (measured locally)

`benchmarks/run_benchmark.py` runs 12 deterministic tasks (calculator,
echo, word count, slugify, multi-step, summarise, risky denied,
risky approved, delete approval, blocked plan, plain actions) and
then measures full-runtime throughput. Latest local run:

```
pass rate: 12/12 = 100.0%  mean score: 1.00
1000 goals (3 steps each) in 0.470s = 2127 goals/s   # full runtime incl. audit+memory
audit events recorded: 8000 (hash chain valid: True)
```

Throughput varies by machine (roughly 1,600–2,100 goals/s observed
here); the eval pass rate is deterministic. The script exits non-zero
if any eval case fails, so it can gate CI. `scripts/benchmark.py`
still measures the original lightweight core.

Tests: **164 passed** (`python -m pytest tests -q`), covering the
planner, router, tool schemas, guardrails, memory backends, audit
chain, approval gate, eval harness, adapters and the integrated
runtime, retrieval, critic debate, observability/API, resilience and
DAG scheduling and the identity-aware gateway, plus the original core/provider/routine tests.

## Optional adapters

LangGraph, CrewAI and MCP are **not** dependencies. If installed,
`orchestrator.adapters` can wrap the runtime as a LangGraph node,
expose a registry tool to CrewAI, or export registry tools as
MCP-style definitions (`name` / `description` / `inputSchema` — that
conversion is pure data and works without the MCP package). Missing
libraries raise a clear `ImportError` at call time. Install extras
with `pip install .[langgraph]`, `.[crewai]` or `.[mcp]`.

## Trade-offs and limits

- Planner, router and decider are rule-based: fast, predictable and
  testable, but shallow. Each sits behind a small interface
  (`plan(goal)`, `route(step)`, `judge(step)`) so a model-backed
  version can replace it; guardrails, approval and budgets still
  check every step either way.
- A step only calls a tool when the planner produced arguments for it
  (or the tool needs none); a bare verb with no arguments is recorded
  as a plain completed action, matching the original core.
- `AgentRuntime` executes plan steps sequentially; `orchestrator/dag.py`
  provides a separate parallel DAG scheduler for dependency graphs.
- Memory search is substring/tag matching, not embeddings. Redaction
  is pattern-based: it can miss unusual secret formats and may redact
  innocent long numbers.
- Budgets are abstract cost units per run, not money or tokens.
- The audit hash chain detects tampering with stored events; it is
  not a signature scheme and does not prove who wrote them.

## Failure modes

- All providers down: one `ProviderError` listing each failure.
- Blocked or failed step: plan stops, later steps never run.
- Risky step without approval: `needs-confirmation`, resumable later.
- Budget or allowlist violation: step `blocked` with the reason.
- Invalid tool arguments: `failed` with the schema error, plan stops.
- Approver raises: treated as denial, never as approval.

## Zero-cost mode

Cache-first, free-provider fallback, and a labelled offline mode —
see [docs/FREE_TIER.md](docs/FREE_TIER.md). No paid API is required
to run the orchestrator. Optional Groq (`GROQ_API_KEY`) and
Cloudflare Workers AI (`CLOUDFLARE_ACCOUNT_ID` +
`CLOUDFLARE_API_TOKEN`) lanes live in `orchestrator/free_lanes.py`;
models are env-configurable (`GROQ_MODEL`, `CLOUDFLARE_AI_MODEL`)
because free catalogues change. A 429 hard-stops that lane for the
run — it is never retried; fallback goes to a different lane, then
to the labelled offline response.

## License

MIT — see LICENSE.

## Repository layout

```text
orchestrator/   planner, router, guardrails, approval, tools, memory, audit, evals
tests/          pytest suites for each subsystem (164 tests)
examples/       runnable approval-flow and custom-tool examples
benchmarks/     deterministic eval + throughput runner
docs/           architecture, benchmarks, failure modes, ADRs
demo.py         end-to-end walkthrough
Makefile        test / demo / benchmark / examples / check targets
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md),
[docs/BENCHMARKS.md](docs/BENCHMARKS.md),
[docs/FAILURE_MODES.md](docs/FAILURE_MODES.md),
[examples/README.md](examples/README.md), [ROADMAP.md](ROADMAP.md) and
[CHANGELOG.md](CHANGELOG.md).

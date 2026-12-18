# ADR-001: Pre-Execution Safety Gate, Step Budget Guard, and Provider Cooldown Router

## Status
Accepted

## Context
Autonomous multi-step agents risk infinite tool-call loops, unsafe side-effecting tool execution, and cascading outages when upstream LLM providers experience transient failures.

## Decision
- Route every candidate action through `Planner -> Decider -> SafetyGate -> Executor`, supporting deterministic `--dry-run` previews and risk tier rejection before side effects execute.
- Enforce an explicit `max_steps` execution budget and exponential backoff retries on transient failures.
- Use `ProviderRouter` with per-provider exponential cooldowns and structured JSON audit logs.

## Consequences
- Prevents runaway loops and unapproved side-effect execution while preserving observable fallback behavior across provider failures.

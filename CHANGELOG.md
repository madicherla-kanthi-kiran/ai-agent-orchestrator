# Changelog

## 1.2.0

- Advanced runtime: planner, router, tool registry, memory, guardrails, human approval, hash-chained audit log and eval harness.
- Optional LangGraph, CrewAI and MCP adapters behind import checks.

## [1.1.0] — Execution Budgets, Retries & Enterprise Docs
- Added `max_steps` runaway-plan guard, configurable `max_retries` backoff, `duration_ms` telemetry, and `summary()` reporting.
- Added `pyproject.toml`, `SECURITY.md`, `docs/ARCHITECTURE.md`, `docs/FAILURE_MODES.md`, `Dockerfile`, and `tests/test_orchestrator_advanced.py` (`14/14` tests).

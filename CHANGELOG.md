# Changelog

## Unreleased

- Fixed `examples/approval_flow.py` and `examples/custom_tool.py`
  crashing with `ModuleNotFoundError` when run from the repository
  root as documented; added a regression test that runs every
  documented example (145 tests total).
- Docs consistency: README problem statement, and roadmap updated to
  the current test suite and shipped DAG/routines/checkpoint work.

## 1.2.0

- Advanced runtime: planner, router, tool registry, memory, guardrails, human approval, hash-chained audit log and eval harness.
- Optional LangGraph, CrewAI and MCP adapters behind import checks.

## [1.1.0] — Execution Budgets, Retries & Enterprise Docs
- Added `max_steps` runaway-plan guard, configurable `max_retries` backoff, `duration_ms` telemetry, and `summary()` reporting.
- Added `pyproject.toml`, `SECURITY.md`, `docs/ARCHITECTURE.md`, `docs/FAILURE_MODES.md`, `Dockerfile`, and `tests/test_orchestrator_advanced.py` (`14/14` tests).

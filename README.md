# AI Agent Orchestrator

A small, dependency-free Python framework for running agent tasks safely:
a planner breaks a goal into steps, a fast decider judges each step,
a safety gate blocks or asks before risky actions, and an executor runs
what passes. Every step lands in an audit log.

## Architecture

```
goal -> Planner -> [Decider -> SafetyGate -> Executor] per step -> audit log
                        |
              ProviderRouter (ordered fallback, rate-limit cooldown)
```

- **Planner** — splits a goal into ordered steps. Swap in a model-backed
  planner without touching the rest.
- **Decider** — cheap local judgment (`safe` / `risky` / `blocked`) so the
  expensive model only plans, never babysits.
- **SafetyGate** — blocked actions never run; risky actions (send, delete,
  pay, publish, deploy) need explicit confirmation.
- **Executor** — dispatch table of tools by first verb; unknown verbs are
  recorded as done with a clear detail string.
- **ProviderRouter** — tries providers in order, cools down rate-limited
  ones with exponential backoff, raises one clear error when all fail.
- **Routines** — save named goals and replay them through the same gate.
- **Dry-run** — preview every step, execute nothing.

## Quickstart

```bash
python -m orchestrator.cli "open notes then summarise"
python -m orchestrator.cli "open notes then send summary" --dry-run
python -m pytest tests -q
python scripts/benchmark.py
```

## Trade-offs

- Rule-based decider is fast and predictable but shallow; a model decider
  can replace it behind the same interface.
- In-memory audit log keeps the core simple; persist it for production.
- Sequential execution is safer for side effects; parallel steps need
  dependency tracking this version deliberately skips.

## Failure modes

- All providers down: one `ProviderError` listing each failure.
- Blocked step: plan stops immediately, later steps never run.
- Risky step without confirmation: recorded as `needs-confirmation`.
- Tool exception: recorded as `failed`, plan stops, audit keeps the error.

## Benchmarks (measured locally)

```
execute: 2000 goals (3 steps each) in 0.037s = 53536 goals/s
dry-run: 2000 goals (3 steps each) in 0.033s = 61098 goals/s
```

Tests: 10 passed.

## License

MIT — see LICENSE.

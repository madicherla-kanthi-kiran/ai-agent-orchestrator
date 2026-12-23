# Roadmap

Planner, decider and safety gate for agent tasks, with provider fallback,
dry-run previews and an audit log. 145 tests, CI on GitHub Actions.

## Now
- Replay a past run from its audit log to debug decisions after the fact.
- Property-based tests around the safety gate so blocked actions stay
  blocked under randomised plans.

## Next
- Per-provider cost and latency tracking in the audit log.
- Versioned plan templates for saved routines.

## Done
- Parallel DAG scheduling with dependency ordering, cycle detection
  and critical path (`orchestrator/dag.py`).
- Saved named routines replayed through the same safety gate
  (`orchestrator/routines.py`).
- Checkpoint/resume and provider rate-limit handling
  (`orchestrator/checkpoint.py`, `orchestrator/ratelimit.py`).

## Not planned
- Autonomous execution without a dry-run preview and safety gate.

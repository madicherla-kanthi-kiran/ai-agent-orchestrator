# Roadmap

Planner, decider and safety gate for agent tasks, with provider fallback,
dry-run previews and an audit log. 46 tests, CI on GitHub Actions.

## Now
- Replay a past run from its audit log to debug decisions after the fact.
- Property-based tests around the safety gate so blocked actions stay
  blocked under randomised plans.

## Next
- Per-provider cost and latency tracking in the audit log.
- Saved routines with versioned plan templates.

## Later
- Parallel plan execution with dependency ordering and partial-failure
  reporting.

## Not planned
- Autonomous execution without a dry-run preview and safety gate.

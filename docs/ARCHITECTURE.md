# Architecture — AI Agent Orchestrator

```mermaid
flowchart LR
    G[User Goal] --> P[Planner]
    P --> L[Step Loop <= max_steps]
    L --> D[Decider: safe / risky / blocked]
    D --> SG[SafetyGate]
    SG -->|blocked| ST[Stop & Audit]
    SG -->|needs-confirmation| AU[Audit & Skip]
    SG -->|ok & dry_run| DR[Dry-Run Result]
    SG -->|ok| EX[Executor + Retries]
    EX --> AU2[Audit JSON Telemetry]
    PR[ProviderRouter] -.->|Fallback + Cooldown| P
```

## Components
1. **`orchestrator/core.py`**: Core state pipeline (`Planner -> Decider -> SafetyGate -> Executor`), bounded `max_steps`, configurable exponential-backoff retries, and `summary()` telemetry.
2. **`orchestrator/providers.py`**: Ordered multi-provider fallback with injectable monotonic clock cooldown on `RateLimited`.
3. **`orchestrator/routines.py`**: JSON persistence store for repeatable goal routines.

# Failure Modes & Mitigations

| Failure Scenario | Trigger | Containment & Behavior |
|---|---|---|
| Destructive Command | Matches `BLOCKED` regex (`rm -rf`, `drop table`, `format disk`) | Immediate halt (`status="blocked"`), subsequent steps never run |
| Privileged/Side-Effect Step | Matches `RISKY` regex without `confirm()` approval | Records `needs-confirmation` without invocation |
| Runaway Plan | Steps exceed `max_steps` | Halts safely with `budget-exceeded` |
| Transient Tool Error | Tool raises exception & `max_retries > 0` | Retries with optional exponential backoff; if exhausted, logs `failed` & stops |
| Provider Rate Limit | `RateLimited` raised in `ProviderRouter` | Exponential cooldown tracked via `clock()`, transparent fallback to next provider |

# Checkpoints and rate limits

## Checkpoints (`orchestrator/checkpoint.py`)

Long runs survive restarts. `CheckpointStore` keeps one JSON file per
run id with atomic writes (temp file + rename), a SHA-256 integrity
checksum verified on load, and a format version so incompatible files
fail loudly instead of resuming from garbage. Run ids are validated
as identifiers, never paths, so `../` traversal is rejected. State
must be a JSON-serialisable dict; loading never executes code (no
pickle). `prune(keep=N)` bounds disk use to the newest N runs.

```python
from orchestrator import CheckpointStore

store = CheckpointStore(".checkpoints")
store.save("run-42", {"goal": "...", "completed_steps": 3})
state = store.load("run-42").state   # after a restart
```

See `examples/checkpoint_resume.py` for a runnable version.

## Rate limits (`orchestrator/ratelimit.py`)

Two thread-safe limiters with an injectable clock, both returning a
`RateDecision(allowed, retry_after_seconds, remaining)`:

- `TokenBucket(capacity, refill_per_second)` — burst-friendly, for
  provider APIs.
- `SlidingWindowLimiter(limit, window_seconds)` — hard per-key quota
  (per tool / provider / user), e.g. 60 calls per minute.

## Measured locally (small state, tmpfs — indicative only)

| Operation | Throughput |
|---|---|
| Checkpoint save (atomic + fsync) | ~8,900/s |
| Checkpoint load (checksum verified) | ~24,600/s |
| Token bucket decision | ~545,000/s |

Real disks will be slower for saves; checkpoint at step boundaries,
not per token.

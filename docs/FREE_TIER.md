# Running at zero cost

The orchestrator works with no paid API. `orchestrator.free_tier`
adds three layers, in order:

1. **Response cache** (`ResponseCache`) — repeat prompts (after
   whitespace/case normalisation) are answered from a bounded LRU
   cache with a TTL, so quota is never spent twice on the same ask.
2. **Ordered free-provider fallback** (`FreeFirstRouter`) — providers
   are tried in order; a rate-limited or failing free tier falls
   through to the next one. `FreeFirstRouter.from_env(handlers)`
   includes only providers whose API-key environment variable is set
   (presence only — key values are never read or logged here).
3. **Offline mode** — with no provider available, or
   `ORCHESTRATOR_OFFLINE=1`, a deterministic local responder returns a
   clearly labelled offline answer restating the task. It is not a
   language model and does not pretend to be one.

```python
from orchestrator import FreeFirstRouter
from orchestrator.providers import Provider

router = FreeFirstRouter(providers=[
    Provider("free-a", my_free_tier_handler),
    Provider("free-b", my_second_handler),
])
source, text = router.complete("summarise this note")
# source is "free-a", "cache:free-a", "free-b" or "offline"
```

No network calls are made by this module; provider handlers supplied
by the caller do any real I/O. Free-tier terms change — check each
provider's current limits before relying on them.

"""Free-first provider routing: cache, ordered fallback, offline mode.

The orchestrator should keep working when no paid API is available.
This module layers three zero-cost behaviours on top of
``orchestrator.providers.ProviderRouter``:

1. **Response cache** -- identical prompts (after whitespace/case
   normalisation) are answered from a bounded LRU cache with a TTL,
   so repeat work never burns provider quota twice.
2. **Ordered free-provider fallback** -- providers are tried in the
   order given; a rate-limited or failing provider falls through to
   the next one instead of failing the run (see ``ProviderRouter``).
   Which providers are usable is decided from environment-variable
   *presence* only; key values are never read, logged or stored here.
3. **Offline mode** -- when every provider is unavailable (or
   ``ORCHESTRATOR_OFFLINE=1``), a deterministic local responder
   returns a clearly-labelled offline answer built from the prompt
   itself. It does not pretend to be a model: the reply says it is
   offline and echoes the task so a human can act on it later.

Standard library only. No network calls are made by this module;
provider handlers supplied by the caller do any real I/O.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable, Mapping, Optional

from .providers import Provider, ProviderError, ProviderRouter

# Environment variables that commonly hold a free-tier API key, in the
# order they should be preferred. Only presence is checked. The list
# is deliberately generic: any compatible free endpoint can be
# wired in by the caller as a Provider handler.
FREE_PROVIDER_ENV_VARS = (
    "GEMINI_API_KEY",
    "OPENROUTER_API_KEY",
    "GROQ_API_KEY",
    "COHERE_API_KEY",
    "HUGGINGFACE_API_KEY",
    "NVIDIA_API_KEY",
)

OFFLINE_ENV_VAR = "ORCHESTRATOR_OFFLINE"


def normalise_prompt(prompt: str) -> str:
    """Collapse whitespace and case so trivial variants share a cache slot."""
    return " ".join(prompt.lower().split())


def prompt_key(prompt: str) -> str:
    """Stable cache key for a prompt (hash, so prompts are not stored raw)."""
    return hashlib.sha256(normalise_prompt(prompt).encode("utf-8")).hexdigest()


class ResponseCache:
    """Thread-safe bounded LRU cache for provider responses, with TTL."""

    def __init__(self, maxsize: int = 256, ttl_seconds: float = 3600.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        if maxsize <= 0:
            raise ValueError("maxsize must be positive")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        self.maxsize = maxsize
        self.ttl_seconds = ttl_seconds
        self._clock = clock
        self._entries: "OrderedDict[str, tuple[float, str, str]]" = OrderedDict()
        self._lock = threading.Lock()
        self._hits = 0
        self._misses = 0

    def get(self, prompt: str) -> Optional[tuple[str, str]]:
        """Return ``(provider_name, response)`` or None on miss/expiry."""
        key = prompt_key(prompt)
        now = self._clock()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                self._misses += 1
                return None
            stored_at, provider, response = entry
            if now - stored_at > self.ttl_seconds:
                del self._entries[key]
                self._misses += 1
                return None
            self._entries.move_to_end(key)
            self._hits += 1
            return provider, response

    def put(self, prompt: str, provider: str, response: str) -> None:
        with self._lock:
            self._entries[prompt_key(prompt)] = (self._clock(), provider, response)
            self._entries.move_to_end(prompt_key(prompt))
            while len(self._entries) > self.maxsize:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def stats(self) -> dict:
        with self._lock:
            total = self._hits + self._misses
            return {
                "size": len(self._entries),
                "maxsize": self.maxsize,
                "hits": self._hits,
                "misses": self._misses,
                "hit_rate": round(self._hits / total, 4) if total else 0.0,
            }


def offline_response(prompt: str) -> str:
    """Deterministic, clearly-labelled answer used with no provider.

    This is not a language model. It restates the task and lists the
    next manual steps, so an offline run still produces something a
    human can pick up instead of an exception.
    """
    task = " ".join(prompt.split()) or "(empty prompt)"
    return (
        "[offline mode] No provider was available, so this task was "
        "not sent anywhere.\n"
        f"Task: {task}\n"
        "Next steps: retry when a free provider key is configured, "
        "or complete the task manually."
    )


def available_free_providers(env: Optional[Mapping[str, str]] = None) -> list[str]:
    """Names of free-provider env vars that are set (values never read)."""
    environ = os.environ if env is None else env
    return [name for name in FREE_PROVIDER_ENV_VARS if environ.get(name)]


def offline_requested(env: Optional[Mapping[str, str]] = None) -> bool:
    environ = os.environ if env is None else env
    return environ.get(OFFLINE_ENV_VAR, "").strip().lower() in {"1", "true", "yes"}


@dataclass
class FreeFirstRouter:
    """Cache-first, fallback-second, offline-last completion router.

    ``providers`` is an ordered list of ``Provider`` objects (free
    tiers first). ``complete`` returns ``(source, text)`` where source
    is the provider name, ``"cache:<provider>"`` for a cached reply,
    or ``"offline"`` when the local responder answered.
    """

    providers: list = field(default_factory=list)
    cache: ResponseCache = field(default_factory=ResponseCache)
    offline: bool = False
    allow_offline_fallback: bool = True

    def complete(self, prompt: str) -> tuple[str, str]:
        if not prompt or not prompt.strip():
            raise ValueError("prompt must not be empty")
        cached = self.cache.get(prompt)
        if cached is not None:
            provider, response = cached
            return f"cache:{provider}", response
        if self.offline or not self.providers:
            if not self.allow_offline_fallback:
                raise ProviderError("offline mode and offline fallback disabled")
            return "offline", offline_response(prompt)
        try:
            provider, response = ProviderRouter(self.providers).complete(prompt)
        except ProviderError:
            if not self.allow_offline_fallback:
                raise
            return "offline", offline_response(prompt)
        self.cache.put(prompt, provider, response)
        return provider, response

    @classmethod
    def from_env(cls, handlers: Mapping[str, Callable[[str], str]],
                 env: Optional[Mapping[str, str]] = None,
                 **kwargs) -> "FreeFirstRouter":
        """Build a router from handlers keyed by env-var name.

        Only handlers whose env var is present are included, in
        ``FREE_PROVIDER_ENV_VARS`` order. Unknown handler names are
        appended afterwards in the order given, so custom free
        endpoints still work. With no keys set the router is
        offline-only, which is a valid zero-cost configuration.
        """
        environ = os.environ if env is None else env
        ordered = [name for name in FREE_PROVIDER_ENV_VARS if name in handlers]
        ordered += [name for name in handlers if name not in FREE_PROVIDER_ENV_VARS]
        providers = [
            Provider(name=name, handler=handlers[name])
            for name in ordered
            if environ.get(name) or name not in FREE_PROVIDER_ENV_VARS
        ]
        return cls(providers=providers,
                   offline=offline_requested(environ), **kwargs)

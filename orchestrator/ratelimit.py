"""Rate limiting for tool and provider calls.

Two small, thread-safe limiters with an injectable clock (so tests
never sleep):

* ``TokenBucket`` -- smooths bursts: up to ``capacity`` calls at once,
  refilling at ``refill_per_second``. The right shape for provider
  APIs that allow short bursts but cap sustained rate.
* ``SlidingWindowLimiter`` -- at most ``limit`` calls in any trailing
  ``window_seconds`` window, tracked per key (per tool, per provider,
  per user). The right shape for hard quotas such as "60 calls/minute".

Both answer the same question -- ``try_acquire()`` returns a
``RateDecision`` saying whether the call may proceed and, if not, how
long to wait -- so callers can swap strategies without code changes.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass

__all__ = ["RateDecision", "SlidingWindowLimiter", "TokenBucket"]


@dataclass(frozen=True)
class RateDecision:
    allowed: bool
    retry_after_seconds: float = 0.0
    remaining: int = 0


class TokenBucket:
    def __init__(self, capacity: float, refill_per_second: float,
                 clock=time.monotonic):
        if capacity < 1:
            raise ValueError("capacity must be at least 1")
        if refill_per_second <= 0:
            raise ValueError("refill_per_second must be positive")
        self.capacity = float(capacity)
        self.refill_per_second = float(refill_per_second)
        self._clock = clock
        self._tokens = float(capacity)
        self._updated_at = clock()
        self._lock = threading.Lock()

    def _refill(self, now: float) -> None:
        elapsed = max(0.0, now - self._updated_at)
        self._tokens = min(self.capacity,
                           self._tokens + elapsed * self.refill_per_second)
        self._updated_at = now

    def try_acquire(self, tokens: float = 1.0) -> RateDecision:
        if tokens <= 0:
            raise ValueError("tokens must be positive")
        with self._lock:
            self._refill(self._clock())
            if self._tokens >= tokens:
                self._tokens -= tokens
                return RateDecision(True, 0.0, int(self._tokens))
            deficit = tokens - self._tokens
            return RateDecision(False, deficit / self.refill_per_second, 0)

    @property
    def available(self) -> float:
        with self._lock:
            self._refill(self._clock())
            return self._tokens


class SlidingWindowLimiter:
    """Per-key limit over a trailing window; keys are independent."""

    def __init__(self, limit: int, window_seconds: float,
                 clock=time.monotonic):
        if limit < 1:
            raise ValueError("limit must be at least 1")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be positive")
        self.limit = limit
        self.window_seconds = float(window_seconds)
        self._clock = clock
        self._events: dict[str, deque] = {}
        self._lock = threading.Lock()

    def try_acquire(self, key: str = "default") -> RateDecision:
        now = self._clock()
        cutoff = now - self.window_seconds
        with self._lock:
            events = self._events.setdefault(key, deque())
            while events and events[0] <= cutoff:
                events.popleft()
            if len(events) < self.limit:
                events.append(now)
                return RateDecision(True, 0.0, self.limit - len(events))
            retry_after = events[0] + self.window_seconds - now
            return RateDecision(False, max(0.0, retry_after), 0)

    def reset(self, key: str | None = None) -> None:
        with self._lock:
            if key is None:
                self._events.clear()
            else:
                self._events.pop(key, None)

"""Resilience primitives: retry, circuit breaker, budget, timeout.

Standard library only, and deterministic where it matters: retry jitter
is derived from an explicit seed, so the same policy always produces the
same delay sequence (reproducible in tests and logs, no global RNG state
is touched). Clocks and sleepers are injectable for the same reason.

Nothing here is wired into the runtime automatically; callers opt in by
wrapping the operation that can fail, e.g. a provider or tool call::

    policy = RetryPolicy(max_attempts=4, base_delay=0.2, seed=7)
    result = retry(lambda: provider.call(prompt), policy)

    breaker = CircuitBreaker(failure_threshold=5, recovery_timeout=30)
    result = breaker.call(provider.call, prompt)

    budget = TokenCostBudget(max_tokens=100_000, max_cost=5.0,
                             input_cost_per_1k=0.001,
                             output_cost_per_1k=0.002)
    budget.charge(input_tokens=800, output_tokens=200, label="summarise")

    result = with_timeout(slow_tool, timeout=2.0)
"""
import functools
import random
import threading
import time
from dataclasses import dataclass, field
from enum import Enum

__all__ = [
    "BudgetExceeded",
    "CircuitBreaker",
    "CircuitOpenError",
    "CircuitState",
    "OperationTimeoutError",
    "RetryPolicy",
    "TokenCostBudget",
    "UsageRecord",
    "retry",
    "retryable",
    "timeout",
    "with_timeout",
]


# ---------------------------------------------------------------------------
# Retry with exponential backoff + deterministic jitter
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RetryPolicy:
    """How many times to try, and how long to wait between attempts.

    The delay before retry ``attempt`` (0-based: the wait after the first
    failure is attempt 0) is::

        capped = min(max_delay, base_delay * multiplier ** attempt)
        delay  = capped * (1 + jitter_fraction * (2 * u - 1))

    where ``u`` in [0, 1) comes from a PRNG seeded by ``seed`` and the
    attempt number. The same policy therefore always yields the same
    delays, in any process, without touching global random state.
    ``jitter_fraction=0`` gives pure exponential backoff.
    """

    max_attempts: int = 3
    base_delay: float = 0.1
    max_delay: float = 30.0
    multiplier: float = 2.0
    jitter_fraction: float = 0.25
    seed: int = 0

    def __post_init__(self):
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if self.base_delay < 0:
            raise ValueError("base_delay must be >= 0")
        if self.max_delay < self.base_delay:
            raise ValueError("max_delay must be >= base_delay")
        if self.multiplier < 1:
            raise ValueError("multiplier must be >= 1")
        if not 0 <= self.jitter_fraction <= 1:
            raise ValueError("jitter_fraction must be between 0 and 1")

    def delay_for(self, attempt):
        """Delay (seconds) before retrying after failure ``attempt``."""
        if attempt < 0:
            raise ValueError("attempt must be >= 0")
        capped = min(self.max_delay, self.base_delay * self.multiplier ** attempt)
        if self.jitter_fraction == 0 or capped == 0:
            return capped
        # A fresh PRNG per (seed, attempt) keeps delay_for pure: asking
        # for attempt 2 first gives the same value as reaching it in order.
        u = random.Random(f"{self.seed}:{attempt}").random()
        return max(0.0, capped * (1 + self.jitter_fraction * (2 * u - 1)))

    def delays(self):
        """All inter-attempt delays, in order (``max_attempts - 1`` of them)."""
        return [self.delay_for(i) for i in range(self.max_attempts - 1)]


def retry(fn, policy=None, *, retry_on=(Exception,), sleep=time.sleep,
          on_retry=None):
    """Call ``fn()`` until it succeeds or ``policy.max_attempts`` is hit.

    Only exceptions matching ``retry_on`` are retried; anything else
    propagates immediately. When attempts run out the *last* exception
    is re-raised unchanged, so callers see the real failure.
    ``on_retry(attempt, exception, delay)`` is called before each sleep.
    """
    policy = policy or RetryPolicy()
    if not retry_on:
        raise ValueError("retry_on must name at least one exception type")
    for attempt in range(policy.max_attempts):
        try:
            return fn()
        except retry_on as exc:
            if attempt == policy.max_attempts - 1:
                raise
            delay = policy.delay_for(attempt)
            if on_retry is not None:
                on_retry(attempt, exc, delay)
            if delay > 0:
                sleep(delay)


def retryable(policy=None, *, retry_on=(Exception,), sleep=time.sleep,
              on_retry=None):
    """Decorator form of :func:`retry`."""
    def decorator(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            return retry(lambda: fn(*args, **kwargs), policy,
                         retry_on=retry_on, sleep=sleep, on_retry=on_retry)
        return wrapper
    return decorator


# ---------------------------------------------------------------------------
# Circuit breaker
# ---------------------------------------------------------------------------

class CircuitState(str, Enum):
    CLOSED = "closed"        # calls pass through
    OPEN = "open"            # calls fail fast
    HALF_OPEN = "half_open"  # a probe call is allowed through


class CircuitOpenError(RuntimeError):
    """Raised instead of calling through an open (or busy half-open) breaker."""

    def __init__(self, retry_after):
        self.retry_after = retry_after
        super().__init__(
            f"circuit is open; retry after {retry_after:.3g}s"
        )


class CircuitBreaker:
    """Fail fast after repeated failures, then probe for recovery.

    CLOSED: calls pass; ``failure_threshold`` consecutive failures open
    the breaker (a success resets the count). OPEN: calls raise
    :class:`CircuitOpenError` without running, until
    ``recovery_timeout`` seconds have passed. HALF_OPEN: one probe call
    at a time is let through; ``success_threshold`` probe successes
    close the breaker, any probe failure re-opens it for another
    ``recovery_timeout``.

    Only ``expected_exceptions`` count as failures; other exceptions
    propagate without affecting the breaker (a programming error should
    not trip it). Thread-safe; ``clock`` is injectable for tests.
    """

    def __init__(self, failure_threshold=5, recovery_timeout=30.0,
                 success_threshold=1, expected_exceptions=(Exception,),
                 clock=time.monotonic):
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1")
        if success_threshold < 1:
            raise ValueError("success_threshold must be >= 1")
        if recovery_timeout < 0:
            raise ValueError("recovery_timeout must be >= 0")
        if not expected_exceptions:
            raise ValueError("expected_exceptions must not be empty")
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.success_threshold = success_threshold
        self.expected_exceptions = expected_exceptions
        self._clock = clock
        self._lock = threading.Lock()
        self._state = CircuitState.CLOSED
        self._consecutive_failures = 0
        self._probe_successes = 0
        self._opened_at = None
        self._probe_in_flight = False

    # -- state inspection --------------------------------------------------

    @property
    def state(self):
        with self._lock:
            self._refresh_locked()
            return self._state

    @property
    def consecutive_failures(self):
        with self._lock:
            return self._consecutive_failures

    def _refresh_locked(self):
        """OPEN -> HALF_OPEN once the recovery timeout has elapsed."""
        if (self._state is CircuitState.OPEN
                and self._clock() - self._opened_at >= self.recovery_timeout):
            self._state = CircuitState.HALF_OPEN
            self._probe_successes = 0
            self._probe_in_flight = False

    def reset(self):
        """Force the breaker closed and clear all counters."""
        with self._lock:
            self._state = CircuitState.CLOSED
            self._consecutive_failures = 0
            self._probe_successes = 0
            self._opened_at = None
            self._probe_in_flight = False

    # -- calling through ----------------------------------------------------

    def call(self, fn, *args, **kwargs):
        """Run ``fn(*args, **kwargs)`` under the breaker's protection."""
        with self._lock:
            self._refresh_locked()
            if self._state is CircuitState.OPEN:
                remaining = self.recovery_timeout - (
                    self._clock() - self._opened_at)
                raise CircuitOpenError(max(0.0, remaining))
            probing = self._state is CircuitState.HALF_OPEN
            if probing:
                if self._probe_in_flight:
                    raise CircuitOpenError(0.0)
                self._probe_in_flight = True
        try:
            result = fn(*args, **kwargs)
        except self.expected_exceptions:
            self._record_failure(probing)
            raise
        except BaseException:
            # Not a counted failure, but a probe slot must not leak.
            if probing:
                with self._lock:
                    self._probe_in_flight = False
            raise
        self._record_success(probing)
        return result

    def _record_success(self, probing):
        with self._lock:
            if probing:
                self._probe_in_flight = False
                self._probe_successes += 1
                if self._probe_successes >= self.success_threshold:
                    self._state = CircuitState.CLOSED
                    self._consecutive_failures = 0
                    self._probe_successes = 0
                    self._opened_at = None
            elif self._state is CircuitState.CLOSED:
                self._consecutive_failures = 0

    def _record_failure(self, probing):
        with self._lock:
            if probing:
                self._probe_in_flight = False
                self._probe_successes = 0
                self._open_locked()
            elif self._state is CircuitState.CLOSED:
                self._consecutive_failures += 1
                if self._consecutive_failures >= self.failure_threshold:
                    self._open_locked()

    def _open_locked(self):
        self._state = CircuitState.OPEN
        self._opened_at = self._clock()

    def __call__(self, fn):
        """Decorator form: ``@breaker`` wraps a function."""
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            return self.call(fn, *args, **kwargs)
        return wrapper


# ---------------------------------------------------------------------------
# Token / cost budget
# ---------------------------------------------------------------------------

class BudgetExceeded(RuntimeError):
    """A charge would exceed the token or cost limit; nothing was charged."""

    def __init__(self, message, *, limit, used, requested):
        self.limit = limit
        self.used = used
        self.requested = requested
        super().__init__(message)


@dataclass(frozen=True)
class UsageRecord:
    label: str | None
    input_tokens: int
    output_tokens: int
    cost: float

    @property
    def total_tokens(self):
        return self.input_tokens + self.output_tokens


@dataclass
class TokenCostBudget:
    """Thread-safe token + money budget for a run.

    Either limit may be ``None`` (tracked but unbounded). A charge that
    would exceed either limit raises :class:`BudgetExceeded` and is
    *not* applied, so totals never overshoot and the caller can decide
    to stop, shrink the request, or raise the budget. Cost is computed
    from the per-1k-token rates unless an explicit ``cost`` is given
    (e.g. the provider reported the real charge).
    """

    max_tokens: int | None = None
    max_cost: float | None = None
    input_cost_per_1k: float = 0.0
    output_cost_per_1k: float = 0.0
    _used_tokens: int = field(default=0, init=False, repr=False)
    _used_cost: float = field(default=0.0, init=False, repr=False)
    _history: list = field(default_factory=list, init=False, repr=False)
    _lock: threading.Lock = field(
        default_factory=threading.Lock, init=False, repr=False, compare=False)

    def __post_init__(self):
        if self.max_tokens is not None and self.max_tokens < 0:
            raise ValueError("max_tokens must be >= 0 or None")
        if self.max_cost is not None and self.max_cost < 0:
            raise ValueError("max_cost must be >= 0 or None")
        if self.input_cost_per_1k < 0 or self.output_cost_per_1k < 0:
            raise ValueError("per-1k rates must be >= 0")

    def estimate_cost(self, input_tokens=0, output_tokens=0):
        """Cost of a hypothetical call at the configured rates."""
        self._validate(input_tokens, output_tokens, None)
        return (input_tokens * self.input_cost_per_1k
                + output_tokens * self.output_cost_per_1k) / 1000.0

    @staticmethod
    def _validate(input_tokens, output_tokens, cost):
        for name, value in (("input_tokens", input_tokens),
                            ("output_tokens", output_tokens)):
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"{name} must be a non-negative int")
        if cost is not None and cost < 0:
            raise ValueError("cost must be >= 0")

    def charge(self, input_tokens=0, output_tokens=0, *, cost=None,
               label=None):
        """Record usage atomically; raise BudgetExceeded if it won't fit."""
        self._validate(input_tokens, output_tokens, cost)
        tokens = input_tokens + output_tokens
        amount = self.estimate_cost(input_tokens, output_tokens) \
            if cost is None else float(cost)
        with self._lock:
            if (self.max_tokens is not None
                    and self._used_tokens + tokens > self.max_tokens):
                raise BudgetExceeded(
                    f"token budget exceeded ({self._used_tokens + tokens} "
                    f"> {self.max_tokens})",
                    limit=self.max_tokens, used=self._used_tokens,
                    requested=tokens)
            if (self.max_cost is not None
                    and self._used_cost + amount > self.max_cost):
                raise BudgetExceeded(
                    f"cost budget exceeded ({self._used_cost + amount:g} "
                    f"> {self.max_cost:g})",
                    limit=self.max_cost, used=self._used_cost,
                    requested=amount)
            self._used_tokens += tokens
            self._used_cost += amount
            record = UsageRecord(label, input_tokens, output_tokens, amount)
            self._history.append(record)
            return record

    def can_afford(self, input_tokens=0, output_tokens=0, *, cost=None):
        """True if :meth:`charge` with the same arguments would succeed."""
        self._validate(input_tokens, output_tokens, cost)
        tokens = input_tokens + output_tokens
        amount = self.estimate_cost(input_tokens, output_tokens) \
            if cost is None else float(cost)
        with self._lock:
            if self.max_tokens is not None \
                    and self._used_tokens + tokens > self.max_tokens:
                return False
            if self.max_cost is not None \
                    and self._used_cost + amount > self.max_cost:
                return False
            return True

    @property
    def used_tokens(self):
        with self._lock:
            return self._used_tokens

    @property
    def used_cost(self):
        with self._lock:
            return self._used_cost

    @property
    def remaining_tokens(self):
        """Tokens left, or ``None`` when unbounded."""
        with self._lock:
            if self.max_tokens is None:
                return None
            return self.max_tokens - self._used_tokens

    @property
    def remaining_cost(self):
        """Cost left, or ``None`` when unbounded."""
        with self._lock:
            if self.max_cost is None:
                return None
            return self.max_cost - self._used_cost

    @property
    def history(self):
        """Tuple of UsageRecords, in charge order."""
        with self._lock:
            return tuple(self._history)

    def snapshot(self):
        with self._lock:
            return {
                "used_tokens": self._used_tokens,
                "max_tokens": self.max_tokens,
                "remaining_tokens": None if self.max_tokens is None
                else self.max_tokens - self._used_tokens,
                "used_cost": self._used_cost,
                "max_cost": self.max_cost,
                "remaining_cost": None if self.max_cost is None
                else self.max_cost - self._used_cost,
                "charges": len(self._history),
            }

    def reset(self):
        with self._lock:
            self._used_tokens = 0
            self._used_cost = 0.0
            self._history.clear()


# ---------------------------------------------------------------------------
# Timeout wrapper
# ---------------------------------------------------------------------------

class OperationTimeoutError(TimeoutError):
    """The wrapped call did not finish within its timeout."""

    def __init__(self, timeout_seconds):
        self.timeout = timeout_seconds
        super().__init__(f"operation timed out after {timeout_seconds:g}s")


def with_timeout(fn, timeout, *args, **kwargs):
    """Run ``fn(*args, **kwargs)``, raising if it takes over ``timeout`` s.

    The call runs on a daemon thread. Python cannot kill a thread, so on
    timeout the caller is unblocked immediately but the abandoned call
    keeps running in the background until it returns on its own — use
    this to bound *waiting*, and make the wrapped operation itself
    cancellable (socket timeouts, deadlines) where side effects matter.
    Exceptions from ``fn`` propagate unchanged.
    """
    if timeout is None or timeout <= 0:
        raise ValueError("timeout must be > 0")
    outcome = {}

    def run():
        try:
            outcome["result"] = fn(*args, **kwargs)
        except BaseException as exc:  # re-raised in the calling thread
            outcome["error"] = exc

    thread = threading.Thread(target=run, daemon=True,
                              name="orchestrator-timeout")
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise OperationTimeoutError(timeout)
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("result")


def timeout(seconds):
    """Decorator form of :func:`with_timeout`."""
    if seconds is None or seconds <= 0:
        raise ValueError("timeout must be > 0")

    def decorator(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            return with_timeout(fn, seconds, *args, **kwargs)
        return wrapper
    return decorator

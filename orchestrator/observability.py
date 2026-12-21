"""Observability: spans/traces, metrics and latency percentiles.

Standard library only. This module is deliberately independent of the
agent runtime so it can wrap any callable (the HTTP API in
``orchestrator.api`` uses it to trace ``/run`` requests, but nothing
here imports the runtime).

Concepts, following the usual tracing/metrics vocabulary:

* A **span** is one timed operation. Spans nest: a span started while
  another is active (in the same context) becomes its child.
* A **trace** is every span sharing one ``trace_id`` -- typically one
  goal run, from the root span down to individual steps.
* A **counter** only goes up (``runs_total``, ``steps_total`` ...).
* A **histogram** records observations (usually durations in
  milliseconds) and reports count/sum/min/max/mean plus latency
  percentiles (p50/p90/p95/p99) and bucket counts.

Counters and histograms accept labels, e.g.
``metrics.increment("steps_total", {"status": "ok"})``; each label
combination is tracked separately, Prometheus-style.

Everything is thread-safe, keeps only bounded in-memory state, and
exports to plain JSON-serialisable dicts (``to_dict`` / ``export_json``)
so it can be served over HTTP or written to a file without a vendor SDK.
"""
import contextvars
import functools
import json
import math
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field

__all__ = [
    "Span", "Trace", "Tracer", "Counter", "Histogram",
    "MetricsRegistry", "Observability", "percentile",
    "DEFAULT_BUCKETS_MS", "DEFAULT_PERCENTILES",
]

#: Default histogram bucket upper bounds, in milliseconds. The final
#: implicit bucket is ``+Inf`` and catches everything above the last bound.
DEFAULT_BUCKETS_MS = (1.0, 5.0, 10.0, 25.0, 50.0, 100.0, 250.0,
                      500.0, 1000.0, 2500.0, 5000.0, 10000.0)

#: Percentiles reported for every histogram.
DEFAULT_PERCENTILES = (50.0, 90.0, 95.0, 99.0)

#: Observations retained per histogram series for percentile maths.
#: Older observations still count toward count/sum/buckets, they are
#: just no longer available for exact percentile calculation.
MAX_OBSERVATIONS = 10_000

#: Traces retained by a tracer; the oldest finished traces are dropped.
MAX_TRACES = 1_000


def percentile(values, pct):
    """Return the ``pct``-th percentile of ``values`` (0-100).

    Linear interpolation between closest ranks (the method NumPy calls
    ``linear``). Returns ``None`` for an empty input so callers can
    distinguish "no data" from a genuine zero.
    """
    if not 0.0 <= pct <= 100.0:
        raise ValueError(f"percentile must be between 0 and 100, got {pct!r}")
    ordered = sorted(values)
    if not ordered:
        return None
    if len(ordered) == 1:
        return float(ordered[0])
    rank = (pct / 100.0) * (len(ordered) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return float(ordered[int(rank)])
    weight = rank - low
    return float(ordered[low] * (1.0 - weight) + ordered[high] * weight)


def _label_key(labels):
    """Normalise a label mapping to a hashable, order-independent key."""
    if not labels:
        return ()
    return tuple(sorted((str(k), str(v)) for k, v in labels.items()))


def _new_id():
    return uuid.uuid4().hex


# ---------------------------------------------------------------------------
# Spans and traces
# ---------------------------------------------------------------------------

@dataclass
class Span:
    """One timed operation within a trace."""

    name: str
    trace_id: str
    span_id: str = field(default_factory=_new_id)
    parent_id: str | None = None
    attributes: dict = field(default_factory=dict)
    events: list = field(default_factory=list)
    status: str = "unset"  # unset | ok | error
    error: str | None = None
    start_time: float = field(default_factory=time.time)
    _start_ns: int = field(default_factory=time.perf_counter_ns, repr=False)
    end_time: float | None = None
    _duration_ms: float | None = field(default=None, repr=False)

    @property
    def finished(self):
        return self.end_time is not None

    @property
    def duration_ms(self):
        """Elapsed milliseconds; live value while the span is open."""
        if self._duration_ms is not None:
            return self._duration_ms
        return (time.perf_counter_ns() - self._start_ns) / 1e6

    def set_attribute(self, key, value):
        self.attributes[str(key)] = value
        return self

    def add_event(self, name, **attributes):
        self.events.append({
            "name": str(name),
            "time": time.time(),
            "attributes": {str(k): v for k, v in attributes.items()},
        })
        return self

    def finish(self, status=None, error=None):
        """Close the span. Finishing twice is a no-op."""
        if self.finished:
            return self
        self._duration_ms = (time.perf_counter_ns() - self._start_ns) / 1e6
        self.end_time = time.time()
        if error is not None:
            self.error = str(error)
            self.status = "error"
        elif status is not None:
            self.status = status
        elif self.status == "unset":
            self.status = "ok"
        return self

    def to_dict(self):
        return {
            "name": self.name,
            "trace_id": self.trace_id,
            "span_id": self.span_id,
            "parent_id": self.parent_id,
            "status": self.status,
            "error": self.error,
            "attributes": dict(self.attributes),
            "events": [dict(e) for e in self.events],
            "start_time": self.start_time,
            "end_time": self.end_time,
            "duration_ms": round(self.duration_ms, 3),
        }


@dataclass
class Trace:
    """All spans that share a trace id, in start order."""

    trace_id: str
    spans: list = field(default_factory=list)

    @property
    def root(self):
        for span in self.spans:
            if span.parent_id is None:
                return span
        return self.spans[0] if self.spans else None

    @property
    def name(self):
        root = self.root
        return root.name if root else None

    @property
    def status(self):
        if any(s.status == "error" for s in self.spans):
            return "error"
        if self.spans and all(s.finished for s in self.spans):
            return "ok"
        return "running"

    @property
    def duration_ms(self):
        root = self.root
        return root.duration_ms if root else 0.0

    @property
    def start_time(self):
        return min((s.start_time for s in self.spans), default=None)

    def to_dict(self):
        return {
            "trace_id": self.trace_id,
            "name": self.name,
            "status": self.status,
            "start_time": self.start_time,
            "duration_ms": round(self.duration_ms, 3),
            "span_count": len(self.spans),
            "spans": [s.to_dict() for s in self.spans],
        }


# The span active in the current context, so nested spans parent
# themselves without callers threading ids through every function.
_current_span = contextvars.ContextVar("orchestrator_current_span", default=None)


class Tracer:
    """Creates spans and retains recent traces in memory."""

    def __init__(self, max_traces=MAX_TRACES):
        self.max_traces = max_traces
        self._lock = threading.Lock()
        self._traces = {}  # trace_id -> Trace, insertion ordered

    # -- span creation --
    def start_span(self, name, attributes=None, parent=None):
        """Start (but do not finish) a span; caller must finish it.

        ``parent`` defaults to the span active in this context, if any.
        A span with no parent starts a new trace.
        """
        if parent is None:
            parent = _current_span.get()
        trace_id = parent.trace_id if parent is not None else _new_id()
        span = Span(
            name=str(name),
            trace_id=trace_id,
            parent_id=parent.span_id if parent is not None else None,
            attributes=dict(attributes or {}),
        )
        with self._lock:
            trace = self._traces.get(trace_id)
            if trace is None:
                trace = self._traces[trace_id] = Trace(trace_id=trace_id)
                self._evict_locked()
            trace.spans.append(span)
        return span

    @contextmanager
    def span(self, name, attributes=None):
        """Context manager: ``with tracer.span("step"): ...``.

        The span becomes the active parent for anything nested inside,
        is marked ``error`` (and the exception re-raised) if the block
        raises, and is always finished on exit.
        """
        span = self.start_span(name, attributes=attributes)
        token = _current_span.set(span)
        try:
            yield span
        except BaseException as exc:  # record, then let it propagate
            span.finish(error=f"{type(exc).__name__}: {exc}")
            raise
        else:
            span.finish()
        finally:
            _current_span.reset(token)

    def current_span(self):
        return _current_span.get()

    # -- queries --
    def get_trace(self, trace_id):
        with self._lock:
            return self._traces.get(trace_id)

    def traces(self, limit=None):
        """Most recent traces first."""
        with self._lock:
            traces = list(reversed(self._traces.values()))
        return traces[:limit] if limit is not None else traces

    def clear(self):
        with self._lock:
            self._traces.clear()

    def to_dict(self, limit=None):
        return {"traces": [t.to_dict() for t in self.traces(limit=limit)]}

    def export_json(self, limit=None, **json_kwargs):
        json_kwargs.setdefault("indent", 2)
        return json.dumps(self.to_dict(limit=limit), default=str, **json_kwargs)

    def _evict_locked(self):
        while len(self._traces) > self.max_traces:
            # Drop the oldest finished trace; never drop a running one
            # unless every retained trace is still running.
            victim = next(
                (tid for tid, t in self._traces.items()
                 if t.status != "running"),
                next(iter(self._traces)),
            )
            del self._traces[victim]


# ---------------------------------------------------------------------------
# Metrics: counters and histograms
# ---------------------------------------------------------------------------

class Counter:
    """A monotonically increasing value, split by label combination."""

    def __init__(self, name, help_text=""):
        self.name = str(name)
        self.help = help_text
        self._lock = threading.Lock()
        self._values = {}  # label key -> float

    def increment(self, amount=1.0, labels=None):
        if amount < 0:
            raise ValueError("counters only go up; amount must be >= 0")
        key = _label_key(labels)
        with self._lock:
            self._values[key] = self._values.get(key, 0.0) + float(amount)
            return self._values[key]

    def value(self, labels=None):
        with self._lock:
            return self._values.get(_label_key(labels), 0.0)

    @property
    def total(self):
        with self._lock:
            return sum(self._values.values())

    def to_dict(self):
        with self._lock:
            series = [
                {"labels": dict(key), "value": value}
                for key, value in sorted(self._values.items())
            ]
        return {"name": self.name, "type": "counter", "help": self.help,
                "total": sum(s["value"] for s in series), "series": series}


class _HistogramSeries:
    __slots__ = ("count", "sum", "min", "max", "observations", "buckets")

    def __init__(self, bucket_bounds):
        self.count = 0
        self.sum = 0.0
        self.min = None
        self.max = None
        self.observations = []
        self.buckets = [0] * (len(bucket_bounds) + 1)  # last is +Inf


class Histogram:
    """Distribution of observations (durations in ms by convention)."""

    def __init__(self, name, help_text="", buckets=DEFAULT_BUCKETS_MS,
                 percentiles=DEFAULT_PERCENTILES,
                 max_observations=MAX_OBSERVATIONS):
        self.name = str(name)
        self.help = help_text
        self.bucket_bounds = tuple(float(b) for b in buckets)
        if list(self.bucket_bounds) != sorted(self.bucket_bounds):
            raise ValueError("histogram buckets must be in ascending order")
        self.percentiles = tuple(float(p) for p in percentiles)
        self.max_observations = max_observations
        self._lock = threading.Lock()
        self._series = {}  # label key -> _HistogramSeries

    def observe(self, value, labels=None):
        value = float(value)
        if math.isnan(value) or math.isinf(value):
            raise ValueError(f"cannot observe non-finite value {value!r}")
        key = _label_key(labels)
        with self._lock:
            series = self._series.get(key)
            if series is None:
                series = self._series[key] = _HistogramSeries(self.bucket_bounds)
            series.count += 1
            series.sum += value
            series.min = value if series.min is None else min(series.min, value)
            series.max = value if series.max is None else max(series.max, value)
            series.observations.append(value)
            if len(series.observations) > self.max_observations:
                del series.observations[: len(series.observations)
                                        - self.max_observations]
            for index, bound in enumerate(self.bucket_bounds):
                if value <= bound:
                    series.buckets[index] += 1
                    break
            else:
                series.buckets[-1] += 1
        return value

    def _series_snapshot(self, series):
        observations = list(series.observations)
        return {
            "count": series.count,
            "sum": round(series.sum, 3),
            "min": series.min,
            "max": series.max,
            "mean": round(series.sum / series.count, 3) if series.count else None,
            "percentiles": {
                f"p{int(p) if p == int(p) else p}": (
                    round(percentile(observations, p), 3)
                    if observations else None
                )
                for p in self.percentiles
            },
            "buckets": [
                {"le": bound, "count": count}
                for bound, count in zip(self.bucket_bounds, series.buckets)
            ] + [{"le": "+Inf", "count": series.buckets[-1]}],
        }

    def snapshot(self, labels=None):
        """Stats for one label combination (empty stats if unobserved)."""
        with self._lock:
            series = self._series.get(_label_key(labels))
            if series is None:
                series = _HistogramSeries(self.bucket_bounds)
            return self._series_snapshot(series)

    def percentile(self, pct, labels=None):
        with self._lock:
            series = self._series.get(_label_key(labels))
            observations = list(series.observations) if series else []
        return percentile(observations, pct)

    def to_dict(self):
        with self._lock:
            series = [
                {"labels": dict(key), **self._series_snapshot(value)}
                for key, value in sorted(self._series.items())
            ]
        return {"name": self.name, "type": "histogram", "help": self.help,
                "series": series}


class MetricsRegistry:
    """Named counters and histograms, created on first use."""

    def __init__(self):
        self._lock = threading.Lock()
        self._counters = {}
        self._histograms = {}
        self.created_at = time.time()

    def counter(self, name, help_text=""):
        with self._lock:
            counter = self._counters.get(name)
            if counter is None:
                counter = self._counters[name] = Counter(name, help_text)
            return counter

    def histogram(self, name, help_text="", **kwargs):
        with self._lock:
            histogram = self._histograms.get(name)
            if histogram is None:
                histogram = self._histograms[name] = Histogram(
                    name, help_text, **kwargs)
            return histogram

    def increment(self, name, amount=1.0, labels=None):
        return self.counter(name).increment(amount, labels=labels)

    def observe(self, name, value, labels=None):
        return self.histogram(name).observe(value, labels=labels)

    @contextmanager
    def timer(self, name, labels=None):
        """Time a block into a histogram (milliseconds), even on error."""
        start_ns = time.perf_counter_ns()
        try:
            yield
        finally:
            self.observe(name, (time.perf_counter_ns() - start_ns) / 1e6,
                         labels=labels)

    def snapshot(self):
        """JSON-serialisable view of every counter and histogram."""
        with self._lock:
            counters = list(self._counters.values())
            histograms = list(self._histograms.values())
        return {
            "counters": {c.name: c.to_dict() for c in counters},
            "histograms": {h.name: h.to_dict() for h in histograms},
            "uptime_s": round(time.time() - self.created_at, 3),
        }

    def to_dict(self):
        return self.snapshot()

    def export_json(self, **json_kwargs):
        json_kwargs.setdefault("indent", 2)
        return json.dumps(self.snapshot(), default=str, **json_kwargs)

    def clear(self):
        with self._lock:
            self._counters.clear()
            self._histograms.clear()
            self.created_at = time.time()


# ---------------------------------------------------------------------------
# Combined facade
# ---------------------------------------------------------------------------

class Observability:
    """Tracer + metrics together, with span timing wired into metrics.

    ``with obs.span("run_goal"):`` creates a span and, on exit, records
    ``run_goal_duration_ms`` in a histogram and increments
    ``run_goal_total`` labelled by outcome status. That gives latency
    percentiles and success/error counts for every traced operation
    without callers touching the registry directly.
    """

    def __init__(self, tracer=None, metrics=None):
        self.tracer = tracer or Tracer()
        self.metrics = metrics or MetricsRegistry()
        self.started_at = time.time()

    @contextmanager
    def span(self, name, attributes=None, record_metrics=True):
        span = None
        try:
            with self.tracer.span(name, attributes=attributes) as span:
                yield span
        finally:
            if record_metrics and span is not None and span.finished:
                self.metrics.observe(f"{name}_duration_ms", span.duration_ms)
                self.metrics.increment(f"{name}_total",
                                       labels={"status": span.status})

    def traced(self, name=None):
        """Decorator form of :meth:`span` for plain functions."""
        def decorator(fn):
            span_name = name or fn.__qualname__

            @functools.wraps(fn)
            def wrapper(*args, **kwargs):
                with self.span(span_name):
                    return fn(*args, **kwargs)

            return wrapper
        return decorator

    def record_run(self, goal, statuses, duration_ms):
        """Metrics for one finished goal run (used by the HTTP API)."""
        self.metrics.increment("runs_total",
                               labels={"ok": str(all(
                                   s in ("ok", "dry-run") for s in statuses)).lower()})
        self.metrics.observe("run_duration_ms", duration_ms)
        for status in statuses:
            self.metrics.increment("steps_total", labels={"status": status})

    def snapshot(self, trace_limit=50):
        return {
            "uptime_s": round(time.time() - self.started_at, 3),
            "metrics": self.metrics.snapshot(),
            "traces": [t.to_dict() for t in self.tracer.traces(limit=trace_limit)],
        }

    def export_json(self, trace_limit=50, **json_kwargs):
        """Whole observability state as a JSON string."""
        json_kwargs.setdefault("indent", 2)
        return json.dumps(self.snapshot(trace_limit=trace_limit),
                          default=str, **json_kwargs)

    def clear(self):
        self.tracer.clear()
        self.metrics.clear()
        self.started_at = time.time()

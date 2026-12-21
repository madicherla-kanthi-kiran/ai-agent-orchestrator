"""Tests for orchestrator.observability and orchestrator.api.

The API tests bind an ephemeral port (port=0) on loopback and talk to
the real server over HTTP with urllib -- no mocks, no fixed ports.
"""
import json
import sys
import pathlib
import threading
import urllib.error
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))

import pytest

from orchestrator.api import make_server
from orchestrator.observability import (
    Counter,
    Histogram,
    MetricsRegistry,
    Observability,
    Tracer,
    percentile,
)


# ---------------------------------------------------------------------------
# Percentiles / histograms / counters
# ---------------------------------------------------------------------------

def test_percentile_empty_and_single():
    assert percentile([], 50) is None
    assert percentile([7], 50) == 7.0
    assert percentile([7], 99) == 7.0


def test_percentile_known_values():
    values = list(range(1, 101))  # 1..100
    assert percentile(values, 0) == 1.0
    assert percentile(values, 50) == pytest.approx(50.5)
    assert percentile(values, 90) == pytest.approx(90.1)
    assert percentile(values, 95) == pytest.approx(95.05)
    assert percentile(values, 99) == pytest.approx(99.01)
    assert percentile(values, 100) == 100.0
    # Input order must not matter.
    assert percentile(values[::-1], 50) == pytest.approx(50.5)


def test_percentile_rejects_out_of_range():
    with pytest.raises(ValueError):
        percentile([1, 2], 101)
    with pytest.raises(ValueError):
        percentile([1, 2], -1)


def test_histogram_snapshot_percentiles_and_buckets():
    hist = Histogram("latency_ms", buckets=(10.0, 50.0, 100.0))
    for value in (5, 15, 25, 60, 500):
        hist.observe(value)
    snap = hist.snapshot()
    assert snap["count"] == 5
    assert snap["sum"] == 605.0
    assert snap["min"] == 5.0 and snap["max"] == 500.0
    assert snap["mean"] == pytest.approx(121.0)
    assert snap["percentiles"]["p50"] == pytest.approx(25.0)
    assert set(snap["percentiles"]) == {"p50", "p90", "p95", "p99"}
    buckets = {b["le"]: b["count"] for b in snap["buckets"]}
    assert buckets == {10.0: 1, 50.0: 2, 100.0: 1, "+Inf": 1}
    assert hist.percentile(50) == pytest.approx(25.0)


def test_histogram_labels_and_empty_snapshot():
    hist = Histogram("run_duration_ms")
    hist.observe(10, labels={"ok": "true"})
    hist.observe(30, labels={"ok": "true"})
    hist.observe(99, labels={"ok": "false"})
    assert hist.snapshot(labels={"ok": "true"})["count"] == 2
    assert hist.snapshot(labels={"ok": "false"})["percentiles"]["p50"] == 99.0
    empty = hist.snapshot(labels={"ok": "never-seen"})
    assert empty["count"] == 0 and empty["mean"] is None
    assert empty["percentiles"]["p95"] is None
    with pytest.raises(ValueError):
        hist.observe(float("nan"))


def test_counter_labels_and_monotonic():
    counter = Counter("steps_total")
    counter.increment(labels={"status": "ok"})
    counter.increment(2, labels={"status": "ok"})
    counter.increment(labels={"status": "blocked"})
    assert counter.value(labels={"status": "ok"}) == 3.0
    assert counter.value(labels={"status": "missing"}) == 0.0
    assert counter.total == 4.0
    with pytest.raises(ValueError):
        counter.increment(-1)


def test_metrics_registry_snapshot_and_json_export():
    metrics = MetricsRegistry()
    metrics.increment("runs_total", labels={"ok": "true"})
    with metrics.timer("run_duration_ms"):
        pass
    snapshot = metrics.snapshot()
    assert snapshot["counters"]["runs_total"]["total"] == 1.0
    hist = snapshot["histograms"]["run_duration_ms"]
    assert hist["series"][0]["count"] == 1
    assert hist["series"][0]["percentiles"]["p50"] is not None
    exported = json.loads(metrics.export_json())
    assert exported["counters"]["runs_total"]["type"] == "counter"
    assert "uptime_s" in exported


# ---------------------------------------------------------------------------
# Spans / traces
# ---------------------------------------------------------------------------

def test_nested_spans_form_one_trace():
    tracer = Tracer()
    with tracer.span("run_goal", attributes={"goal": "demo"}) as root:
        with tracer.span("step") as child:
            child.add_event("executed", tool="summarise")
        assert tracer.current_span() is root
    assert tracer.current_span() is None
    assert root.status == "ok" and root.finished
    assert root.duration_ms >= 0
    assert child.parent_id == root.span_id
    assert child.trace_id == root.trace_id

    traces = tracer.traces()
    assert len(traces) == 1
    trace = traces[0]
    assert trace.name == "run_goal" and trace.status == "ok"
    assert trace.root is root and len(trace.spans) == 2
    assert tracer.get_trace(root.trace_id) is trace
    assert tracer.get_trace("nope") is None

    payload = json.loads(tracer.export_json())
    span_dicts = payload["traces"][0]["spans"]
    assert span_dicts[0]["attributes"] == {"goal": "demo"}
    assert span_dicts[1]["events"][0]["name"] == "executed"
    assert span_dicts[1]["events"][0]["attributes"] == {"tool": "summarise"}


def test_span_records_error_and_reraises():
    tracer = Tracer()
    with pytest.raises(RuntimeError, match="boom"):
        with tracer.span("explode"):
            raise RuntimeError("boom")
    trace = tracer.traces()[0]
    assert trace.status == "error"
    assert trace.root.status == "error"
    assert "RuntimeError: boom" in trace.root.error


def test_separate_roots_are_separate_traces_newest_first():
    tracer = Tracer()
    with tracer.span("first"):
        pass
    with tracer.span("second"):
        pass
    assert [t.name for t in tracer.traces()] == ["second", "first"]
    assert [t.name for t in tracer.traces(limit=1)] == ["second"]
    tracer.clear()
    assert tracer.traces() == []


def test_observability_span_records_metrics_including_errors():
    obs = Observability()
    with obs.span("run_goal"):
        pass
    with pytest.raises(ValueError):
        with obs.span("run_goal"):
            raise ValueError("bad goal")
    counters = obs.metrics.snapshot()["counters"]
    series = {tuple(sorted(s["labels"].items())): s["value"]
              for s in counters["run_goal_total"]["series"]}
    assert series[(("status", "ok"),)] == 1.0
    assert series[(("status", "error"),)] == 1.0
    hist = obs.metrics.snapshot()["histograms"]["run_goal_duration_ms"]
    assert hist["series"][0]["count"] == 2

    obs.record_run("goal", ["ok", "blocked"], duration_ms=12.5)
    snapshot = json.loads(obs.export_json())
    assert snapshot["metrics"]["counters"]["runs_total"]["total"] == 1.0
    assert snapshot["metrics"]["counters"]["steps_total"]["total"] == 2.0
    assert snapshot["traces"][0]["name"] == "run_goal"


def test_observability_traced_decorator():
    obs = Observability()

    @obs.traced("add")
    def add(a, b):
        return a + b

    assert add(2, 3) == 5
    assert obs.tracer.traces()[0].name == "add"


# ---------------------------------------------------------------------------
# HTTP API (ephemeral port)
# ---------------------------------------------------------------------------

@pytest.fixture()
def api():
    server = make_server(host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield base, server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _request(base, method, path, payload=None, raw=None):
    data = raw
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, headers=headers,
                                 method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.headers.get_content_type(), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get_content_type(), exc.read()


def _get_json(base, path):
    status, content_type, body = _request(base, "GET", path)
    assert content_type == "application/json"
    return status, json.loads(body)


def test_api_health(api):
    base, _ = api
    status, payload = _get_json(base, "/health")
    assert status == 200
    assert payload["status"] == "ok"
    assert payload["service"] == "ai-agent-orchestrator"
    assert payload["uptime_s"] >= 0


def test_api_dashboard_html(api):
    base, _ = api
    status, content_type, body = _request(base, "GET", "/")
    assert status == 200
    assert content_type == "text/html"
    html = body.decode()
    assert "AI Agent Orchestrator" in html
    assert "/metrics" in html and "/traces" in html and "/run" in html


def test_api_run_goal_then_metrics_and_traces(api):
    base, server = api
    status, content_type, body = _request(
        base, "POST", "/run", payload={"goal": "open notes then summarise"})
    assert status == 200 and content_type == "application/json"
    result = json.loads(body)
    assert result["goal"] == "open notes then summarise"
    assert result["ok"] is True
    assert result["statuses"] == ["ok", "ok"]
    assert [r["action"] for r in result["results"]] == ["open notes", "summarise"]
    assert all(r["detail"] for r in result["results"])
    assert result["duration_ms"] >= 0
    trace_id = result["trace_id"]

    # The run is visible as a trace, by list and by id.
    status, payload = _get_json(base, "/traces")
    assert status == 200 and payload["count"] == 1
    trace = payload["traces"][0]
    assert trace["trace_id"] == trace_id
    assert trace["name"] == "run_goal" and trace["status"] == "ok"
    assert trace["spans"][0]["attributes"]["goal"] == "open notes then summarise"
    step_events = [e for e in trace["spans"][0]["events"] if e["name"] == "step"]
    assert [e["attributes"]["status"] for e in step_events] == ["ok", "ok"]

    status, single = _get_json(base, f"/traces/{trace_id}")
    assert status == 200 and single["trace_id"] == trace_id
    status, missing = _get_json(base, "/traces/does-not-exist")
    assert status == 404 and "error" in missing

    # Metrics reflect the run and the HTTP traffic so far.
    status, metrics = _get_json(base, "/metrics")
    assert status == 200
    assert metrics["counters"]["runs_total"]["total"] == 1.0
    assert metrics["counters"]["steps_total"]["total"] == 2.0
    assert metrics["counters"]["http_requests_total"]["total"] >= 4
    run_hist = metrics["histograms"]["run_duration_ms"]["series"][0]
    assert run_hist["count"] == 1
    assert run_hist["percentiles"]["p50"] is not None
    assert "http_request_duration_ms" in metrics["histograms"]
    # Server-side state is the same state the API reports.
    assert server.state.observability.tracer.get_trace(trace_id) is not None


def test_api_run_blocked_goal(api):
    base, _ = api
    status, _, body = _request(base, "POST", "/run",
                               payload={"goal": "rm -rf /"})
    assert status == 200
    result = json.loads(body)
    assert result["ok"] is False
    assert result["statuses"] == ["blocked"]


@pytest.mark.parametrize("payload,raw", [
    ({"goal": ""}, None),
    ({"goal": "   "}, None),
    ({"goal": 42}, None),
    ({}, None),
    (None, b"not json"),
    (None, b"[1, 2]"),
    (None, b""),
])
def test_api_run_rejects_bad_bodies(api, payload, raw):
    base, _ = api
    status, content_type, body = _request(base, "POST", "/run",
                                          payload=payload, raw=raw)
    assert status == 400
    assert content_type == "application/json"
    assert "error" in json.loads(body)


def test_api_unknown_routes_and_wrong_methods(api):
    base, _ = api
    assert _get_json(base, "/nope")[0] == 404
    assert _get_json(base, "/run")[0] == 405
    status, _, body = _request(base, "POST", "/health", payload={})
    assert status == 405 and "error" in json.loads(body)
    status, _, _ = _request(base, "POST", "/nope", payload={})
    assert status == 404
    assert _get_json(base, "/traces?limit=abc")[0] == 400
    status, payload = _get_json(base, "/traces?limit=5")
    assert status == 200 and payload["count"] == 0

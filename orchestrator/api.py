"""HTTP JSON API and dashboard, standard library only.

Built on ``http.server.ThreadingHTTPServer`` -- no web framework, no
extra dependencies. Routes:

===========  ==========================================================
``GET /``          Dashboard (HTML): health, metrics, recent traces,
                   and a form to run a goal.
``GET /health``    ``{"status": "ok", ...}`` liveness probe.
``GET /metrics``   Counters + histograms (with latency percentiles)
                   from :mod:`orchestrator.observability`.
``GET /traces``    Recent traces, newest first (``?limit=N``).
``GET /traces/<id>``  One trace by id.
``POST /run``      ``{"goal": "..."}`` -> run it through the agent
                   runtime and return per-step results plus the
                   ``trace_id`` of the recorded span tree.
===========  ==========================================================

Every request is counted (``http_requests_total`` by method/path/status)
and timed (``http_request_duration_ms``); ``POST /run`` additionally
records run/step metrics and a span per run with one event per step.

Usage::

    python -m orchestrator.api --host 127.0.0.1 --port 8000
    # or, from code:
    from orchestrator.api import make_server
    server = make_server(port=0)          # 0 = ephemeral port
    server.serve_forever()

The runtime is shared across requests and guarded by a lock, so runs
are serialised even though the server is threaded. Pass your own
``runtime=`` / ``observability=`` to ``make_server`` to share state
with the rest of an application (and to keep tests isolated).
"""
import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .agent import make_runtime
from .observability import Observability

__all__ = ["make_server", "serve", "main", "DASHBOARD_HTML", "MAX_BODY_BYTES"]

#: Refuse request bodies larger than this (a goal is a short string).
MAX_BODY_BYTES = 64 * 1024

SERVICE = "ai-agent-orchestrator"
VERSION = "0.2.0"


class _State:
    """Shared server state: runtime, observability and the run lock."""

    def __init__(self, runtime=None, observability=None):
        self.runtime = runtime if runtime is not None else make_runtime()
        self.observability = observability or Observability()
        self.started_at = time.time()
        self.run_lock = threading.Lock()

    def run_goal(self, goal):
        """Run one goal under a span; return the JSON-ready payload."""
        obs = self.observability
        started_ns = time.perf_counter_ns()
        with self.run_lock:
            with obs.span("run_goal", attributes={"goal": goal}) as span:
                report = self.runtime.run_goal(goal)
                for result in report.results:
                    span.add_event(
                        "step", action=result.step.action,
                        status=result.status, tool=result.tool,
                        agent=result.agent,
                    )
                span.set_attribute("statuses", report.statuses)
                span.set_attribute("ok", report.ok)
                trace_id = span.trace_id
        duration_ms = (time.perf_counter_ns() - started_ns) / 1e6
        obs.record_run(goal, report.statuses, duration_ms)
        return {
            "goal": goal,
            "ok": report.ok,
            "statuses": report.statuses,
            "results": [
                {
                    "action": result.step.action,
                    "status": result.status,
                    "detail": result.detail,
                    "tool": result.tool,
                    "agent": result.agent,
                }
                for result in report.results
            ],
            "trace_id": trace_id,
            "duration_ms": round(duration_ms, 3),
        }


class _Handler(BaseHTTPRequestHandler):
    server_version = f"{SERVICE}/{VERSION}"
    # Set by make_server via a subclass; defaults keep the class usable.
    state = None

    # -- plumbing --
    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        if getattr(self.server, "verbose", False):
            super().log_message(format, *args)

    def _send(self, status, body, content_type):
        payload = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)
        return status

    def _send_json(self, status, obj):
        return self._send(status, json.dumps(obj), "application/json")

    def _error(self, status, message):
        return self._send_json(status, {"error": message})

    def _dispatch(self, handler):
        """Run a route handler, recording request metrics either way."""
        started_ns = time.perf_counter_ns()
        path = urlparse(self.path).path
        status = 500
        try:
            status = handler(path)
        except (BrokenPipeError, ConnectionResetError):
            status = 499  # client went away; nothing useful left to send
        except Exception as exc:  # never leak a stack trace to clients
            try:
                status = self._error(500, f"internal error: {type(exc).__name__}")
            except Exception:
                status = 500
        finally:
            metrics = self.state.observability.metrics
            # Normalise /traces/<id> so label cardinality stays bounded.
            label_path = "/traces/<id>" if path.startswith("/traces/") else path
            metrics.increment("http_requests_total", labels={
                "method": self.command, "path": label_path,
                "status": str(status),
            })
            metrics.observe("http_request_duration_ms",
                            (time.perf_counter_ns() - started_ns) / 1e6,
                            labels={"method": self.command, "path": label_path})
        return status

    # -- routes --
    def do_GET(self):
        self._dispatch(self._get)

    def do_HEAD(self):
        self._dispatch(self._get)

    def do_POST(self):
        self._dispatch(self._post)

    def _get(self, path):
        state = self.state
        if path == "/":
            return self._send(200, DASHBOARD_HTML,
                              "text/html; charset=utf-8")
        if path == "/health":
            return self._send_json(200, {
                "status": "ok",
                "service": SERVICE,
                "version": VERSION,
                "uptime_s": round(time.time() - state.started_at, 3),
            })
        if path == "/metrics":
            return self._send_json(200, state.observability.metrics.snapshot())
        if path == "/traces":
            query = parse_qs(urlparse(self.path).query)
            try:
                limit = int(query.get("limit", ["50"])[0])
            except ValueError:
                return self._error(400, "limit must be an integer")
            limit = max(1, min(limit, 500))
            traces = state.observability.tracer.traces(limit=limit)
            return self._send_json(200, {
                "traces": [trace.to_dict() for trace in traces],
                "count": len(traces),
            })
        if path.startswith("/traces/"):
            trace_id = path[len("/traces/"):]
            trace = state.observability.tracer.get_trace(trace_id)
            if trace is None:
                return self._error(404, f"no trace {trace_id!r}")
            return self._send_json(200, trace.to_dict())
        if path == "/run":
            return self._error(405, "use POST /run with {\"goal\": \"...\"}")
        return self._error(404, f"unknown route {path!r}")

    def _post(self, path):
        if path != "/run":
            if path in ("/", "/health", "/metrics", "/traces"):
                return self._error(405, f"{path} is read-only; use GET")
            return self._error(404, f"unknown route {path!r}")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._error(400, "invalid Content-Length")
        if length > MAX_BODY_BYTES:
            return self._error(413, f"body exceeds {MAX_BODY_BYTES} bytes")
        raw = self.rfile.read(length) if length > 0 else b""
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            return self._error(400, "request body must be valid JSON")
        if not isinstance(payload, dict):
            return self._error(400, "request body must be a JSON object")
        goal = payload.get("goal")
        if not isinstance(goal, str) or not goal.strip():
            return self._error(400, "\"goal\" must be a non-empty string")
        return self._send_json(200, self.state.run_goal(goal.strip()))


def make_server(host="127.0.0.1", port=8000, runtime=None,
                observability=None, verbose=False):
    """Create (but do not start) the API server.

    ``port=0`` picks an ephemeral port -- read the real one from
    ``server.server_address[1]``. The returned server exposes
    ``.state`` (with ``.runtime`` and ``.observability``) for tests
    and embedding.
    """
    state = _State(runtime=runtime, observability=observability)
    handler = type("_BoundHandler", (_Handler,), {"state": state})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    server.verbose = verbose
    server.state = state
    return server


def serve(host="127.0.0.1", port=8000, verbose=False):  # pragma: no cover
    server = make_server(host=host, port=port, verbose=verbose)
    bound_host, bound_port = server.server_address[:2]
    print(f"{SERVICE} API on http://{bound_host}:{bound_port} "
          f"(dashboard /, health /health, metrics /metrics, "
          f"traces /traces, POST /run)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nshutting down")
    finally:
        server.server_close()


def main(argv=None):  # pragma: no cover - thin CLI wrapper
    parser = argparse.ArgumentParser(
        prog="orchestrator.api",
        description="Stdlib HTTP JSON API + dashboard for the orchestrator.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--verbose", action="store_true",
                        help="log requests to stderr")
    args = parser.parse_args(argv)
    serve(host=args.host, port=args.port, verbose=args.verbose)
    return 0


DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AI Agent Orchestrator</title>
<style>
  body { font-family: system-ui, sans-serif; margin: 2rem auto;
         max-width: 880px; padding: 0 1rem; line-height: 1.45; }
  h1 { font-size: 1.4rem; } h2 { font-size: 1.05rem; margin-top: 2rem; }
  .card { border: 1px solid #ccc; border-radius: 8px; padding: 1rem; }
  pre { background: #111; color: #eee; padding: 1rem; border-radius: 8px;
        overflow-x: auto; font-size: .82rem; max-height: 420px;
        overflow-y: auto; }
  input[type=text] { width: 70%; padding: .5rem; }
  button { padding: .5rem 1rem; cursor: pointer; }
  .ok { color: #137333; font-weight: 600; }
  nav a { margin-right: 1rem; }
</style>
</head>
<body>
<h1>AI Agent Orchestrator</h1>
<nav>
  <a href="/health">/health</a><a href="/metrics">/metrics</a>
  <a href="/traces">/traces</a>
</nav>
<p>Status: <span id="health" class="ok">checking&hellip;</span></p>

<div class="card">
  <h2>Run a goal</h2>
  <form id="run-form">
    <input type="text" id="goal" placeholder="open notes then summarise"
           autocomplete="off">
    <button type="submit">Run</button>
  </form>
  <pre id="run-output">Results will appear here.</pre>
</div>

<h2>Metrics</h2>
<pre id="metrics">loading&hellip;</pre>

<h2>Recent traces</h2>
<pre id="traces">loading&hellip;</pre>

<script>
const show = (id, value) =>
  document.getElementById(id).textContent =
    typeof value === "string" ? value : JSON.stringify(value, null, 2);

async function refresh() {
  try {
    const health = await (await fetch("/health")).json();
    show("health", health.status + " (uptime " + health.uptime_s + "s)");
    show("metrics", await (await fetch("/metrics")).json());
    show("traces", await (await fetch("/traces?limit=10")).json());
  } catch (err) { show("health", "unreachable: " + err); }
}

document.getElementById("run-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const goal = document.getElementById("goal").value.trim();
  if (!goal) return;
  show("run-output", "running...");
  const res = await fetch("/run", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({goal}),
  });
  show("run-output", await res.json());
  refresh();
});

refresh();
setInterval(refresh, 5000);
</script>
</body>
</html>
"""


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

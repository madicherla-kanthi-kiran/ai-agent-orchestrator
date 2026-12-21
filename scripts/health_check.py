#!/usr/bin/env python3
"""Health check: HTTP probe and/or local smoke command. Standard library only.

Usage:
    python scripts/health_check.py                  # default check below
    python scripts/health_check.py --url https://example.com/health
    HEALTH_URL=https://example.com/health python scripts/health_check.py

Exit code 0 = healthy, 1 = unhealthy. No secrets are read or printed.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_URL = "http://127.0.0.1:8000/health"  # "" means: run SMOKE_CMD instead
DEFAULT_EXPECT = ""    # substring required in the HTTP body ("" = none)
SMOKE_CMD = []        # local command proving the code runs
SMOKE_ENV = {}        # extra env for SMOKE_CMD (paths are repo-relative)
ROOT = Path(__file__).resolve().parents[1]


def check_http(url: str, expect: str, timeout: float) -> tuple[bool, str]:
    req = urllib.request.Request(url, headers={"User-Agent": "health-check/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(65536).decode("utf-8", errors="replace")
            status = resp.status
    except (urllib.error.URLError, OSError) as exc:
        return False, f"request failed: {exc}"
    if status != 200:
        return False, f"HTTP {status}"
    if expect and expect not in body:
        return False, f"body does not contain {expect!r}"
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        payload = None
    if isinstance(payload, dict) and "status" in payload:
        if str(payload["status"]).lower() not in {"ok", "ready", "healthy"}:
            return False, f"status field is {payload['status']!r}"
    return True, f"HTTP 200 from {url}"


def check_smoke() -> tuple[bool, str]:
    env = dict(os.environ)
    for key, value in SMOKE_ENV.items():
        env[key] = str(ROOT / value) if key == "PYTHONPATH" else value
    proc = subprocess.run(
        [sys.executable, *SMOKE_CMD], cwd=ROOT, env=env,
        capture_output=True, text=True, timeout=120,
    )
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-3:]
        return False, "smoke command failed: " + " | ".join(tail)
    return True, "smoke command passed: " + " ".join(SMOKE_CMD)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Health check (see module docstring).")
    parser.add_argument("--url", default=os.environ.get("HEALTH_URL", DEFAULT_URL),
                        help="URL to probe (default: %(default)s)")
    parser.add_argument("--expect", default=DEFAULT_EXPECT,
                        help="substring required in the response body")
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument("--retries", type=int, default=1,
                        help="attempts before failing (useful while a free host wakes)")
    parser.add_argument("--retry-delay", type=float, default=5.0)
    args = parser.parse_args(argv)

    ok, detail = False, "not run"
    for attempt in range(1, max(args.retries, 1) + 1):
        if args.url:
            ok, detail = check_http(args.url, args.expect, args.timeout)
        elif SMOKE_CMD:
            ok, detail = check_smoke()
        else:
            ok, detail = False, "no --url given and no smoke command configured"
        if ok:
            break
        if attempt < args.retries:
            time.sleep(args.retry_delay)
    print(("OK: " if ok else "UNHEALTHY: ") + detail)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

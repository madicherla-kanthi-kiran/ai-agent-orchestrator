"""Durable checkpoints for long agent runs.

A run that takes minutes should not lose its progress to a process
restart. ``CheckpointStore`` persists a JSON-serialisable snapshot of
run state (goal, completed steps, memory references, budget usage --
whatever the caller puts in ``state``) with three guarantees:

* **Atomic writes** -- data is written to a temporary file in the same
  directory and renamed over the target, so a crash mid-write leaves
  either the old checkpoint or the new one, never a torn file.
* **Integrity check** -- every checkpoint carries a SHA-256 checksum of
  its canonical payload; ``load`` refuses a file whose checksum does
  not match instead of silently resuming from corrupted state.
* **Versioned format** -- a ``version`` field lets future readers
  reject (loudly) a format they do not understand.

Standard library only, like the rest of the package. Checkpoints are
plain JSON on disk, so they can be inspected with any text editor --
no opaque pickle, and loading one never executes code.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

__all__ = ["Checkpoint", "CheckpointError", "CheckpointStore"]

FORMAT_VERSION = 1
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


class CheckpointError(Exception):
    """Raised for missing, corrupted or unsupported checkpoints."""


@dataclass(frozen=True)
class Checkpoint:
    run_id: str
    state: dict
    created_at: float
    version: int = FORMAT_VERSION

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "state": self.state,
            "created_at": self.created_at,
            "version": self.version,
        }


def _checksum(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class CheckpointStore:
    """One JSON file per run id inside a directory."""

    def __init__(self, directory: str | Path):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def _path(self, run_id: str) -> Path:
        if not _SAFE_ID.match(run_id):
            # Reject path separators / traversal outright: a run id is
            # an identifier, never a path.
            raise CheckpointError(f"invalid run_id: {run_id!r}")
        return self.directory / f"{run_id}.json"

    def save(self, run_id: str, state: dict) -> Checkpoint:
        if not isinstance(state, dict):
            raise CheckpointError("state must be a dict")
        checkpoint = Checkpoint(run_id=run_id, state=state,
                                created_at=time.time())
        payload = checkpoint.to_dict()
        try:
            record = {"payload": payload, "checksum": _checksum(payload)}
            text = json.dumps(record, sort_keys=True)
        except (TypeError, ValueError) as exc:
            raise CheckpointError(f"state is not JSON-serialisable: {exc}") from exc
        target = self._path(run_id)
        fd, tmp_name = tempfile.mkstemp(dir=self.directory,
                                        prefix=".tmp-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, target)  # atomic on POSIX and Windows
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return checkpoint

    def load(self, run_id: str) -> Checkpoint:
        path = self._path(run_id)
        if not path.exists():
            raise CheckpointError(f"no checkpoint for run {run_id!r}")
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            payload = record["payload"]
            checksum = record["checksum"]
        except (ValueError, KeyError, TypeError) as exc:
            raise CheckpointError(f"checkpoint {run_id!r} is unreadable") from exc
        if _checksum(payload) != checksum:
            raise CheckpointError(
                f"checkpoint {run_id!r} failed its integrity check")
        if payload.get("version") != FORMAT_VERSION:
            raise CheckpointError(
                f"unsupported checkpoint version {payload.get('version')!r}")
        return Checkpoint(run_id=payload["run_id"], state=payload["state"],
                          created_at=payload["created_at"],
                          version=payload["version"])

    def exists(self, run_id: str) -> bool:
        return self._path(run_id).exists()

    def list_runs(self) -> list[str]:
        """Run ids with a checkpoint, oldest first."""
        files = [p for p in self.directory.glob("*.json")
                 if not p.name.startswith(".tmp-")]
        files.sort(key=lambda p: p.stat().st_mtime)
        return [p.stem for p in files]

    def delete(self, run_id: str) -> bool:
        path = self._path(run_id)
        if not path.exists():
            return False
        path.unlink()
        return True

    def prune(self, keep: int) -> int:
        """Keep only the newest ``keep`` checkpoints; return removed count."""
        if keep < 0:
            raise ValueError("keep must be >= 0")
        runs = self.list_runs()
        removed = 0
        for run_id in runs[: max(0, len(runs) - keep)]:
            if self.delete(run_id):
                removed += 1
        return removed

"""Tamper-evident audit log.

Every event is redacted, timestamped, sequenced and hash-chained:
each event's hash covers the previous event's hash plus its own
contents, so editing or deleting an earlier event breaks
``verify()``. Events can also be appended to a JSONL file as they
happen, which keeps a durable copy without a database.
"""
import hashlib
import json
import pathlib
import time

from .guardrails import redact_obj

_GENESIS = "0" * 64


def _hash_event(event):
    payload = {k: v for k, v in event.items() if k != "hash"}
    canonical = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256((event["prev_hash"] + canonical).encode()).hexdigest()


class AuditLog:
    def __init__(self, path=None, clock=time.time):
        self.path = pathlib.Path(path) if path else None
        self._clock = clock
        self.events = []
        if self.path and self.path.exists():
            for line in self.path.read_text().splitlines():
                if line.strip():
                    self.events.append(json.loads(line))

    def record(self, event, **fields):
        entry = {
            "seq": len(self.events),
            "ts": self._clock(),
            "event": event,
            **redact_obj(fields),
            "prev_hash": self.events[-1]["hash"] if self.events else _GENESIS,
        }
        entry["hash"] = _hash_event(entry)
        self.events.append(entry)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a") as handle:
                handle.write(json.dumps(entry, default=str) + "\n")
        return entry

    def verify(self):
        """True if the hash chain is intact from the first event."""
        prev = _GENESIS
        for index, entry in enumerate(self.events):
            if entry.get("seq") != index or entry.get("prev_hash") != prev:
                return False
            if _hash_event(entry) != entry.get("hash"):
                return False
            prev = entry["hash"]
        return True

    def filter(self, event=None):
        if event is None:
            return list(self.events)
        return [e for e in self.events if e["event"] == event]

    def to_json(self):
        return json.dumps(self.events, indent=2, default=str)

    def __len__(self):
        return len(self.events)

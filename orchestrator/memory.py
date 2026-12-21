"""Agent memory: in-memory, JSON-file and SQLite backends, one API.

Values are JSON-serialisable and are redacted (secrets / obvious
personal data) before storage, so memory never becomes a place where a
leaked key quietly persists. Entries can carry tags and an optional
TTL in seconds. Search is a plain substring/tag match — deliberately
simple and predictable; swap in embeddings behind the same API if a
project outgrows it.
"""
import json
import pathlib
import sqlite3
import time

from .guardrails import redact_obj


class InMemoryMemory:
    """Dict-backed memory. ``clock`` is injectable for tests."""

    def __init__(self, clock=time.time):
        self._clock = clock
        self._data = {}

    # -- hooks for persistent subclasses --
    def _persist(self):
        pass

    def put(self, key, value, tags=(), ttl_seconds=None):
        expires = self._clock() + ttl_seconds if ttl_seconds else None
        self._data[key] = {
            "value": redact_obj(value),
            "tags": list(tags),
            "ts": self._clock(),
            "expires": expires,
        }
        self._persist()

    def _live(self, key):
        entry = self._data.get(key)
        if entry is None:
            return None
        if entry["expires"] is not None and self._clock() >= entry["expires"]:
            del self._data[key]
            self._persist()
            return None
        return entry

    def get(self, key, default=None):
        entry = self._live(key)
        return entry["value"] if entry else default

    def delete(self, key):
        existed = self._data.pop(key, None) is not None
        if existed:
            self._persist()
        return existed

    def keys(self):
        return sorted(k for k in list(self._data) if self._live(k))

    def search(self, query="", tag=None):
        """Return ``{key: value}`` for entries matching text and/or tag."""
        query = query.lower()
        found = {}
        for key in self.keys():
            entry = self._data[key]
            if tag is not None and tag not in entry["tags"]:
                continue
            haystack = (key + " " + json.dumps(entry["value"], default=str)).lower()
            if query in haystack:
                found[key] = entry["value"]
        return found

    def clear(self):
        self._data.clear()
        self._persist()

    def __len__(self):
        return len(self.keys())


class JsonFileMemory(InMemoryMemory):
    """Memory persisted to a JSON file (atomic replace on each write)."""

    def __init__(self, path, clock=time.time):
        super().__init__(clock=clock)
        self.path = pathlib.Path(path)
        if self.path.exists():
            self._data = json.loads(self.path.read_text() or "{}")

    def _persist(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(self._data, indent=2))
        tmp.replace(self.path)


class SqliteMemory:
    """Memory persisted in SQLite (stdlib ``sqlite3``)."""

    def __init__(self, path=":memory:", clock=time.time):
        self._clock = clock
        self._conn = sqlite3.connect(str(path))
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS memory ("
            "key TEXT PRIMARY KEY, value TEXT, tags TEXT, ts REAL, expires REAL)"
        )
        self._conn.commit()

    def put(self, key, value, tags=(), ttl_seconds=None):
        expires = self._clock() + ttl_seconds if ttl_seconds else None
        self._conn.execute(
            "INSERT OR REPLACE INTO memory VALUES (?, ?, ?, ?, ?)",
            (key, json.dumps(redact_obj(value)), json.dumps(list(tags)),
             self._clock(), expires),
        )
        self._conn.commit()

    def _row(self, key):
        row = self._conn.execute(
            "SELECT value, tags, expires FROM memory WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return None
        if row[2] is not None and self._clock() >= row[2]:
            self.delete(key)
            return None
        return row

    def get(self, key, default=None):
        row = self._row(key)
        return json.loads(row[0]) if row else default

    def delete(self, key):
        cursor = self._conn.execute("DELETE FROM memory WHERE key = ?", (key,))
        self._conn.commit()
        return cursor.rowcount > 0

    def keys(self):
        rows = self._conn.execute("SELECT key FROM memory ORDER BY key").fetchall()
        return [k for (k,) in rows if self._row(k) is not None]

    def search(self, query="", tag=None):
        query = query.lower()
        found = {}
        for key in self.keys():
            value_json, tags_json, _ = self._row(key)
            if tag is not None and tag not in json.loads(tags_json):
                continue
            if query in (key + " " + value_json).lower():
                found[key] = json.loads(value_json)
        return found

    def clear(self):
        self._conn.execute("DELETE FROM memory")
        self._conn.commit()

    def __len__(self):
        return len(self.keys())

    def close(self):
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

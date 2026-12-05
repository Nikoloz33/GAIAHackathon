"""Tiny SQLite document store: (collection, id) -> JSON. Each service owns its own DB file.

Good enough for demo scale; every write is serialised by one lock so read-modify-write
helpers (`update`) are atomic within a process.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Callable, Iterator

from common import clock


class DocStore:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA journal_mode=WAL") if self.path != ":memory:" else None
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS docs (coll TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL,"
            " seq INTEGER NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY (coll, id))"
        )
        self._lock = threading.RLock()
        row = self._conn.execute("SELECT COALESCE(MAX(seq), 0) FROM docs").fetchone()
        self._seq = row[0]

    @property
    def lock(self) -> threading.RLock:
        return self._lock

    def put(self, coll: str, id: str, data: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._seq += 1
            self._conn.execute(
                "INSERT INTO docs (coll, id, data, seq, updated_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(coll, id) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at",
                (coll, id, json.dumps(data, ensure_ascii=False), self._seq, clock.iso()),
            )
        return data

    def get(self, coll: str, id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT data FROM docs WHERE coll=? AND id=?", (coll, id)).fetchone()
        return json.loads(row[0]) if row else None

    def delete(self, coll: str, id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM docs WHERE coll=? AND id=?", (coll, id))

    def list(self, coll: str, where: Callable[[dict[str, Any]], bool] | None = None) -> list[dict[str, Any]]:
        """Insertion order (seq)."""
        with self._lock:
            rows = self._conn.execute("SELECT data FROM docs WHERE coll=? ORDER BY seq", (coll,)).fetchall()
        docs = (json.loads(r[0]) for r in rows)
        return [d for d in docs if where is None or where(d)]

    def update(self, coll: str, id: str, fn: Callable[[dict[str, Any]], dict[str, Any] | None]) -> dict[str, Any] | None:
        """Atomic read-modify-write. fn may mutate and return the doc (or None to skip writing)."""
        with self._lock:
            doc = self.get(coll, id)
            if doc is None:
                return None
            new = fn(doc)
            if new is None:
                return doc
            return self.put(coll, id, new)

    def clear(self, *colls: str) -> None:
        with self._lock:
            if colls:
                self._conn.executemany("DELETE FROM docs WHERE coll=?", [(c,) for c in colls])
            else:
                self._conn.execute("DELETE FROM docs")

    def iter_colls(self) -> Iterator[str]:
        with self._lock:
            for (c,) in self._conn.execute("SELECT DISTINCT coll FROM docs").fetchall():
                yield c

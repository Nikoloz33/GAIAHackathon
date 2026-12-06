"""Append-only, hash-chained audit log. hash_n = sha256(prev_hash || canonical(event_n without hash))."""
from __future__ import annotations

import asyncio
from typing import Any, Callable

from common import clock
from common.crypto import hash_obj, sha256_hex
from common.db import DocStore
from common.masking import mask
from common.firewall_privacy import project

COLL = "audit"
GENESIS = "0" * 64


class AuditLog:
    def __init__(self, store: DocStore):
        self.store = store
        self.listeners: list[Callable[[dict], None]] = []

    def _last(self) -> dict[str, Any] | None:
        docs = self.store.list(COLL)
        return docs[-1] if docs else None

    def append(self, actor: str, type: str, payload: dict[str, Any] | None = None, *, org_id: str | None = None,
               request_id: str | None = None) -> dict[str, Any]:
        with self.store.lock:
            last = self._last()
            seq = (last["seq"] + 1) if last else 1
            prev = last["hash"] if last else GENESIS
            ev = {"seq": seq, "ts": clock.iso(), "actor": actor, "type": type, "org_id": org_id, "request_id": request_id,
                  "payload": mask(project(payload or {})), "prev_hash": prev}
            ev["hash"] = sha256_hex(prev + hash_obj(ev))
            self.store.put(COLL, f"{seq:09d}", ev)
        for fn in list(self.listeners):
            try:
                fn(ev)
            except Exception:
                pass
        return ev

    def list(self, after_seq: int = 0, org_id: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        docs = self.store.list(COLL, lambda e: e["seq"] > after_seq and (org_id is None or e.get("org_id") in (org_id, None)))
        return docs[-limit:]

    def verify(self) -> dict[str, Any]:
        prev = GENESIS
        docs = self.store.list(COLL)
        for ev in docs:
            body = {k: v for k, v in ev.items() if k != "hash"}
            if ev["prev_hash"] != prev or sha256_hex(prev + hash_obj(body)) != ev["hash"]:
                return {"ok": False, "broken_at_seq": ev["seq"], "count": len(docs)}
            prev = ev["hash"]
        return {"ok": True, "count": len(docs), "head": prev}

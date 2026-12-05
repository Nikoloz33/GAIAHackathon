"""Budget ledger: RESERVE / RELEASE / CAPTURE / REFUND entries per request, per period (Asia/Tbilisi).

Entry ids are deterministic so every write is idempotent (a replayed event can't double count).
available = budget - (captured - refunded) - (reserved - released)
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from common import clock
from common.db import DocStore

COLL = "ledger"


def period_key(period: str, dt: datetime | None = None, tz: str = "Asia/Tbilisi") -> str:
    d = (dt or clock.now()).astimezone(clock.TBILISI if tz == "Asia/Tbilisi" else None)
    if period == "day":
        return d.strftime("%Y-%m-%d")
    if period == "week":
        y, w, _ = d.isocalendar()
        return f"{y}-W{w:02d}"
    return d.strftime("%Y-%m")


class Ledger:
    def __init__(self, store: DocStore):
        self.store = store

    def _write(self, entry_id: str, req: dict[str, Any], kind: str, amount: int) -> None:
        if self.store.get(COLL, entry_id):
            return
        self.store.put(COLL, entry_id, {
            "entry_id": entry_id, "kind": kind, "amount": int(amount), "request_id": req["request_id"],
            "org_id": req["org_id"], "member_id": req["member_id"], "policy_id": req["policy_id"],
            "merchant_id": req["merchant_id"], "period": req["period"], "at": clock.iso(),
        })

    def reserve(self, req: dict[str, Any]) -> None:
        self._write(f"{req['request_id']}:RESERVE", req, "RESERVE", req["total"])

    def release(self, req: dict[str, Any]) -> None:
        if self.store.get(COLL, f"{req['request_id']}:RESERVE"):
            self._write(f"{req['request_id']}:RELEASE", req, "RELEASE", req["total"])

    def capture(self, req: dict[str, Any], amount: int) -> None:
        self.release(req)
        self._write(f"{req['request_id']}:CAPTURE", req, "CAPTURE", amount)

    def refund(self, req: dict[str, Any], event_id: str, amount: int) -> None:
        if amount > 0:
            self._write(f"{req['request_id']}:REFUND:{event_id}", req, "REFUND", amount)

    def entries(self, **flt: Any) -> list[dict[str, Any]]:
        return self.store.list(COLL, lambda e: all(e.get(k) == v for k, v in flt.items() if v is not None))

    def usage(self, **flt: Any) -> dict[str, int]:
        sums = {"RESERVE": 0, "RELEASE": 0, "CAPTURE": 0, "REFUND": 0}
        for e in self.entries(**flt):
            sums[e["kind"]] += e["amount"]
        spent = sums["CAPTURE"] - sums["REFUND"]
        reserved = sums["RESERVE"] - sums["RELEASE"]
        return {"spent": spent, "reserved": reserved, "used": spent + reserved, "captured": sums["CAPTURE"], "refunded": sums["REFUND"]}

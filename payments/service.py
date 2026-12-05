"""Payments orchestration over interchangeable rails (tPay mock, Flitt sandbox).

Rules (from Ojakhi's payments service, applied to both rails):
- Persist first: the payment record exists before anything is sent to a provider.
- A dispatch whose outcome is unclear is UNKNOWN and is resolved by status queries only. A money-moving request is
  resent only on a rail where the provider de-duplicates (mock tPay, by merchantPaymentId).
- Callbacks are never trusted: they only trigger a status query (the verification step).
- Refunds record the provider's cumulative refunded amount before dispatch; they count as done only when a later
  status query shows the increase.
- Card references (tPay recId, Flitt rectoken) live only here. Merchants, control and the agent never see them.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from common import clock
from common.db import DocStore
from common.ids import new_id

from .rails.base import OPEN_STATUSES, Rail, RailDeclined, RailRejected, RailUnknown

log = logging.getLogger("payments")

FLITT_SHARED_SHOP = "*"  # every demo shop settles to the one Flitt test merchant (disclosed), so a rectoken is per org
Notify = Callable[[str, str], Awaitable[None]]  # (shop, payment_id)


class PaymentsError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class PaymentsService:
    def __init__(self, store: DocStore, rails: dict[str, Rail], *, default_rail: str = "tbc_mock",
                 notify: Notify | None = None):
        if default_rail not in rails:
            raise ValueError(f"default rail {default_rail!r} is not configured")
        self.store, self.rails, self.default_rail = store, rails, default_rail
        self.notify = notify
        self._locks: dict[str, asyncio.Lock] = {}
        self.fault_timeout_next = False  # DEMO: the next dispatch "times out" after reaching the provider

    # ---------------- configuration: rail per org, card vault ----------------
    def set_org_rail(self, org_id: str, rail: str) -> None:
        if rail not in self.rails:
            raise PaymentsError(f"unknown rail {rail}")
        self.store.put("org_rails", org_id, {"org_id": org_id, "rail": rail})

    def rail_for(self, org_id: str | None) -> str:
        doc = self.store.get("org_rails", org_id or "")
        return doc["rail"] if doc else self.default_rail

    @staticmethod
    def _card_key(rail: str, org_id: str, shop: str) -> str:
        return f"{rail}:{org_id}:{FLITT_SHARED_SHOP if rail == 'flitt_sandbox' else shop}"

    def save_card(self, org_id: str, shop: str, ref: str, card_mask: str | None = None, *, rail: str | None = None) -> dict:
        rail = rail or self.rail_for(org_id)
        doc = {"rail": rail, "org_id": org_id, "shop": shop if rail != "flitt_sandbox" else FLITT_SHARED_SHOP,
               "ref": ref, "card_mask": card_mask, "saved_at": clock.iso()}
        self.store.put("cards", self._card_key(rail, org_id, shop), doc)
        return self.card_view(doc)

    def remove_card(self, org_id: str, shop: str, *, rail: str | None = None) -> None:
        self.store.delete("cards", self._card_key(rail or self.rail_for(org_id), org_id, shop))

    def card(self, org_id: str, shop: str, rail: str | None = None) -> dict | None:
        return self.store.get("cards", self._card_key(rail or self.rail_for(org_id), org_id, shop))

    @staticmethod
    def card_view(doc: dict) -> dict:
        return {k: doc.get(k) for k in ("rail", "org_id", "shop", "card_mask", "saved_at")}  # never the ref

    def cards_for(self, org_id: str) -> list[dict]:
        return [self.card_view(c) for c in self.store.list("cards", lambda c: c["org_id"] == org_id)]

    # ---------------- payments ----------------
    def _lock(self, pid: str) -> asyncio.Lock:
        return self._locks.setdefault(pid, asyncio.Lock())

    def _rec(self, pid: str) -> dict[str, Any]:
        r = self.store.get("payments", pid)
        if not r:
            raise PaymentsError("unknown payment", 404)
        return r

    def _set(self, pid: str, **fields: Any) -> dict[str, Any]:
        return self.store.update("payments", pid, lambda d: {**d, **fields, "updated_at": clock.iso()})  # type: ignore[return-value]

    @staticmethod
    def view(r: dict[str, Any]) -> dict[str, Any]:
        keys = ("payment_id", "rail", "provider_ref", "shop", "org_id", "order_id", "mode", "status", "amount_tetri", "confirmed_tetri",
                "returned_tetri", "result_code", "approval_url", "card_mask", "reason", "verified_at", "created_at", "updated_at")
        return {k: r.get(k) for k in keys}

    def list_payments(self, limit: int = 100) -> list[dict]:
        return [self.view(r) for r in self.store.list("payments")][-limit:]

    async def create(self, *, shop: str, org_id: str, order_id: str, amount_tetri: int, shipping_tetri: int = 0,
                     description: str = "", preauth: bool = True, scenario: str | None = None) -> dict[str, Any]:
        if amount_tetri <= 0:
            raise PaymentsError("amount must be positive")
        existing = self.store.list("payments", lambda r: r["shop"] == shop and r["order_id"] == order_id)
        if existing:
            return self.view(existing[0])  # idempotent per order
        rail_name = self.rail_for(org_id)
        rail = self.rails[rail_name]
        card = self.card(org_id, shop, rail_name)
        pid = new_id("pay")
        rec = {"payment_id": pid, "rail": rail_name, "shop": shop, "org_id": org_id, "order_id": order_id,
               "amount_tetri": int(amount_tetri), "shipping_tetri": int(shipping_tetri), "description": description[:120],
               "preauth": preauth, "mode": "saved_card" if card else "hosted", "status": "PROCESSING", "provider_ref": None,
               "captured": False, "confirmed_tetri": 0, "returned_tetri": 0, "result_code": None, "approval_url": None,
               "card_mask": card.get("card_mask") if card else None, "refunds": [], "reason": None,
               "created_at": clock.iso(), "updated_at": clock.iso(), "verified_at": None}
        self.store.put("payments", pid, rec)  # persist BEFORE dispatch
        async with self._lock(pid):
            await self._dispatch(rec, rail, card, scenario)
        return await self.refresh(pid)

    async def _dispatch(self, rec: dict, rail: Rail, card: dict | None, scenario: str | None) -> None:
        pid = rec["payment_id"]
        fault, self.fault_timeout_next = self.fault_timeout_next, False
        try:
            res = await rail.hold(rec, card, scenario)
            if fault:
                self._set(pid, provider_ref=res["provider_ref"], status="UNKNOWN", reason="injected_timeout_after_dispatch")
                return
            self._set(pid, provider_ref=res["provider_ref"], approval_url=res.get("approval_url"),
                      status="AWAITING_PAYER" if rec["mode"] == "hosted" else "PROCESSING")
        except RailDeclined as e:
            self._set(pid, status="FAILED", result_code=e.result_code, reason="declined")
        except RailRejected as e:  # e.g. production credentials refused: nothing was sent
            self._set(pid, status="FAILED", result_code="rejected", reason=str(e))
        except RailUnknown as e:
            self._set(pid, status="UNKNOWN", reason=str(e))

    async def refresh(self, pid: str, *, notify: bool = False) -> dict[str, Any]:
        """Verify the payment with the provider (status query) and apply what it says."""
        async with self._lock(pid):
            rec = self._rec(pid)
            before = rec["status"]
            rail = self.rails[rec["rail"]]
            if not rec.get("provider_ref"):
                if rec["status"] == "UNKNOWN" and rail.hold_resend_safe:
                    await self._dispatch(rec, rail, self.card(rec["org_id"], rec["shop"], rec["rail"]), None)
                    rec = self._rec(pid)
                if not rec.get("provider_ref"):
                    return self.view(rec)
            try:
                st = await rail.status(rec)
            except RailUnknown as e:
                if rec["status"] in OPEN_STATUSES:
                    self._set(pid, status="UNKNOWN" if rec["status"] != "AWAITING_PAYER" else "AWAITING_PAYER", reason=str(e))
                return self.view(self._rec(pid))
            fields: dict[str, Any] = {"status": st["status"], "verified_at": clock.iso(), "reason": None,
                                      "confirmed_tetri": st.get("confirmed_tetri") or rec.get("confirmed_tetri", 0),
                                      "returned_tetri": st.get("returned_tetri", rec.get("returned_tetri", 0))}
            if st.get("result_code"):
                fields["result_code"] = st["result_code"]
            if st.get("card_mask"):
                fields["card_mask"] = st["card_mask"]
            if st["status"] in ("PAID", "PARTIALLY_REFUNDED", "REFUNDED"):
                fields["captured"] = True
            refunds = rec.get("refunds", [])
            if refunds:
                for f in refunds:
                    if f["status"] == "PENDING" and fields["returned_tetri"] >= f["baseline"] + f["amount"]:
                        f["status"] = "REFUNDED"
                fields["refunds"] = refunds
            rec = self._set(pid, **fields)
        if notify and rec["status"] != before:
            await self._notify(rec)
        return self.view(rec)

    get = refresh

    async def _notify(self, rec: dict) -> None:
        if self.notify:
            try:
                await self.notify(rec["shop"], rec["payment_id"])
            except Exception as e:  # the merchant reconciles by itself too
                log.warning("notify %s about %s failed: %s", rec["shop"], rec["payment_id"], e)

    async def capture(self, pid: str) -> dict[str, Any]:
        async with self._lock(pid):
            rec = self._rec(pid)
            if rec["status"] == "PAID":
                return self.view(rec)
            if rec["status"] != "HELD":
                raise PaymentsError(f"cannot capture a payment in status {rec['status']}", 409)
            try:
                await self.rails[rec["rail"]].capture(rec)
            except RailRejected as e:
                raise PaymentsError(str(e), 409) from e
            except RailUnknown:
                pass  # status decides below
            self._set(pid, captured=True)
        return await self.refresh(pid)

    async def void(self, pid: str) -> dict[str, Any]:
        async with self._lock(pid):
            rec = self._rec(pid)
            if rec["status"] == "VOIDED":
                return self.view(rec)
            if rec["status"] != "HELD":
                raise PaymentsError(f"cannot void a payment in status {rec['status']}", 409)
            try:
                await self.rails[rec["rail"]].void(rec)
            except RailRejected as e:
                raise PaymentsError(str(e), 409) from e
            except RailUnknown:
                pass
        return await self.refresh(pid)

    async def refund(self, pid: str, amount_tetri: int) -> dict[str, Any]:
        await self.refresh(pid)  # fresh baseline: earlier reversals must not count as this refund
        async with self._lock(pid):
            rec = self._rec(pid)
            if rec["status"] not in ("PAID", "PARTIALLY_REFUNDED"):
                raise PaymentsError(f"cannot refund a payment in status {rec['status']}", 409)
            refunds = rec.get("refunds", [])
            if any(f["status"] == "PENDING" for f in refunds):
                raise PaymentsError("a refund for this payment is still being confirmed", 409)
            baseline = int(rec.get("returned_tetri") or 0)
            remaining = int(rec.get("confirmed_tetri") or rec["amount_tetri"]) - baseline
            if amount_tetri <= 0 or amount_tetri > remaining:
                raise PaymentsError("refund exceeds the remaining paid amount", 409)
            refund = {"refund_id": new_id("rf"), "amount": int(amount_tetri), "baseline": baseline, "status": "PENDING",
                      "at": clock.iso()}
            self._set(pid, refunds=refunds + [refund])  # persisted BEFORE dispatch; never resent
            try:
                await self.rails[rec["rail"]].refund(rec, amount_tetri)
            except RailRejected as e:
                self._set(pid, refunds=refunds + [{**refund, "status": "FAILED", "reason": str(e)}])
                raise PaymentsError(str(e), 409) from e
            except RailUnknown:
                pass  # stays PENDING; a later status query confirms or not
        out = await self.refresh(pid)
        out["refund"] = next(f for f in self._rec(pid)["refunds"] if f["refund_id"] == refund["refund_id"])
        return out

    # ---------------- provider callbacks (never trusted) ----------------
    async def handle_tbc_callback(self, shop: str, body: Any) -> None:
        pay_id = body.get("PaymentId") if isinstance(body, dict) else None
        if not pay_id:
            return
        recs = self.store.list("payments", lambda r: r["rail"] == "tbc_mock" and r["shop"] == shop and r.get("provider_ref") == pay_id)
        if not recs:
            log.info("tPay callback for unknown payment %s ignored", pay_id)
            return
        await self.refresh(recs[0]["payment_id"], notify=True)

    async def handle_flitt_callback(self, data: dict[str, Any]) -> str:
        """Stored first, signature-checked, then only a status query changes anything."""
        self.store.put("inbox", new_id("in"), {"rail": "flitt_sandbox", "data": data, "at": clock.iso()})
        rail = self.rails.get("flitt_sandbox")
        if rail is None or not rail.verify_callback(data):  # type: ignore[attr-defined]
            return "bad_signature"
        oid = data.get("order_id")
        if isinstance(oid, str) and self.store.get("payments", oid):
            await self.refresh(oid, notify=True)
            return "status_checked"
        if isinstance(oid, str) and self.store.get("enrollments", oid):
            await self.refresh_enrollment(oid)
            return "status_checked"
        return "unmatched_order"

    # ---------------- Flitt card enrollment (saved card for AUTO purchases) ----------------
    async def enroll(self, org_id: str) -> dict[str, Any]:
        rail = self.rails.get("flitt_sandbox")
        if rail is None:
            raise PaymentsError("Flitt rail is not configured", 409)
        eid = new_id("enr")
        doc = {"enrollment_id": eid, "org_id": org_id, "status": "PENDING", "checkout_url": None, "created_at": clock.iso()}
        self.store.put("enrollments", eid, doc)
        try:
            doc["checkout_url"] = await rail.verification_checkout(eid)  # type: ignore[attr-defined]
        except (RailRejected, RailUnknown) as e:
            doc.update(status="FAILED", reason=str(e))
        self.store.put("enrollments", eid, doc)
        return doc

    async def refresh_enrollment(self, eid: str) -> dict[str, Any]:
        doc = self.store.get("enrollments", eid)
        if not doc or doc["status"] != "PENDING":
            return doc or {}
        try:
            st = await self.rails["flitt_sandbox"].enrollment_status(eid)  # type: ignore[attr-defined]
        except RailUnknown:
            return doc
        if st["status"] == "ACTIVE":
            self.save_card(doc["org_id"], FLITT_SHARED_SHOP, st["rectoken"], st.get("card_mask"), rail="flitt_sandbox")
            doc.update(status="ACTIVE", card_mask=st.get("card_mask"))
        elif st["status"] == "FAILED":
            doc["status"] = "FAILED"
        self.store.put("enrollments", eid, doc)
        return doc

    # ---------------- reconciler ----------------
    async def reconcile(self) -> None:
        for r in self.store.list("payments", lambda r: r["status"] in OPEN_STATUSES
                                 or any(f["status"] == "PENDING" for f in r.get("refunds", []))):
            try:
                await self.refresh(r["payment_id"], notify=True)
            except Exception as e:
                log.warning("reconcile %s: %s", r["payment_id"], e)
        for e in self.store.list("enrollments", lambda e: e["status"] == "PENDING"):
            await self.refresh_enrollment(e["enrollment_id"])

    def reset(self) -> None:
        self.store.clear("payments", "inbox", "enrollments", "cards", "org_rails")
        self._locks.clear()
        self.fault_timeout_next = False

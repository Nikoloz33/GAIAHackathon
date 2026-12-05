"""Merchant service (one instance per shop): catalog, merchant-signed carts, orders, payments, returns.

Simulated merchant backend (CLAUDE.md §7.10). Trust rules:
- a cart is only charged with a Control-signed payment mandate bound to its hash (hard rule 4);
- the merchant never talks to a bank: the payments service owns the rails (tPay mock, Flitt sandbox) and the
  sponsor's saved cards; a payment notification is never trusted, every one triggers a verified status query.
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import timedelta
from typing import Any, Protocol

from mcp.server.mcpserver.exceptions import ToolError

from common import clock
from common.crypto import Signer, hash_obj, verify_signature
from common.db import DocStore
from common.ids import new_id

from payments.service import PaymentsError

from .catalog import SHOPS, Catalog

log = logging.getLogger("merchants")
DEST_RE = re.compile(r"^dest_[a-z0-9_]{2,40}$")
CART_TTL = timedelta(hours=24)  # long enough to outlive an approval round; stock is re-checked at payment
MAX_QTY = 10
OPEN_PAYMENT = ("PAYMENT_PENDING", "AWAITING_PAYER")


class MerchantError(ToolError):
    """Business error returned to the caller (the agent sees the message; MCP is_error=True)."""


class ControlAPI(Protocol):
    async def get_mandate(self, mandate_id: str) -> dict | None: ...
    async def consume_mandate(self, mandate_id: str, merchant_id: str, cart_hash: str) -> tuple[bool, str] | bool: ...
    async def public_key(self) -> str: ...
    async def send_event(self, event: dict) -> None: ...


class PaymentsAPI(Protocol):
    """payments.service.PaymentsService in-process, payments.client.HttpPaymentsClient over HTTP."""
    async def create(self, **kw: Any) -> dict: ...
    async def get(self, payment_id: str) -> dict: ...
    async def capture(self, payment_id: str) -> dict: ...
    async def void(self, payment_id: str) -> dict: ...
    async def refund(self, payment_id: str, amount_tetri: int) -> dict: ...


class MerchantService:
    def __init__(self, shop: str, catalog: Catalog, store: DocStore, signer: Signer, payments: PaymentsAPI,
                 control: ControlAPI, *, public_base: str):
        self.shop = shop
        self.info = SHOPS.get(shop, {"name": shop, "name_ka": shop})
        self.catalog = catalog
        self.store = store
        self.signer = signer
        self.payments = payments
        self.control = control
        self.public_base = public_base.rstrip("/")
        self.payment_scenario: str | None = None  # MOCK tPay fault injection (demo/tests)
        self._locks: dict[str, asyncio.Lock] = {}

    # ---------------- catalog ----------------
    def search_products(self, query: str, category: str | None = None, max_price_tetri: int | None = None,
                        in_stock: bool = True) -> list[dict[str, Any]]:
        return self.catalog.search(query, category=category, max_price_tetri=max_price_tetri, in_stock=in_stock)

    def search_page(self, query: str, **filters: Any) -> dict[str, Any]:
        return self.catalog.search_page(query, **filters)

    def get_product(self, product_id: str) -> dict[str, Any]:
        p = self.catalog.get(product_id)
        if not p:
            raise MerchantError(f"product {product_id} not found at {self.shop}")
        return self.catalog.detail(p)

    # ---------------- carts ----------------
    def _price_items(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not items:
            raise MerchantError("cart must contain at least one item")
        priced = []
        for it in items:
            pid, qty = it.get("product_id"), int(it.get("qty", 1))
            p = self.catalog.get(pid)
            if not p:
                raise MerchantError(f"product {pid} not found at {self.shop}")
            if qty < 1 or qty > MAX_QTY:
                raise MerchantError(f"quantity must be between 1 and {MAX_QTY}")
            if p.get("stock", 0) < qty:
                raise MerchantError(f"only {p.get('stock', 0)} of {pid} in stock")
            line = {"product_id": pid, "title_ka": p["title_ka"], "category": p["category"], "qty": qty,
                    "unit_price_tetri": p["price_tetri"], "line_total_tetri": p["price_tetri"] * qty}
            if "med_group" in p:  # pharmacy classification travels inside the signed cart (control checks it)
                line["med_group"] = p["med_group"]
            priced.append(line)
        return priced

    def _sign_cart(self, cart_id: str, items: list[dict], destination_ref: str, created_at: str | None = None) -> dict[str, Any]:
        subtotal = sum(i["line_total_tetri"] for i in items)
        shipping = self.catalog.shipping_for(subtotal)
        now = clock.now()
        payload = {
            "cart_id": cart_id, "merchant_id": self.shop, "merchant_name": self.info["name"], "items": items,
            "subtotal_tetri": subtotal, "shipping_tetri": shipping, "total_tetri": subtotal + shipping, "currency": "GEL",
            "destination_ref": destination_ref, "created_at": created_at or clock.iso(now),
            "expires_at": clock.iso(now + CART_TTL),
        }
        return {"payload": payload, "hash": hash_obj(payload), "signature": self.signer.sign(payload)}

    def _cart_view(self, doc: dict[str, Any]) -> dict[str, Any]:
        p = doc["payload"]
        return {"cart_id": p["cart_id"], "merchant_id": p["merchant_id"], "items": p["items"], "subtotal": p["subtotal_tetri"],
                "shipping": p["shipping_tetri"], "total": p["total_tetri"], "currency": "GEL",
                "destination_ref": p["destination_ref"], "expires_at": p["expires_at"], "hash": doc["hash"], "status": doc["status"]}

    def create_checkout(self, items: list[dict[str, Any]], destination_ref: str) -> dict[str, Any]:
        if not isinstance(destination_ref, str) or not DEST_RE.match(destination_ref):
            raise MerchantError("destination_ref must be a locked destination id like 'dest_…' (free-text addresses are not accepted)")
        cart_id = new_id("cart")
        signed = self._sign_cart(cart_id, self._price_items(items), destination_ref)
        doc = {**signed, "status": "open", "shop": self.shop}
        self.store.put("carts", cart_id, doc)
        return self._cart_view(doc)

    def update_checkout(self, cart_id: str, changes: dict[str, Any] | None = None) -> dict[str, Any]:
        doc = self._cart(cart_id)
        if doc["status"] != "open":
            raise MerchantError("cart is no longer open")
        old = doc["payload"]
        items = (changes or {}).get("items") or [{"product_id": i["product_id"], "qty": i["qty"]} for i in old["items"]]
        signed = self._sign_cart(cart_id, self._price_items(items), old["destination_ref"], old["created_at"])
        new = {**doc, **signed}
        self.store.put("carts", cart_id, new)
        view = self._cart_view(new)
        old_prices = {i["product_id"]: i["unit_price_tetri"] for i in old["items"]}
        diffs = [{"product_id": i["product_id"], "old": old_prices[i["product_id"]], "new": i["unit_price_tetri"]}
                 for i in signed["payload"]["items"] if i["product_id"] in old_prices and old_prices[i["product_id"]] != i["unit_price_tetri"]]
        return view | {"price_changed": bool(diffs), "price_changes": diffs}

    def _cart(self, cart_id: str) -> dict[str, Any]:
        doc = self.store.get("carts", cart_id)
        if not doc or doc.get("shop") != self.shop:
            raise MerchantError(f"cart {cart_id} not found")
        return doc

    def signed_cart(self, cart_id: str) -> dict[str, Any]:
        doc = self._cart(cart_id)
        return {"payload": doc["payload"], "hash": doc["hash"], "signature": doc["signature"], "status": doc["status"],
                "public_key": self.signer.public_key_b64()}

    # ---------------- checkout ----------------
    async def complete_checkout(self, cart_id: str, payment_mandate_id: str) -> dict[str, Any]:
        doc = self._cart(cart_id)
        if doc["status"] != "open":
            raise MerchantError("cart already used")
        cart = doc["payload"]
        mandate = await self.control.get_mandate(payment_mandate_id)
        if not mandate:
            raise MerchantError("payment mandate not found")
        payload, sig = mandate.get("payload") or {}, mandate.get("signature") or {}
        if not verify_signature(payload, sig, await self.control.public_key()):
            raise MerchantError("invalid payment mandate signature")
        if clock.parse(payload["expires_at"]) <= clock.now():
            raise MerchantError("payment mandate expired")
        if clock.parse(cart["expires_at"]) <= clock.now():
            raise MerchantError("cart expired; create a new checkout")
        checks = {
            "merchant": payload.get("merchant_id") == self.shop,
            "cart": payload.get("cart_id") == cart_id,
            "cart hash": payload.get("cart_hash") == doc["hash"],
            "amount": payload.get("amount_tetri") == cart["total_tetri"] and payload.get("currency", "GEL") == "GEL",
            "destination": payload.get("destination_ref") == cart["destination_ref"],
        }
        bad = [k for k, ok in checks.items() if not ok]
        if bad:
            raise MerchantError(f"payment mandate does not match this cart ({', '.join(bad)})")
        res = await self.control.consume_mandate(payment_mandate_id, self.shop, doc["hash"])
        ok, why = res if isinstance(res, tuple) else (bool(res), "payment mandate already used")
        if not ok:  # control's final claim: single use, not paused, rules unchanged since approval
            raise MerchantError(f"payment refused by control: {why}")

        self.store.update("carts", cart_id, lambda d: {**d, "status": "used"})
        order_id = new_id("ord")
        order = {
            "order_id": order_id, "shop": self.shop, "cart_id": cart_id, "mandate_id": payment_mandate_id,
            "request_id": payload.get("request_id"), "org_id": payload.get("org_id"), "capture_mode": payload.get("capture_mode", "immediate"),
            "items": cart["items"], "total_tetri": cart["total_tetri"], "destination_ref": cart["destination_ref"],
            "status": "PAYMENT_PENDING", "pay_id": None, "rail": None, "approval_url": None, "result_code": None,
            "confirmed_tetri": 0, "returned_tetri": 0, "returns": [], "created_at": clock.iso(), "paid_at": None,
        }
        self._reserve_stock(cart["items"], -1)
        self.store.put("orders", order_id, order)

        try:
            r = await self.payments.create(shop=self.shop, org_id=order["org_id"], order_id=order_id, amount_tetri=cart["total_tetri"],
                                           shipping_tetri=cart["shipping_tetri"], description=f"{self.info['name']} {order_id}",
                                           preauth=True, scenario=self.payment_scenario)
            self._set(order_id, pay_id=r["payment_id"], rail=r.get("rail"), bank_ref=r.get("provider_ref"))
            if r["status"] == "AWAITING_PAYER":
                self._set(order_id, status="AWAITING_PAYER", approval_url=r.get("approval_url"))
                await self._emit(self.get_order(order_id), "AWAITING_PAYER")
        except Exception as e:  # payments unreachable: the order stays pending; reconcile verifies
            log.warning("payments unreachable for %s: %s", order_id, e)
        await self.refresh(order_id)
        o = self.get_order(order_id)
        return {"order_id": order_id, "status": o["status"], "approval_url": o["approval_url"], "total": o["total_tetri"],
                "result_code": o["result_code"]}

    # ---------------- orders ----------------
    def _order(self, order_id: str) -> dict[str, Any]:
        o = self.store.get("orders", order_id)
        if not o or o.get("shop") != self.shop:
            raise MerchantError(f"order {order_id} not found")
        return o

    def get_order(self, order_id: str) -> dict[str, Any]:
        return self._order(order_id)

    def _set(self, order_id: str, **fields: Any) -> dict[str, Any]:
        return self.store.update("orders", order_id, lambda d: {**d, **fields})  # type: ignore[return-value]

    def _lock(self, order_id: str) -> asyncio.Lock:
        return self._locks.setdefault(order_id, asyncio.Lock())

    def _reserve_stock(self, items: list[dict], sign: int) -> None:
        for i in items:
            p = self.catalog.get(i["product_id"])
            if p is not None:
                p["stock"] = p.get("stock", 0) + sign * i["qty"]

    async def handle_callback(self, body: dict[str, Any]) -> None:
        """Payment notification from the payments service: {"payment_id"} only, NOT trusted. We look up and verify."""
        pay_id = body.get("payment_id") if isinstance(body, dict) else None
        if not pay_id:
            return
        orders = self.store.list("orders", lambda o: o.get("shop") == self.shop and o.get("pay_id") == pay_id)
        if not orders:
            log.info("callback for unknown payment %s ignored", pay_id)
            return
        await self.refresh(orders[0]["order_id"])

    async def refresh(self, order_id: str) -> dict[str, Any]:
        async with self._lock(order_id):
            o = self._order(order_id)
            if not o.get("pay_id"):
                return o
            try:
                d = await self.payments.get(o["pay_id"])  # payment verification step (status query at the provider)
            except Exception as e:
                log.warning("verify %s failed: %s", o["pay_id"], e)
                return o
            o = await self._apply(o, d)
        if o["status"] == "HELD" and o["capture_mode"] == "immediate":
            await self.capture(order_id)
            o = self._order(order_id)
        return o

    async def _apply(self, o: dict[str, Any], d: dict[str, Any]) -> dict[str, Any]:
        """Apply a verified, rail-neutral payment status (see payments/rails/base.py)."""
        st, cur = d.get("status"), o["status"]
        fields: dict[str, Any] = {"bank_status": st, "verified_at": clock.iso()}
        if d.get("provider_ref"):
            fields["bank_ref"] = d["provider_ref"]
        event = None
        if st == "HELD" and cur in OPEN_PAYMENT:
            fields["status"], event = "HELD", "HELD"
        elif st == "PAID" and cur in (*OPEN_PAYMENT, "HELD"):
            fields.update(status="PAID", confirmed_tetri=int(d.get("confirmed_tetri") or o["total_tetri"]), paid_at=clock.iso())
            event = "CAPTURED"
        elif st in ("FAILED", "EXPIRED") and cur in OPEN_PAYMENT:
            fields.update(status="FAILED", result_code=d.get("result_code") or ("expired" if st == "EXPIRED" else "decline_general"))
            self._reserve_stock(o["items"], +1)
            event = "FAILED"
        elif st == "VOIDED" and cur in ("HELD", *OPEN_PAYMENT):
            fields.update(status="VOIDED", returned_tetri=int(d.get("returned_tetri") or 0))
            self._reserve_stock(o["items"], +1)
            event = "VOIDED"
        elif st in ("REFUNDED", "PARTIALLY_REFUNDED") and cur in ("PAID", "PARTIALLY_REFUNDED"):
            returned = int(d.get("returned_tetri") or 0)
            if returned != o.get("returned_tetri"):
                fields.update(status=st, returned_tetri=returned)
                event = st
        elif st == "AWAITING_PAYER" and cur == "PAYMENT_PENDING":
            fields.update(status="AWAITING_PAYER", approval_url=d.get("approval_url"))
            event = "AWAITING_PAYER"
        o = self._set(o["order_id"], **fields)
        if event:
            await self._emit(o, event)
        return o

    async def _emit(self, o: dict[str, Any], event: str) -> None:
        ev = {"event_id": new_id("mev"), "merchant_id": self.shop, "event": event, "order_id": o["order_id"],
              "request_id": o.get("request_id"), "mandate_id": o.get("mandate_id"), "org_id": o.get("org_id"),
              "pay_id": o.get("pay_id"), "bank_ref": o.get("bank_ref"), "rail": o.get("rail"), "total_tetri": o.get("total_tetri"), "confirmed_tetri": o.get("confirmed_tetri"),
              "returned_tetri": o.get("returned_tetri"), "result_code": o.get("result_code"),
              "approval_url": o.get("approval_url"), "at": clock.iso()}
        try:
            await self.control.send_event(ev)
        except Exception as e:  # control down: keep in outbox, reconcile retries
            log.warning("event %s to control failed (%s); queued", event, e)
            self.store.put("outbox", ev["event_id"], ev)

    async def capture(self, order_id: str) -> dict[str, Any]:
        """Complete the hold (veto window closed, or approval path). Called by Control or automatically."""
        async with self._lock(order_id):
            o = self._order(order_id)
            if o["status"] == "PAID":
                return o
            if o["status"] != "HELD":
                raise MerchantError(f"cannot capture order in status {o['status']}")
            try:
                d = await self.payments.capture(o["pay_id"])
            except PaymentsError as e:
                raise MerchantError(f"capture failed: {e}") from e
            o = await self._apply(o, d)
        return o

    async def void(self, order_id: str) -> dict[str, Any]:
        """Veto: cancel the hold. No money moved."""
        async with self._lock(order_id):
            o = self._order(order_id)
            if o["status"] == "VOIDED":
                return o
            if o["status"] != "HELD":
                raise MerchantError(f"cannot void order in status {o['status']}")
            try:
                d = await self.payments.void(o["pay_id"])
            except PaymentsError as e:
                raise MerchantError(f"void failed: {e}") from e
            o = await self._apply(o, d)
        return o

    async def reconcile(self) -> None:
        """Missing callbacks / restarts: GET-verify every order still in flight, flush the event outbox."""
        for o in self.store.list("orders", lambda o: o.get("shop") == self.shop and o["status"] in (*OPEN_PAYMENT, "HELD")):
            if o["status"] == "HELD" and o["capture_mode"] != "immediate":
                continue
            await self.refresh(o["order_id"])
        for ev in self.store.list("outbox", lambda e: e.get("merchant_id") == self.shop):
            try:
                await self.control.send_event(ev)
                self.store.delete("outbox", ev["event_id"])
            except Exception:
                break

    # ---------------- returns (direction 05) ----------------
    async def request_return(self, order_id: str, reason: str, items: list[dict[str, Any]] | None = None,
                             photos: list[str] | None = None) -> dict[str, Any]:
        async with self._lock(order_id):
            o = self._order(order_id)
            if o["status"] not in ("PAID", "PARTIALLY_REFUNDED"):
                raise MerchantError(f"order in status {o['status']} cannot be returned")
            days = int(self.catalog.rules.get("return_days", 14))
            if o.get("paid_at") and clock.now() > clock.parse(o["paid_at"]) + timedelta(days=days):
                raise MerchantError(f"the {days}-day return window has passed")
            non_ret = set(self.catalog.rules.get("non_returnable_categories", []))
            bought = {i["product_id"]: i for i in o["items"]}
            if items:
                amount = 0
                for it in items:
                    line = bought.get(it.get("product_id"))
                    if not line:
                        raise MerchantError(f"{it.get('product_id')} is not part of this order")
                    if line["category"] in non_ret:
                        raise MerchantError(f"{line['title_ka']} is not returnable")
                    amount += line["unit_price_tetri"] * min(int(it.get("qty", 1)), line["qty"])
            else:
                if any(i["category"] in non_ret for i in o["items"]):
                    raise MerchantError("this order contains items that are not returnable")
                amount = o["confirmed_tetri"] - o["returned_tetri"]
            amount = min(amount, o["confirmed_tetri"] - o["returned_tetri"])
            if amount <= 0:
                raise MerchantError("nothing left to refund")
            try:
                d = await self.payments.refund(o["pay_id"], amount)
            except PaymentsError as e:
                raise MerchantError(f"refund rejected: {e}") from e
            ret = {"return_id": new_id("ret"), "reason": reason, "items": items, "amount_tetri": amount,
                   "photos": len(photos or []), "at": clock.iso()}
            self._set(order_id, returns=o.get("returns", []) + [ret])
            o = await self._apply(self._order(order_id), d)
        return {"return_id": ret["return_id"], "status": o["status"], "refunded_tetri": amount, "total_refunded_tetri": o["returned_tetri"]}

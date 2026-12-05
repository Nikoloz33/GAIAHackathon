"""TBC tPay rail (mock_tbc in the demo; the real sandbox is a TBC_BASE_URL change).

Every agent purchase is a pre-authorisation (`preAuth: true`): a saved card (`recId`, initiator=merchant) when
the sponsor has one at this shop, otherwise a tPay checkout page the approver pays on.
"""
from __future__ import annotations

import asyncio
from typing import Any

import httpx

from .base import RailDeclined, RailRejected, RailUnknown
from .tpay_client import TpayAPIError, TpayClient, tetri


class TbcRail:
    name = "tbc_mock"
    # MOCK: the mock bank de-duplicates on (client, merchantPaymentId); TBC documents no idempotency key.
    hold_resend_safe = True

    def __init__(self, base_url: str, api_key: str, client_secret: str, *, callback_base: str, return_base: str,
                 http: httpx.AsyncClient | None = None, timeout: float = 5.0):
        self.base_url, self.api_key, self.client_secret = base_url, api_key, client_secret
        self.callback_base = callback_base.rstrip("/")
        self.return_base = return_base.rstrip("/")
        self.http = http
        self.timeout = timeout
        self._clients: dict[str, TpayClient] = {}

    def client(self, shop: str) -> TpayClient:
        """Each shop is its own tPay merchant (its own client_id); a recId belongs to the shop that saved it."""
        if shop not in self._clients:
            self._clients[shop] = TpayClient(self.base_url, self.api_key, f"mock-{shop}", self.client_secret,
                                             http=self.http, timeout=self.timeout)
        return self._clients[shop]

    async def hold(self, rec: dict[str, Any], card: dict[str, Any] | None, scenario: str | None = None) -> dict[str, Any]:
        c = self.client(rec["shop"])
        try:
            if card:
                r = await c.execute_saved_card(card["ref"], rec["amount_tetri"], merchant_payment_id=rec["order_id"],
                                               pre_auth=rec.get("preauth", True), scenario=scenario)
                return {"provider_ref": r["payId"], "approval_url": None}
            r = await c.create_payment(
                rec["amount_tetri"], merchant_payment_id=rec["order_id"], return_url=f"{self.return_base}/{rec['shop']}",
                callback_url=f"{self.callback_base}/{rec['shop']}", description=rec.get("description", "")[:30],
                pre_auth=rec.get("preauth", True), shipping_tetri=rec.get("shipping_tetri", 0), scenario=scenario)
            approval = next((l["uri"] for l in r.get("links", []) if l.get("rel") == "approval_url"), None)
            return {"provider_ref": r["payId"], "approval_url": approval}
        except TpayAPIError as e:
            raise RailDeclined(e.result_code or "decline_general", str(e)) from e
        except (httpx.TransportError, httpx.TimeoutException, asyncio.TimeoutError, RuntimeError) as e:
            raise RailUnknown(f"tPay unreachable: {type(e).__name__}") from e

    async def status(self, rec: dict[str, Any]) -> dict[str, Any]:
        try:
            d = await self.client(rec["shop"]).get_payment(rec["provider_ref"])
        except TpayAPIError as e:
            raise RailUnknown(str(e)) from e
        except (httpx.TransportError, httpx.TimeoutException, asyncio.TimeoutError, RuntimeError) as e:
            raise RailUnknown(f"tPay unreachable: {type(e).__name__}") from e
        st = d.get("status")
        out: dict[str, Any] = {"confirmed_tetri": tetri(d.get("confirmedAmount")), "returned_tetri": tetri(d.get("returnedAmount")),
                               "result_code": d.get("resultCode"), "card_mask": (d.get("recurringCard") or {}).get("cardMask")}
        if st == "WaitingConfirm":
            out["status"] = "HELD"
        elif st == "Succeeded":
            out["status"] = "PAID"
            out["confirmed_tetri"] = tetri(d.get("confirmedAmount") or d.get("amount"))
        elif st == "Failed":
            out.update(status="FAILED", result_code=d.get("resultCode") or "decline_general")
        elif st == "Expired":
            out.update(status="EXPIRED", result_code="expired")
        elif st == "Returned":
            # A cancelled hold (nothing was ever captured) is a void, not a refund.
            out["status"] = "VOIDED" if not rec.get("captured") and rec.get("status") in ("HELD", "PROCESSING", "UNKNOWN") else "REFUNDED"
        elif st == "PartialReturned":
            out["status"] = "PARTIALLY_REFUNDED"
        elif st == "Created" and rec.get("mode") == "hosted":
            out["status"] = "AWAITING_PAYER"
        else:  # Created, Processing, *Processing
            out["status"] = "PROCESSING"
        return out

    async def capture(self, rec: dict[str, Any]) -> None:
        try:
            await self.client(rec["shop"]).complete(rec["provider_ref"], rec["amount_tetri"])
        except TpayAPIError as e:
            raise RailRejected(f"capture failed: {e}") from e

    async def void(self, rec: dict[str, Any]) -> None:
        try:
            await self.client(rec["shop"]).cancel(rec["provider_ref"])
        except TpayAPIError as e:
            raise RailRejected(f"void failed: {e}") from e

    async def refund(self, rec: dict[str, Any], amount_tetri: int) -> None:
        try:
            await self.client(rec["shop"]).cancel(rec["provider_ref"], amount_tetri)
        except TpayAPIError as e:
            raise RailRejected(f"refund rejected by the bank: {e}") from e
        except (httpx.TransportError, httpx.TimeoutException, asyncio.TimeoutError) as e:
            raise RailUnknown(f"tPay unreachable: {type(e).__name__}") from e

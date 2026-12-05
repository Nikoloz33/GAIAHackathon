"""Flitt sandbox rail (REAL network calls to pay.flitt.com, sandbox only). Ported from Ojakhi (Pavle).

- Only the public test merchant 1549901 / secret "test" is accepted; anything else is refused before any call.
- Requests are signed (SHA-1 over "secret|v1|v2|..." of non-empty params sorted by key); every response that
  carries a signature is verified. /checkout/url returns an unsigned link only: accepted because it moves no
  money, and payment state is always confirmed by a signed /status call.
- Purchases are pre-authorisations (preauth=Y): approved means HELD until /capture; /reverse on a hold releases it.
- Money-moving calls are never retried automatically: a timeout is UNKNOWN and is resolved by /status only.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

import httpx

from .base import RailDeclined, RailRejected, RailUnknown

FLITT_API_BASE = "https://pay.flitt.com/api"
FLITT_SANDBOX_MERCHANT_ID = 1549901
FLITT_SANDBOX_SECRET = "test"
# Public Flitt test cards (any expiry, any CVV)
TEST_CARD_APPROVE = "4444555511116666"
TEST_CARD_DECLINE = "4444111155556666"


class SandboxRefused(RailRejected):
    """Credentials are not the public sandbox merchant: nothing is sent."""


def flitt_signature(secret: str, params: dict[str, Any]) -> str:
    vals = []
    for k in sorted(params):
        if k in ("signature", "response_signature_string"):
            continue
        v = params[k]
        if v is None:
            continue
        s = v if isinstance(v, str) else (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v))
        if s == "":
            continue
        vals.append(s)
    return hashlib.sha1("|".join([secret] + vals).encode("utf-8")).hexdigest()


def flitt_verify(secret: str, params: dict[str, Any]) -> bool:
    sig = params.get("signature")
    return isinstance(sig, str) and hmac.compare_digest(sig, flitt_signature(secret, params))


def integer(value: Any) -> int | None:
    if type(value) is int:
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return int(value)
    return None


class FlittClient:
    def __init__(self, merchant_id: int = FLITT_SANDBOX_MERCHANT_ID, secret: str = FLITT_SANDBOX_SECRET, *,
                 base_url: str = FLITT_API_BASE, http: httpx.AsyncClient | None = None, timeout: float = 15.0):
        self.merchant_id, self.secret, self.base_url = merchant_id, secret, base_url.rstrip("/")
        self.http = http
        self.timeout = timeout
        self.guard()

    def guard(self) -> None:
        if type(self.merchant_id) is not int or self.merchant_id != FLITT_SANDBOX_MERCHANT_ID or self.secret != FLITT_SANDBOX_SECRET:
            raise SandboxRefused("production_credentials_refused")

    async def request(self, path: str, params: dict[str, Any], *, signed: bool = True) -> dict[str, Any]:
        self.guard()
        params = {**params, "merchant_id": self.merchant_id}
        params["signature"] = flitt_signature(self.secret, params)
        try:
            if self.http is not None:
                r = await self.http.post(self.base_url + path, json={"request": params}, timeout=self.timeout)
            else:
                async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=False) as c:
                    r = await c.post(self.base_url + path, json={"request": params})
            r.raise_for_status()
            body = r.json()
        except (httpx.HTTPError, ValueError) as e:
            # Never include provider bodies, request parameters or rectokens in errors.
            raise RailUnknown("provider_response_unavailable") from e
        data = body.get("response") if isinstance(body, dict) else None
        if not isinstance(data, dict):
            raise RailUnknown("invalid_provider_response")
        if (signed or "signature" in data) and data.get("response_status") != "failure" and not flitt_verify(self.secret, data):
            raise RailUnknown("invalid_provider_signature")
        return data


class FlittRail:
    name = "flitt_sandbox"
    hold_resend_safe = False  # Flitt rejects a duplicate order_id (1013), but we never resend money-moving calls anyway

    def __init__(self, client: FlittClient, *, callback_url: str, return_url: str):
        self.client = client
        self.callback_url = callback_url
        self.return_url = return_url.rstrip("/")

    # ---- helpers ----
    def matches(self, data: dict[str, Any], rec: dict[str, Any], order_id: str | None = None) -> bool:
        """Status success needs the exact order identity and monetary binding."""
        return (data.get("response_status") == "success"
                and data.get("order_id") == (order_id or rec["provider_ref"])
                and integer(data.get("merchant_id")) == FLITT_SANDBOX_MERCHANT_ID
                and integer(data.get("amount")) == rec["amount_tetri"]
                and data.get("currency") == "GEL")

    def checkout_params(self, order_id: str, amount: int, desc: str, *, preauth: bool) -> dict[str, Any]:
        p = {"order_id": order_id, "amount": amount, "currency": "GEL", "order_desc": desc[:1024] or "Mandati sandbox order",
             "response_url": f"{self.return_url}?pid={order_id}", "server_callback_url": self.callback_url, "lifetime": 900}
        if preauth:
            p["preauth"] = "Y"
        return p

    # ---- rail interface ----
    async def hold(self, rec: dict[str, Any], card: dict[str, Any] | None, scenario: str | None = None) -> dict[str, Any]:
        order_id = rec["payment_id"]
        if card:
            params = {"order_id": order_id, "order_desc": rec.get("description") or "Mandati sandbox order",
                      "amount": rec["amount_tetri"], "currency": "GEL", "rectoken": card["ref"],
                      "server_callback_url": self.callback_url}
            if rec.get("preauth", True):
                params["preauth"] = "Y"
            data = await self.client.request("/recurring", params)
            if data.get("response_status") == "failure":
                raise RailDeclined(str(data.get("error_code") or "decline_general"), str(data.get("error_message", "")))
            if data.get("order_status") == "declined":
                raise RailDeclined(str(data.get("response_code") or "decline_general"))
            return {"provider_ref": order_id, "approval_url": None}
        data = await self.client.request("/checkout/url", self.checkout_params(
            order_id, rec["amount_tetri"], rec.get("description", ""), preauth=rec.get("preauth", True)), signed=False)
        url = data.get("checkout_url")
        if data.get("response_status") == "success" and isinstance(url, str) and url.startswith("https://"):
            return {"provider_ref": order_id, "approval_url": url}
        if data.get("response_status") == "failure":
            raise RailDeclined(str(data.get("error_code") or "checkout_rejected"), str(data.get("error_message", "")))
        raise RailUnknown("incomplete_provider_response")

    async def status(self, rec: dict[str, Any]) -> dict[str, Any]:
        data = await self.client.request("/status/order_id", {"order_id": rec["provider_ref"]})
        if not self.matches(data, rec):
            if (rec.get("mode") == "hosted" and data.get("response_status") == "failure"
                    and "not found" in str(data.get("error_message", data.get("response_description", ""))).lower()):
                # Flitt creates the hosted order only once the payer opens the link.
                return {"status": "AWAITING_PAYER", "confirmed_tetri": 0, "returned_tetri": 0, "result_code": None, "card_mask": None}
            raise RailUnknown("unverified_provider_status")
        os_ = data.get("order_status")
        amount = rec["amount_tetri"]
        reversal = integer(data.get("reversal_amount")) or 0
        captured = bool(rec.get("captured")) or data.get("capture_status") == "captured" or not rec.get("preauth", True)
        out: dict[str, Any] = {"confirmed_tetri": 0, "returned_tetri": reversal, "result_code": None,
                               "card_mask": data.get("masked_card")}
        if os_ in ("created", "processing"):
            out["status"] = "AWAITING_PAYER" if rec.get("mode") == "hosted" else "PROCESSING"
        elif os_ == "approved":
            if not captured:
                out["status"] = "VOIDED" if reversal >= amount else "HELD"
            else:
                confirmed = integer(data.get("capture_amount")) or integer(data.get("actual_amount")) or amount
                out["confirmed_tetri"] = confirmed
                out["status"] = "PAID" if reversal == 0 else ("REFUNDED" if reversal >= confirmed else "PARTIALLY_REFUNDED")
        elif os_ == "reversed":
            if captured:
                out.update(status="REFUNDED", confirmed_tetri=integer(data.get("capture_amount")) or amount)
            else:
                out["status"] = "VOIDED"
        elif os_ == "declined":
            out.update(status="FAILED", result_code=str(data.get("response_code") or "decline_general"))
        elif os_ == "expired":
            out.update(status="EXPIRED", result_code="expired")
        else:
            raise RailUnknown(f"unexpected order_status {os_!r}")
        return out

    async def capture(self, rec: dict[str, Any]) -> None:
        data = await self.client.request("/capture/order_id", {"order_id": rec["provider_ref"], "amount": rec["amount_tetri"],
                                                               "currency": "GEL"}, signed=False)
        if data.get("response_status") == "failure" or data.get("capture_status") not in (None, "captured", "created"):
            raise RailRejected(f"capture failed: {data.get('error_message') or data.get('capture_status')}")

    async def void(self, rec: dict[str, Any]) -> None:
        await self._reverse(rec, rec["amount_tetri"], "Mandati sandbox: hold released (veto)")

    async def refund(self, rec: dict[str, Any], amount_tetri: int) -> None:
        await self._reverse(rec, amount_tetri, "Mandati sandbox refund")

    async def _reverse(self, rec: dict[str, Any], amount: int, comment: str) -> None:
        data = await self.client.request("/reverse/order_id", {"order_id": rec["provider_ref"], "amount": amount,
                                                               "currency": "GEL", "comment": comment})
        if data.get("response_status") == "failure" or data.get("reverse_status") == "declined":
            raise RailRejected(f"reverse rejected: {data.get('error_message') or data.get('reverse_status')}")

    # ---- card enrollment (saved card = rectoken) ----
    async def verification_checkout(self, enrollment_id: str) -> str:
        """Hosted 1 GEL card verification that returns a rectoken; Flitt auto-reverses the verification amount."""
        params = self.checkout_params(enrollment_id, 100, "Mandati sandbox card verification", preauth=False)
        params.update(verification="Y", required_rectoken="Y")
        data = await self.client.request("/checkout/url", params, signed=False)
        url = data.get("checkout_url")
        if data.get("response_status") == "success" and isinstance(url, str) and url.startswith("https://"):
            return url
        raise RailRejected(str(data.get("error_message") or "checkout_rejected"))

    async def enrollment_status(self, enrollment_id: str) -> dict[str, Any]:
        data = await self.client.request("/status/order_id", {"order_id": enrollment_id})
        ok = (data.get("response_status") == "success" and data.get("order_id") == enrollment_id
              and integer(data.get("merchant_id")) == FLITT_SANDBOX_MERCHANT_ID and integer(data.get("amount")) == 100)
        token = data.get("rectoken")
        if ok and data.get("order_status") in ("approved", "reversed") and isinstance(token, str) and token:
            return {"status": "ACTIVE", "rectoken": token, "card_mask": data.get("masked_card")}
        if ok and data.get("order_status") in ("declined", "expired"):
            return {"status": "FAILED"}
        return {"status": "PENDING"}

    def verify_callback(self, data: dict[str, Any]) -> bool:
        return flitt_verify(self.client.secret, data)

"""tPay REST client. The ONLY code that talks to (mock) TBC. Tetri -> decimal GEL conversion lives here.

Pointing TBC_BASE_URL at the real sandbox is the only change needed to leave the mock.
"""
from __future__ import annotations

import asyncio
import logging

from typing import Any

import httpx

from common import clock
from common.money import from_decimal, to_decimal

log = logging.getLogger("tpay_client")


class TpayAPIError(Exception):
    def __init__(self, status: int, problem: dict[str, Any]):
        super().__init__(problem.get("detail") or f"tPay error {status}")
        self.status = status
        self.problem = problem
        self.result_code = problem.get("resultCode")


class TpayClient:
    def __init__(self, base_url: str, api_key: str, client_id: str, client_secret: str,
                 http: httpx.AsyncClient | None = None, timeout: float = 5.0, retries: int = 2):
        self.base = base_url.rstrip("/")
        self.api_key = api_key
        self.client_id = client_id
        self.client_secret = client_secret
        self.http = http or httpx.AsyncClient(timeout=timeout)
        self.timeout = timeout
        self.retries = retries
        self._token: str | None = None
        self._token_exp = 0.0
        self._lock = asyncio.Lock()

    async def _token_value(self) -> str:
        async with self._lock:
            if self._token and clock.now().timestamp() < self._token_exp - 60:
                return self._token
            r = await self.http.post(f"{self.base}/v1/tpay/access-token", headers={"apikey": self.api_key},
                                     data={"client_id": self.client_id, "client_secret": self.client_secret}, timeout=self.timeout)
            if r.status_code != 200:
                raise TpayAPIError(r.status_code, _problem(r))
            j = r.json()
            self._token = j["access_token"]
            self._token_exp = clock.now().timestamp() + float(j.get("expires_in", 3600))  # same clock as the bank (demo clock)
            return self._token

    async def _call(self, method: str, path: str, *, json: dict | None = None, scenario: str | None = None,
                    retry_safe: bool = True) -> dict[str, Any]:
        """retry_safe: request is idempotent (GET, or POST de-duplicated by merchantPaymentId)."""
        attempts = self.retries + 1 if retry_safe else 1
        last: Exception | None = None
        refreshed = False
        i = 0
        while i < attempts:
            headers = {"apikey": self.api_key, "Authorization": f"Bearer {await self._token_value()}"}
            if scenario and i == 0:  # MOCK: fault injection only on the first attempt
                headers["X-Mock-Scenario"] = scenario
            try:
                r = await asyncio.wait_for(self.http.request(method, f"{self.base}{path}", json=json, headers=headers, timeout=self.timeout), self.timeout)
            except (httpx.TimeoutException, httpx.TransportError, asyncio.TimeoutError) as e:
                last = e
                log.warning("tPay %s %s attempt %d failed: %s", method, path, i + 1, type(e).__name__)
                i += 1
                continue
            if r.status_code == 401 and not refreshed:  # token expired/revoked: the bank did not process it, safe to resend once
                self._token, refreshed = None, True
                continue
            i += 1
            if r.status_code >= 500 and retry_safe and i < attempts:
                last = TpayAPIError(r.status_code, _problem(r))
                continue
            if r.status_code >= 400:
                raise TpayAPIError(r.status_code, _problem(r))
            return r.json() if r.content else {}
        raise last or RuntimeError("tPay call failed")

    # ---- API ----
    async def get_payment(self, pay_id: str) -> dict[str, Any]:
        return await self._call("GET", f"/v1/tpay/payments/{pay_id}")

    async def execute_saved_card(self, rec_id: str, amount_tetri: int, *, merchant_payment_id: str, pre_auth: bool = True,
                                 currency: str = "GEL", scenario: str | None = None) -> dict[str, Any]:
        body = {"recId": rec_id, "money": {"amount": to_decimal(amount_tetri), "currency": currency}, "preAuth": pre_auth,
                "initiator": "merchant", "merchantPaymentId": merchant_payment_id}
        return await self._call("POST", "/v1/tpay/payments/execution", json=body, scenario=scenario)

    async def create_payment(self, amount_tetri: int, *, merchant_payment_id: str, return_url: str, callback_url: str,
                             description: str, pre_auth: bool = True, save_card: bool = False,
                             shipping_tetri: int = 0, scenario: str | None = None) -> dict[str, Any]:
        body = {"amount": {"currency": "GEL", "total": to_decimal(amount_tetri), "subTotal": to_decimal(amount_tetri - shipping_tetri),
                           "tax": 0, "shipping": to_decimal(shipping_tetri)},
                "returnurl": return_url, "callbackUrl": callback_url, "expirationMinutes": 12, "methods": [5],
                "preAuth": pre_auth, "language": "KA", "merchantPaymentId": merchant_payment_id, "saveCard": save_card,
                "description": description[:30]}
        return await self._call("POST", "/v1/tpay/payments", json=body, scenario=scenario)

    async def complete(self, pay_id: str, amount_tetri: int) -> dict[str, Any]:
        """Not blindly retried: on a transport failure we GET first to see whether it already applied."""
        try:
            return await self._call("POST", f"/v1/tpay/payments/{pay_id}/completion", json={"amount": to_decimal(amount_tetri)}, retry_safe=False)
        except (httpx.TimeoutException, httpx.TransportError, asyncio.TimeoutError):
            d = await self.get_payment(pay_id)
            if d.get("status") == "Succeeded":
                return {"status": "Succeeded", "amount": d.get("amount"), "confirmedAmount": d.get("confirmedAmount")}
            return await self._call("POST", f"/v1/tpay/payments/{pay_id}/completion", json={"amount": to_decimal(amount_tetri)}, retry_safe=False)

    async def cancel(self, pay_id: str, amount_tetri: int | None = None) -> dict[str, Any]:
        before = None
        body = {} if amount_tetri is None else {"amount": to_decimal(amount_tetri)}
        try:
            before = await self.get_payment(pay_id)
            return await self._call("POST", f"/v1/tpay/payments/{pay_id}/cancel", json=body, retry_safe=False)
        except (httpx.TimeoutException, httpx.TransportError, asyncio.TimeoutError):
            after = await self.get_payment(pay_id)
            if before and after.get("returnedAmount") != before.get("returnedAmount"):
                return {}
            return await self._call("POST", f"/v1/tpay/payments/{pay_id}/cancel", json=body, retry_safe=False)

    async def delete_card(self, rec_id: str) -> dict[str, Any]:
        return await self._call("POST", f"/v1/tpay/payments/{rec_id}/delete", retry_safe=False)


def tetri(x: Any) -> int:
    return from_decimal(x or 0)


def _problem(r: httpx.Response) -> dict[str, Any]:
    try:
        return r.json()
    except Exception:
        return {"status": r.status_code, "detail": r.text[:200]}

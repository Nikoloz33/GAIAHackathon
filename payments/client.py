"""Merchant -> Payments client (HMAC service auth). Same method names as PaymentsService, so tests can pass the
service itself in place of this client."""
from __future__ import annotations

from typing import Any

import httpx

from common.service_auth import json_body, sign_headers

from .service import PaymentsError


class HttpPaymentsClient:
    def __init__(self, base: str, secret: str, caller: str, http: httpx.AsyncClient | None = None):
        self.base = base.rstrip("/")
        self.secret = secret
        self.caller = caller
        self.http = http or httpx.AsyncClient(timeout=20)

    async def _call(self, method: str, path: str, body: dict | None = None) -> dict[str, Any]:
        raw = json_body(body) if body is not None else b""
        headers = sign_headers(self.secret, self.caller, raw)
        if body is not None:
            headers["content-type"] = "application/json"
        r = await self.http.request(method, f"{self.base}{path}", content=raw or None, headers=headers)
        if r.status_code >= 400:
            try:
                detail = r.json().get("error") or r.text
            except Exception:
                detail = r.text
            raise PaymentsError(str(detail)[:300], r.status_code)
        return r.json()

    async def create(self, **kw: Any) -> dict[str, Any]:
        return await self._call("POST", "/v1/payments", kw)

    async def get(self, payment_id: str) -> dict[str, Any]:
        return await self._call("GET", f"/v1/payments/{payment_id}")

    async def capture(self, payment_id: str) -> dict[str, Any]:
        return await self._call("POST", f"/v1/payments/{payment_id}/capture", {})

    async def void(self, payment_id: str) -> dict[str, Any]:
        return await self._call("POST", f"/v1/payments/{payment_id}/void", {})

    async def refund(self, payment_id: str, amount_tetri: int) -> dict[str, Any]:
        return await self._call("POST", f"/v1/payments/{payment_id}/refund", {"amount_tetri": amount_tetri})

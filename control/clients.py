"""Control -> merchants / notifier HTTP clients."""
from __future__ import annotations

import logging

import httpx

from common.service_auth import json_body, sign_headers

log = logging.getLogger("control.clients")


class HttpMerchantClient:
    def __init__(self, base: str, secret: str, http: httpx.AsyncClient | None = None):
        self.base = base.rstrip("/")
        self.secret = secret
        self.http = http or httpx.AsyncClient(timeout=8)

    async def get_signed_cart(self, merchant_id: str, cart_id: str) -> dict:
        r = await self.http.get(f"{self.base}/{merchant_id}/carts/{cart_id}")
        r.raise_for_status()
        return r.json()

    async def get_product(self, merchant_id: str, product_id: str) -> dict:
        r = await self.http.get(f"{self.base}/{merchant_id}/products/{product_id}")
        r.raise_for_status()
        return r.json()

    async def _post(self, path: str) -> dict:
        r = await self.http.post(f"{self.base}{path}", headers=sign_headers(self.secret, "control"))
        if r.status_code >= 400:
            raise RuntimeError(f"merchant {path}: {r.status_code} {r.text[:200]}")
        return r.json()

    async def capture(self, merchant_id: str, order_id: str) -> dict:
        return await self._post(f"/{merchant_id}/internal/orders/{order_id}/capture")

    async def void(self, merchant_id: str, order_id: str) -> dict:
        return await self._post(f"/{merchant_id}/internal/orders/{order_id}/void")

    async def registry(self) -> list[dict]:
        r = await self.http.get(f"{self.base}/registry")
        r.raise_for_status()
        return r.json()["merchants"]


class HttpNotifier:
    def __init__(self, base: str, secret: str, http: httpx.AsyncClient | None = None):
        self.base = base.rstrip("/")
        self.secret = secret
        self.http = http or httpx.AsyncClient(timeout=3)

    async def notify(self, member_id: str, title: str, body: str, *, severity: str = "info", data: dict | None = None) -> None:
        try:
            body_b = json_body({"member_id": member_id, "title": title, "body": body, "severity": severity, "data": data or {}})
            r = await self.http.post(f"{self.base}/v1/notify", content=body_b,
                                     headers={**sign_headers(self.secret, "control", body_b), "content-type": "application/json"})
            r.raise_for_status()
        except Exception as e:  # notifications are best-effort; the audit log has the record
            log.warning("notifier unreachable: %s", e)

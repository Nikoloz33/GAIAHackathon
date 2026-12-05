"""Merchant gateway: one UCP-style MCP server per shop + internal REST.

    uvicorn merchants.app:app --port 8003
MCP endpoints: /{shop}/mcp for every shop in <CATALOG_DIR>/shops.json (demo: zoommer, extra, dressup)
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack, asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request

from common.config import get_settings
from common.crypto import Signer
from common.db import DocStore
from common.service_auth import json_body, require_service, sign_headers

from .catalog import SHOPS, Catalog
from .core import MerchantError, MerchantService
from .mcp_server import build_mcp
from .tpay_client import TpayClient

log = logging.getLogger("merchants.app")


class HttpControlClient:
    """Merchant -> Control calls (mandate fetch/consume, events). HMAC service auth."""

    def __init__(self, base: str, secret: str, shop: str, http: httpx.AsyncClient | None = None):
        self.base = base.rstrip("/")
        self.secret = secret
        self.caller = f"merchant:{shop}"
        self.http = http or httpx.AsyncClient(timeout=5)
        self._pk: str | None = None

    async def get_mandate(self, mandate_id: str) -> dict | None:
        r = await self.http.get(f"{self.base}/v1/mandates/{mandate_id}", headers=sign_headers(self.secret, self.caller))
        return r.json() if r.status_code == 200 else None

    async def consume_mandate(self, mandate_id: str, merchant_id: str, cart_hash: str) -> bool:
        body = json_body({"merchant_id": merchant_id, "cart_hash": cart_hash})
        r = await self.http.post(f"{self.base}/v1/mandates/{mandate_id}/consume", content=body,
                                 headers={**sign_headers(self.secret, self.caller, body), "content-type": "application/json"})
        return r.status_code == 200

    async def public_key(self) -> str:
        if not self._pk:
            r = await self.http.get(f"{self.base}/v1/public-key")
            r.raise_for_status()
            self._pk = r.json()["public_key"]
        return self._pk

    async def send_event(self, event: dict) -> None:
        body = json_body(event)
        r = await self.http.post(f"{self.base}/internal/merchant-events", content=body,
                                 headers={**sign_headers(self.secret, self.caller, body), "content-type": "application/json"})
        r.raise_for_status()


def create_app(*, store: DocStore | None = None, tpay_http: httpx.AsyncClient | None = None,
               control_factory=None, reconcile_every: float = 3.0) -> FastAPI:
    s = get_settings()
    store = store or DocStore(s.data_path / "merchants.db")
    public_base = s.merchants_url.rstrip("/")
    services: dict[str, MerchantService] = {}
    mcps = {}
    for shop in SHOPS:
        tp = TpayClient(s.tbc_base_url, s.tpay_api_key, f"mock-{shop}", s.tpay_client_secret, http=tpay_http)
        ctrl = control_factory(shop) if control_factory else HttpControlClient(s.control_url, s.service_shared_secret, shop)
        svc = MerchantService(shop, Catalog.load(shop), store, Signer.load_or_create(f"merchant-{shop}", s.keys_path), tp, ctrl,
                              public_base=public_base)
        services[shop] = svc
        mcps[shop] = build_mcp(svc)
    mcp_apps = {shop: m.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True)
                for shop, m in mcps.items()}

    async def register_with_mock_bank() -> None:
        """MOCK: configure bank-side merchant settings ('dashboard'): callback URL + saveCard enablement."""
        async with httpx.AsyncClient(timeout=3) as c:
            for shop in SHOPS:
                try:
                    await c.post(f"{s.tbc_base_url}/mock/admin/merchants", json={
                        "client_id": f"mock-{shop}", "callback_url": f"{public_base}/{shop}/tpay/callback", "save_card_enabled": True})
                except Exception as e:
                    log.warning("mock bank not reachable for merchant registration: %s", e)

    async def reconcile_loop() -> None:
        while True:
            await asyncio.sleep(reconcile_every)
            for svc in services.values():
                try:
                    await svc.reconcile()
                except Exception as e:
                    log.warning("reconcile %s: %s", svc.shop, e)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        async with AsyncExitStack() as stack:
            for m in mcps.values():
                await stack.enter_async_context(m.session_manager.run())
            if s.demo_mode:
                await register_with_mock_bank()
            task = asyncio.create_task(reconcile_loop())
            yield
            task.cancel()

    app = FastAPI(title="Merchant gateway (UCP-style MCP)", lifespan=lifespan)
    app.state.services = services

    def svc_or_404(shop: str) -> MerchantService:
        if shop not in services:
            raise HTTPException(404, "unknown merchant")
        return services[shop]

    @app.exception_handler(MerchantError)
    async def _merr(_req, exc: MerchantError):
        from fastapi.responses import JSONResponse
        return JSONResponse({"error": str(exc)}, status_code=400)

    @app.get("/health")
    async def health():
        return {"ok": True, "service": "merchants", "shops": list(services)}

    @app.get("/registry")
    async def registry():
        return {"merchants": [{"merchant_id": sh, **SHOPS[sh], "mcp_url": f"{public_base}/{sh}/mcp",
                               "public_key": sv.signer.public_key_b64()} for sh, sv in services.items()]}

    @app.get("/{shop}/.well-known/ucp")
    async def ucp_profile(shop: str):
        sv = svc_or_404(shop)
        return {"ucp": {"version": "draft-mock", "note": "UCP-like profile (not a certified UCP implementation)"},
                "merchant": {"id": shop, **SHOPS[shop], "country": "GE", "currency": "GEL"},
                "capabilities": ["catalog.search", "checkout.create", "checkout.update", "checkout.complete", "order.get", "order.return"],
                "transports": {"mcp": f"{public_base}/{shop}/mcp"},
                "payment": {"handlers": ["tbc.tpay"], "requires": "payment_mandate (Control-signed, Ed25519)"},
                "signing_key": {"alg": "Ed25519", "public_key": sv.signer.public_key_b64()}}

    @app.get("/{shop}/public-key")
    async def public_key(shop: str):
        sv = svc_or_404(shop)
        return {"kid": sv.signer.kid, "alg": "Ed25519", "public_key": sv.signer.public_key_b64()}

    @app.get("/{shop}/carts/{cart_id}")
    async def get_cart(shop: str, cart_id: str):
        return svc_or_404(shop).signed_cart(cart_id)

    @app.get("/{shop}/products/{product_id}")
    async def get_product_raw(shop: str, product_id: str):
        return svc_or_404(shop).get_product(product_id)

    @app.get("/{shop}/orders/{order_id}")
    async def get_order(shop: str, order_id: str):
        return svc_or_404(shop).get_order(order_id)

    @app.post("/{shop}/tpay/callback")
    async def tpay_callback(shop: str, req: Request):
        try:
            body = await req.json()
        except Exception:
            body = {}
        await svc_or_404(shop).handle_callback(body)
        return {"ok": True}

    @app.get("/{shop}/return")
    async def return_page(shop: str):
        return {"ok": True, "message": "Payment page finished. You can close this window."}

    @app.post("/{shop}/internal/orders/{order_id}/capture")
    async def capture(shop: str, order_id: str, req: Request):
        await require_service(req, s.service_shared_secret, ("control",))
        return await svc_or_404(shop).capture(order_id)

    @app.post("/{shop}/internal/orders/{order_id}/void")
    async def void(shop: str, order_id: str, req: Request):
        await require_service(req, s.service_shared_secret, ("control",))
        return await svc_or_404(shop).void(order_id)

    # ---------- DEMO / MOCK controls ----------
    def demo_only():
        if not s.demo_mode:
            raise HTTPException(403, "demo mode disabled")

    @app.post("/demo/saved-cards")
    async def demo_saved_card(req: Request):
        """Seed the sponsor's card on file at a merchant (normally a one-time tPay checkout with saveCard)."""
        demo_only()
        b = await req.json()
        sv = svc_or_404(b["merchant_id"])
        async with httpx.AsyncClient(timeout=3) as c:
            await c.post(f"{s.tbc_base_url}/mock/admin/cards", json={"recId": b["rec_id"], "client_id": f"mock-{sv.shop}",
                                                                    "cardMask": b.get("card_mask")})
        sv.save_card(b["org_id"], b["rec_id"], b.get("card_mask", "411111******1111"))
        return {"ok": True}

    @app.delete("/demo/saved-cards/{shop}/{org_id}")
    async def demo_remove_card(shop: str, org_id: str):
        demo_only()
        store.delete("saved_cards", f"{shop}:{org_id}")
        return {"ok": True}

    @app.post("/demo/scenario")
    async def demo_scenario(req: Request):
        demo_only()
        b = await req.json()
        svc_or_404(b["merchant_id"]).tpay_scenario = b.get("scenario") or None
        return {"ok": True}

    @app.post("/demo/price")
    async def demo_price(req: Request):
        demo_only()
        b = await req.json()
        p = svc_or_404(b["merchant_id"]).catalog.get(b["product_id"])
        if not p:
            raise HTTPException(404, "product")
        p["price_tetri"] = int(b["price_tetri"])
        return {"ok": True}

    @app.post("/demo/reset")
    async def demo_reset():
        demo_only()
        store.clear("carts", "orders", "outbox")
        for shop, sv in services.items():
            sv.catalog = Catalog.load(shop)
            sv.tpay_scenario = None
        return {"ok": True}

    for shop, mapp in mcp_apps.items():  # mounted last so REST routes above take precedence
        app.mount(f"/{shop}", mapp)
    return app


app = create_app()

"""Payments service (the only component with bank/PSP access).

    uvicorn payments.app:app --port 8006

Merchants call /v1/payments/* (HMAC service auth). Banks call /tbc/callback/{shop} (mock tPay) and /flitt/callback
(Flitt). Every callback only triggers a status query; the merchant is then notified and verifies again.
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import parse_qs

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from common.config import get_settings
from common.db import DocStore
from common.service_auth import json_body, require_service, sign_headers

from .rails.base import Rail
from .rails.flitt import FlittClient, FlittRail
from .rails.tbc import TbcRail
from .service import PaymentsError, PaymentsService

log = logging.getLogger("payments.app")


def build_rails(*, tbc_http: httpx.AsyncClient | None = None, flitt_http: httpx.AsyncClient | None = None) -> dict[str, Rail]:
    s = get_settings()
    public = (s.public_base_url or s.payments_url).rstrip("/")
    rails: dict[str, Rail] = {
        "tbc_mock": TbcRail(s.tbc_base_url, s.tpay_api_key, s.tpay_client_secret, callback_base=f"{s.payments_url.rstrip('/')}/tbc/callback",
                            return_base=f"{public}/tbc/return", http=tbc_http),
    }
    if s.flitt_enabled:
        rails["flitt_sandbox"] = FlittRail(FlittClient(s.flitt_merchant_id, s.flitt_secret, http=flitt_http),
                                           callback_url=f"{public}/flitt/callback", return_url=f"{public}/pay/return")
    return rails


def create_app(*, store: DocStore | None = None, rails: dict[str, Rail] | None = None, notify=None,
               reconcile_every: float = 3.0) -> FastAPI:
    s = get_settings()
    store = store or DocStore(s.data_path / "payments.db")
    http = httpx.AsyncClient(timeout=5)

    async def notify_merchant(shop: str, payment_id: str) -> None:
        body = json_body({"payment_id": payment_id})
        r = await http.post(f"{s.merchants_url}/{shop}/payments/callback", content=body,
                            headers={**sign_headers(s.service_shared_secret, "payments", body), "content-type": "application/json"})
        r.raise_for_status()

    svc = PaymentsService(store, rails or build_rails(), default_rail=s.payment_rail if s.payment_rail else "tbc_mock",
                          notify=notify or notify_merchant)

    async def register_with_mock_bank() -> None:
        """MOCK: bank-side merchant settings ('dashboard') per shop: callback URL + saveCard enablement."""
        from merchants.catalog import SHOPS
        async with httpx.AsyncClient(timeout=3) as c:
            for shop in SHOPS:
                try:
                    await c.post(f"{s.tbc_base_url}/mock/admin/merchants", json={
                        "client_id": f"mock-{shop}", "callback_url": f"{s.payments_url.rstrip('/')}/tbc/callback/{shop}",
                        "save_card_enabled": True})
                except Exception as e:
                    log.warning("mock bank not reachable for merchant registration: %s", e)

    async def reconcile_loop() -> None:
        while True:
            await asyncio.sleep(reconcile_every)
            try:
                await svc.reconcile()
            except Exception as e:
                log.warning("reconcile: %s", e)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if s.demo_mode and "tbc_mock" in svc.rails:
            await register_with_mock_bank()
        task = asyncio.create_task(reconcile_loop())
        yield
        task.cancel()

    app = FastAPI(title="Payments (tPay mock + Flitt sandbox)", lifespan=lifespan)
    app.state.svc = svc

    @app.exception_handler(PaymentsError)
    async def _perr(_req, exc: PaymentsError):
        return JSONResponse({"error": str(exc)}, status_code=exc.status)

    async def merchant(req: Request) -> str:
        return await require_service(req, s.service_shared_secret, ("merchant:",))

    async def trusted(req: Request) -> str:
        return await require_service(req, s.service_shared_secret, ("control", "gateway", "merchant:"))

    @app.get("/health")
    async def health():
        return {"ok": True, "service": "payments", "rails": list(svc.rails), "default_rail": svc.default_rail}

    # ---------- merchant API ----------
    @app.post("/v1/payments")
    async def create(req: Request):
        caller = await merchant(req)
        b = await req.json()
        shop = caller.split(":", 1)[1]
        if b.get("shop") != shop:
            raise HTTPException(403, "a merchant may only create payments for its own shop")
        return await svc.create(shop=shop, org_id=b["org_id"], order_id=b["order_id"], amount_tetri=int(b["amount_tetri"]),
                                shipping_tetri=int(b.get("shipping_tetri") or 0), description=b.get("description", ""),
                                preauth=bool(b.get("preauth", True)), scenario=b.get("scenario"))

    def own(pid: str, caller: str) -> None:
        rec = svc._rec(pid)
        if caller.startswith("merchant:") and rec["shop"] != caller.split(":", 1)[1]:
            raise HTTPException(404, "unknown payment")

    @app.get("/v1/payments/{pid}")
    async def get(pid: str, req: Request):
        caller = await trusted(req)
        own(pid, caller)
        return await svc.refresh(pid)

    @app.post("/v1/payments/{pid}/capture")
    async def capture(pid: str, req: Request):
        own(pid, await merchant(req))
        return await svc.capture(pid)

    @app.post("/v1/payments/{pid}/void")
    async def void(pid: str, req: Request):
        own(pid, await merchant(req))
        return await svc.void(pid)

    @app.post("/v1/payments/{pid}/refund")
    async def refund(pid: str, req: Request):
        own(pid, await merchant(req))
        b = await req.json()
        return await svc.refund(pid, int(b["amount_tetri"]))

    # ---------- org configuration: rail, saved cards, Flitt enrollment ----------
    @app.post("/v1/orgs/{org_id}/rail")
    async def set_rail(org_id: str, req: Request):
        await require_service(req, s.service_shared_secret, ("control", "gateway"))
        b = await req.json()
        svc.set_org_rail(org_id, b["rail"])
        return {"ok": True, "org_id": org_id, "rail": svc.rail_for(org_id)}

    @app.get("/v1/orgs/{org_id}")
    async def org_payments(org_id: str):
        enr = [e for e in store.list("enrollments", lambda e: e["org_id"] == org_id)]
        return {"org_id": org_id, "rail": svc.rail_for(org_id), "cards": svc.cards_for(org_id),
                "enrollment": ({k: enr[-1].get(k) for k in ("enrollment_id", "status", "checkout_url", "card_mask")} if enr else None)}

    @app.post("/v1/cards")
    async def save_card(req: Request):
        """Seed/record the sponsor's card on file (demo: tPay recId; Flitt cards come from enrollment)."""
        await require_service(req, s.service_shared_secret, ("control", "gateway"))
        b = await req.json()
        rail = b.get("rail") or svc.rail_for(b["org_id"])
        if rail == "tbc_mock" and s.demo_mode:
            async with httpx.AsyncClient(timeout=3) as c:  # MOCK: register the recId at the mock bank
                await c.post(f"{s.tbc_base_url}/mock/admin/cards", json={"recId": b["ref"], "client_id": f"mock-{b['shop']}",
                                                                        "cardMask": b.get("card_mask")})
        return svc.save_card(b["org_id"], b["shop"], b["ref"], b.get("card_mask", "411111******1111"), rail=rail)

    @app.delete("/v1/cards/{org_id}/{shop}")
    async def remove_card(org_id: str, shop: str, req: Request, rail: str | None = None):
        await require_service(req, s.service_shared_secret, ("control", "gateway"))
        svc.remove_card(org_id, shop, rail=rail)
        return {"ok": True}

    @app.post("/v1/enrollments")
    async def enroll(req: Request):
        await require_service(req, s.service_shared_secret, ("control", "gateway"))
        b = await req.json()
        return await svc.enroll(b["org_id"])

    # ---------- provider callbacks and browser return ----------
    @app.post("/tbc/callback/{shop}")
    async def tbc_callback(shop: str, req: Request):
        try:
            body = await req.json()
        except Exception:
            body = {}
        asyncio.create_task(svc.handle_tbc_callback(shop, body))  # reply 200 fast; GET verification follows
        return {"ok": True}

    @app.post("/flitt/callback")
    async def flitt_callback(req: Request):
        raw = await req.body()
        data: dict[str, Any] = {}
        try:
            if "json" in req.headers.get("content-type", ""):
                j = await req.json()
                data = j.get("response", j) if isinstance(j, dict) else {}
            else:
                data = {k: v[0] for k, v in parse_qs(raw.decode("utf-8"), keep_blank_values=True).items() if len(v) == 1}
        except Exception:
            data = {}
        return {"ok": True, "result": await svc.handle_flitt_callback(data)}

    @app.api_route("/pay/return", methods=["GET", "POST"])
    async def pay_return(pid: str | None = None):
        """Browser return from the Flitt page: never trusted, it only triggers a status query."""
        if pid and store.get("payments", pid):
            await svc.refresh(pid, notify=True)
        elif pid and store.get("enrollments", pid):
            await svc.refresh_enrollment(pid)
        return RedirectResponse(f"{s.gateway_url.rstrip('/')}/admin", status_code=303)

    @app.get("/tbc/return/{shop}")
    async def tbc_return(shop: str):
        return {"ok": True, "message": "Payment page finished. You can close this window."}

    # ---------- demo / lab ----------
    def demo_only() -> None:
        if not s.demo_mode:
            raise HTTPException(403, "demo mode disabled")

    @app.get("/v1/payments")
    async def list_payments():
        demo_only()
        return {"payments": svc.list_payments()}

    @app.post("/demo/reset")
    async def reset():
        demo_only()
        svc.reset()
        return {"ok": True}

    @app.post("/demo/fault")
    async def fault(req: Request):
        demo_only()
        b = await req.json()
        svc.fault_timeout_next = bool(b.get("timeout_next_dispatch"))
        return {"ok": True, "timeout_next_dispatch": svc.fault_timeout_next}

    return app


app = create_app()

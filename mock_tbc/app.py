"""MOCK TBC E-Commerce (tPay) service. Same paths and shapes as the real API (CLAUDE.md Â§6),
so switching to the real sandbox is a TBC_BASE_URL change. Everything under /mock/* is MOCK-only.

Run: uvicorn mock_tbc.app:app --port 8001
"""
from __future__ import annotations

import asyncio
import logging
import re
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape

from common import clock
from common.config import get_settings
from common.masking import mask

from .bank import CURRENCIES, FINAL, METHODS, Bank, Card, D, Payment, card_outcome, num
from .errors import TpayError

log = logging.getLogger("mock_tbc")
CallbackSender = Callable[[str, dict], Awaitable[None]]
_ANS = re.compile(r"^[A-Za-z0-9 \-_.:/]*$")
_templates = Environment(loader=FileSystemLoader(Path(__file__).parent / "templates"), autoescape=select_autoescape())


async def _http_callback(url: str, body: dict) -> None:
    async with httpx.AsyncClient(timeout=5) as c:
        await c.post(url, json=body)


def create_app(*, api_key: str | None = None, client_secret: str | None = None, callback_delay: float | None = None,
               processing_delay: float = 0.4, slow_seconds: float = 6.0, timeout_seconds: float = 8.0,
               callback_sender: CallbackSender | None = None, public_base: str | None = None) -> FastAPI:
    s = get_settings()
    api_key = api_key or s.tpay_api_key
    client_secret = client_secret or s.tpay_client_secret
    callback_delay = s.mock_callback_delay_seconds if callback_delay is None else callback_delay
    public_base = (public_base or s.tbc_public_url or s.tbc_base_url).rstrip("/")
    send = callback_sender or _http_callback
    bank = Bank()
    tasks: set[asyncio.Task] = set()

    def spawn(coro) -> None:
        t = asyncio.create_task(coro)
        tasks.add(t)
        t.add_done_callback(tasks.discard)

    # ---------- callbacks ----------
    async def _deliver(p: Payment, delay: float) -> None:
        await asyncio.sleep(delay)
        url = p.callback_url or bank.merchant(p.client_id).callback_url
        entry = {"at": clock.iso(), "payId": p.pay_id, "status": p.status, "url": url, "ok": False}
        bank.callback_log.append(entry)
        if not url:
            entry["error"] = "no callback url"
            return
        try:
            await send(url, {"PaymentId": p.pay_id})  # TBC sends only PaymentId; never trust it
            entry["ok"] = True
        except Exception as e:  # merchant down: real TBC retry policy is not documented
            entry["error"] = str(e)
            log.warning("callback to %s failed: %s", url, e)

    def on_final(p: Payment) -> None:
        if p.status not in FINAL or p.scenario == "no_callback":
            return
        spawn(_deliver(p, callback_delay))
        if p.scenario == "duplicate_callback":
            spawn(_deliver(p, callback_delay + 0.05))

    async def _process(p: Payment, delay: float, approved: bool, code: str | None) -> None:
        await asyncio.sleep(delay)
        bank.authorize(p, approved, code)
        on_final(p)

    async def _sweeper() -> None:
        while True:
            await asyncio.sleep(1)
            for p in list(bank.payments.values()):
                if bank.expire_if_due(p):
                    on_final(p)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        t = asyncio.create_task(_sweeper())
        yield
        t.cancel()

    app = FastAPI(title="MOCK TBC tPay", version="mock", lifespan=lifespan)
    app.state.bank = bank

    @app.exception_handler(TpayError)
    async def _tpay_error(_req: Request, exc: TpayError):
        return exc.to_response()

    # ---------- helpers ----------
    def check_apikey(req: Request, method: str) -> None:
        if req.headers.get("apikey") != api_key:
            raise TpayError(401, method, "Invalid Api Key", 1, title="Invalid Api Key")

    def auth(req: Request, method: str) -> str:
        check_apikey(req, method)
        authz = req.headers.get("authorization", "")
        token = authz[7:] if authz.lower().startswith("bearer ") else None
        return bank.client_for_token(token, method)

    async def scenario_gate(req: Request, method: str) -> str | None:
        sc = req.headers.get("x-mock-scenario")
        if sc == "500":
            raise TpayError(500, method, "MOCK scenario: internal error", 99)
        return sc

    async def json_body(req: Request, method: str) -> dict[str, Any]:
        try:
            b = await req.json()
        except Exception:
            b = {}
        if not isinstance(b, dict):
            raise TpayError(400, method, "Body must be a JSON object", 10)
        return b

    async def maybe_timeout(sc: str | None) -> None:
        if sc == "timeout":  # MOCK: work is done, but the response is late -> client times out
            await asyncio.sleep(timeout_seconds)

    # ---------- Â§6.1 auth ----------
    @app.post("/v1/tpay/access-token")
    async def access_token(req: Request):
        m = "tpay-access-token"
        check_apikey(req, m)
        form = await req.form()
        cid, sec = form.get("client_id"), form.get("client_secret")
        if not cid or not str(cid).startswith("mock-") or sec != client_secret:
            raise TpayError(400, m, "Invalid client_id or client_secret", 1)
        tok, exp = bank.issue_token(str(cid))
        return {"access_token": tok, "token_type": "Bearer", "expires_in": exp}

    # ---------- Â§6.2 create ----------
    @app.post("/v1/tpay/payments")
    async def create_payment(req: Request):
        m = "tpay-payments"
        client = auth(req, m)
        sc = await scenario_gate(req, m)
        b = await json_body(req, m)
        amount = b.get("amount") or {}
        cur = amount.get("currency")
        if cur not in CURRENCIES:
            raise TpayError(400, m, "amount.currency must be one of GEL, USD, EUR", 1)
        try:
            total = D(amount.get("total"))
        except Exception:
            raise TpayError(400, m, "amount.total is required", 2)
        if total <= 0:
            raise TpayError(400, m, "amount.total must be positive", 3)
        if not b.get("returnurl"):
            raise TpayError(400, m, "returnurl is required", 4)
        methods = b.get("methods") or [5]
        if not isinstance(methods, list) or not set(methods) <= METHODS or len(set(methods)) != len(methods):
            raise TpayError(400, m, "methods contains unsupported values", 5)
        if 8 in methods and cur != "GEL":
            raise TpayError(400, m, "Installment (8) is GEL only", 6)
        desc, extra, extra2 = b.get("description"), b.get("extra"), b.get("extra2")
        if desc and len(desc) > 30:
            raise TpayError(400, m, "description max 30 chars", 7)
        if extra and (len(extra) > 25 or not _ANS.match(extra)):
            raise TpayError(400, m, "extra max 25 ANS chars", 8)
        if extra2 and (len(extra2) > 52 or not _ANS.match(extra2)):
            raise TpayError(400, m, "extra2 max 52 ANS chars", 9)
        if b.get("saveCard") and not bank.merchant(client).save_card_enabled:
            raise TpayError(400, m, "saveCard is not enabled for this merchant by the bank", 11)
        existing = bank.find_by_mpid(client, b.get("merchantPaymentId"))
        if existing:
            return _create_view(existing)
        exp_min = int(b.get("expirationMinutes") or 12)
        p = Payment(
            pay_id=bank.new_pay_id(), client_id=client, currency=cur, amount=total, pre_auth=bool(b.get("preAuth")),
            merchant_payment_id=b.get("merchantPaymentId"), callback_url=b.get("callbackUrl"), return_url=b.get("returnurl"),
            description=desc, extra=extra, extra2=extra2, methods=methods, save_card=bool(b.get("saveCard")),
            language=b.get("language") or "KA", scenario=sc,
        )
        p.expires_at = p.created_at + timedelta(minutes=exp_min)
        p.set_status("Created")
        bank.payments[p.pay_id] = p
        await maybe_timeout(sc)
        return _create_view(p)

    def _create_view(p: Payment) -> dict[str, Any]:
        return {
            "payId": p.pay_id, "status": p.status, "currency": p.currency, "amount": num(p.amount),
            "links": bank.links(p, public_base), "transactionId": p.transaction_id,
            "preAuth": "true" if p.pre_auth else "false", "recId": p.saved_rec_id,
            "httpStatusCode": 200, "developerMessage": None, "userMessage": None,
            "expirationMinutes": int((p.expires_at - p.created_at).total_seconds() // 60) if p.expires_at else None,
        }

    # ---------- Â§6.3 details ----------
    @app.get("/v1/tpay/payments/{pay_id}")
    async def payment_details(pay_id: str, req: Request):
        m = "tpay-payment-details"
        client = auth(req, m)
        await scenario_gate(req, m)
        p = bank.get(client, pay_id, m)
        return bank.details(p, public_base)

    # ---------- Â§6.6 execution (saved card) ----------
    @app.post("/v1/tpay/payments/execution")
    async def execution(req: Request):
        m = "tpay-execution"
        client = auth(req, m)
        sc = await scenario_gate(req, m)
        b = await json_body(req, m)
        rec_id = b.get("recId")
        money = b.get("money") or {}
        if not rec_id or money.get("amount") is None or not money.get("currency"):
            raise TpayError(400, m, "recId and money{amount,currency} are required", 1)
        card = bank.cards.get(rec_id)
        if not card or card.deleted or card.client_id != client:
            # recId belongs to the merchant account that saved it
            raise TpayError(400, m, "Unknown recId for this merchant", 2, result_code="decline_general")
        if money["currency"] not in CURRENCIES or D(money["amount"]) <= 0:
            raise TpayError(400, m, "Invalid money", 3)
        existing = bank.find_by_mpid(client, b.get("merchantPaymentId"))
        if existing:
            return _exec_view(existing)
        p = Payment(
            pay_id=bank.new_pay_id(), client_id=client, currency=money["currency"], amount=D(money["amount"]),
            pre_auth=bool(b.get("preAuth")), rec_id=rec_id, initiator=(b.get("initiator") or "client").lower(),
            merchant_payment_id=b.get("merchantPaymentId"), extra=b.get("extra"), extra2=b.get("extra2"),
            card_mask=card.card_mask, scenario=sc,
        )
        p.set_status("Processing")
        bank.payments[p.pay_id] = p
        kind, code = card_outcome(rec_id)
        delay = slow_seconds if kind == "slow" else processing_delay
        spawn(_process(p, delay, kind != "fail", code))
        await maybe_timeout(sc)
        return _exec_view(p)

    def _exec_view(p: Payment) -> dict[str, Any]:
        return {
            "payId": p.pay_id, "status": p.status, "currency": p.currency, "amount": num(p.amount),
            "links": {"uri": f"{public_base}/v1/tpay/payments/{p.pay_id}", "method": "GET", "rel": "self"},
            "transactionId": p.transaction_id, "preAuth": "true" if p.pre_auth else "false",
            "initiator": "Merchant" if p.initiator == "merchant" else "client",
            "recurringCard": bank.recurring_card(p), "httpStatusCode": 200, "developerMessage": None, "userMessage": None,
        }

    # ---------- Â§6.5 completion ----------
    @app.post("/v1/tpay/payments/{pay_id}/completion")
    async def completion(pay_id: str, req: Request):
        m = "tpay-completion"
        client = auth(req, m)
        sc = await scenario_gate(req, m)
        b = await json_body(req, m)
        p = bank.get(client, pay_id, m)
        bank.complete(p, b.get("amount"), m)
        on_final(p)
        await maybe_timeout(sc)
        return {"status": p.status, "amount": num(p.amount), "confirmedAmount": num(p.confirmed_amount),
                "httpStatusCode": 200, "developerMessage": None, "userMessage": None}

    # ---------- Â§6.4 cancel / refund ----------
    @app.post("/v1/tpay/payments/{pay_id}/cancel")
    async def cancel(pay_id: str, req: Request):
        m = "tpay-cancel"
        client = auth(req, m)
        sc = await scenario_gate(req, m)
        b = await json_body(req, m)
        p = bank.get(client, pay_id, m)
        bank.cancel(p, b.get("amount"), m)
        on_final(p)
        await maybe_timeout(sc)
        return JSONResponse({}, status_code=200)  # documented: 200, no schema -> verify with GET

    # ---------- delete saved card ----------
    @app.post("/v1/tpay/payments/{rec_id}/delete")
    async def delete_card(rec_id: str, req: Request):
        m = "tpay-delete-card"
        client = auth(req, m)
        card = bank.cards.get(rec_id)
        if not card or card.client_id != client or card.deleted:
            raise TpayError(400, m, "Unknown recId", 1)
        card.deleted = True
        return JSONResponse({}, status_code=200)

    # ================= MOCK-only: checkout page =================
    @app.get("/mock/checkout/{pay_id}", response_class=HTMLResponse)
    async def checkout_page(pay_id: str):
        p = bank.payments.get(pay_id)
        if not p:
            return HTMLResponse("<h1>Payment not found</h1>", status_code=404)
        bank.expire_if_due(p)
        html = _templates.get_template("checkout.html").render(p=p, amount=f"{p.amount:.2f}")
        return HTMLResponse(html)

    @app.post("/mock/checkout/{pay_id}/{action}")
    async def checkout_action(pay_id: str, action: str):
        p = bank.payments.get(pay_id)
        if not p:
            return JSONResponse({"error": "not found"}, status_code=404)
        bank.expire_if_due(p)
        if p.status == "Created":
            if action == "pay":
                p.card_mask = "411111******1111"
                p.set_status("Processing")
                spawn(_process(p, processing_delay, True, None))
            elif action == "decline":
                p.set_status("Processing")
                spawn(_process(p, processing_delay, False, "decline_general"))
            elif action == "expire":
                p.set_status("Expired")
                on_final(p)
        return RedirectResponse(f"/mock/checkout/{pay_id}", status_code=303)

    # ================= MOCK-only: admin =================
    @app.get("/mock/admin/payments")
    async def admin_payments():
        out = []
        for p in sorted(bank.payments.values(), key=lambda x: x.created_at, reverse=True):
            bank.expire_if_due(p)
            d = bank.details(p, public_base)
            d.update({"client_id": p.client_id, "merchantPaymentId": p.merchant_payment_id,
                      "createdAt": p.created_at.isoformat(), "history": p.history})
            out.append(mask(d))
        return {"mock": True, "payments": out}

    @app.get("/mock/admin/callbacks")
    async def admin_callbacks():
        return {"mock": True, "callbacks": bank.callback_log[-200:]}

    @app.post("/mock/admin/reset")
    async def admin_reset():
        merchants = dict(bank.merchants)
        bank.reset()
        bank.merchants = merchants  # bank-side merchant config survives a demo reset
        return {"ok": True}

    @app.post("/mock/admin/cards")
    async def admin_cards(req: Request):
        b = await req.json()
        rec, cid = b.get("recId"), b.get("client_id")
        if not rec or not cid:
            return JSONResponse({"error": "recId and client_id required"}, status_code=400)
        bank.cards[rec] = Card(rec, cid, card_mask=b.get("cardMask") or "411111******1111")
        return {"ok": True, "recId": rec, "outcome": card_outcome(rec)[0]}

    @app.post("/mock/admin/merchants")
    async def admin_merchants(req: Request):
        b = await req.json()
        ms = bank.merchant(b["client_id"])
        ms.callback_url = b.get("callback_url", ms.callback_url)
        ms.save_card_enabled = bool(b.get("save_card_enabled", ms.save_card_enabled))
        return {"ok": True}

    @app.post("/mock/admin/payments/{pay_id}/callback")
    async def admin_resend(pay_id: str):
        p = bank.payments.get(pay_id)
        if not p:
            return JSONResponse({"error": "not found"}, status_code=404)
        spawn(_deliver(p, 0))  # demo: duplicate / out-of-order callback
        return {"ok": True}

    @app.get("/health")
    async def health():
        return {"ok": True, "service": "mock_tbc", "mock": True}

    return app


app = create_app()

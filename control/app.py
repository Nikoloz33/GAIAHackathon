"""Control Service: REST (UI, merchants, agent host) + MCP (/mcp) for the agent.

    uvicorn control.app:app --port 8002
Deterministic: no LLM is used in any decision.
"""
from __future__ import annotations

import asyncio
import csv
import io
import logging
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from sse_starlette.sse import EventSourceResponse

from common import clock
from common.config import get_settings
from common.crypto import Signer
from common.db import DocStore
from common.money import fmt_gel
from common.service_auth import json_body, require_service, sign_headers, verify_service
from common.sse import sse_format

from .clients import HttpMerchantClient, HttpNotifier
from .mcp_server import build_mcp
from .seeding import load_seed, org_rails, saved_cards, seed
from .service import ControlError, ControlService

log = logging.getLogger("control.app")


def build_service(store: DocStore | None = None, **kw: Any) -> ControlService:
    s = get_settings()
    from .firewall.input_scan import InputFirewall  # noqa: WPS433 (M6)

    return ControlService(
        store or DocStore(s.data_path / "control.db"),
        Signer.load_or_create("control", s.keys_path),
        kw.pop("merchants", None) or HttpMerchantClient(s.merchants_url, s.service_shared_secret),
        notifier=kw.pop("notifier", None) or HttpNotifier(s.notifier_url, s.service_shared_secret),
        firewall=kw.pop("firewall", None) or InputFirewall(),
        keys_dir=s.keys_path,
        demo_veto_seconds=s.demo_veto_window_seconds if s.demo_mode else None,
        quiet_hours_enabled=s.quiet_hours_enabled,
        **kw,
    )


def create_app(svc: ControlService | None = None, tick_every: float = 1.0) -> FastAPI:
    s = get_settings()
    svc = svc or build_service()
    mcp = build_mcp(svc)
    mcp_app = mcp.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True)

    async def scheduler() -> None:
        while True:
            await asyncio.sleep(tick_every)
            try:
                await svc.tick()
            except Exception as e:
                log.warning("tick failed: %s", e)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(mcp.session_manager.run())
            t = asyncio.create_task(scheduler())
            yield
            t.cancel()

    app = FastAPI(title="Control Service (deterministic)", lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=[s.gateway_url.rstrip("/")], allow_methods=["GET", "POST"],
                       allow_headers=["content-type"])  # browsers reach services only through the gateway
    app.state.svc = svc

    @app.exception_handler(ControlError)
    async def _cerr(_req, exc: ControlError):
        return JSONResponse({"error": str(exc)}, status_code=exc.status)

    async def demo_member(req: Request) -> dict[str, Any]:
        """Who is acting. The gateway signs the member it authenticated (X-Service-Subject, covered by its service
        signature). The raw X-Demo-Member header (MOCK identity for scripts and attack cards) works only in DEMO_MODE."""
        if req.headers.get("x-service-subject"):
            _, subject = await verify_service(req, s.service_shared_secret, ("gateway",))
            return svc.member(subject)
        if not s.demo_mode:
            raise HTTPException(401, "member identity must come from the gateway session")
        mid = req.headers.get("x-demo-member")
        if not mid:
            raise HTTPException(401, "missing X-Demo-Member (mock identity)")
        return svc.member(mid)

    @app.get("/health")
    async def health():
        return {"ok": True, "service": "control", "llm_in_decisions": False}

    @app.get("/v1/public-key")
    async def public_key():
        return {"kid": svc.signer.kid, "alg": "Ed25519", "public_key": svc.signer.public_key_b64()}

    # ---------- agent host ----------
    @app.post("/v1/sessions")
    async def create_session(req: Request):
        await require_service(req, s.service_shared_secret, ("agent",))
        b = await req.json()
        return svc.create_session(b["member_id"])

    @app.post("/v1/sessions/{session_id}/transcript")
    async def transcript(session_id: str, req: Request):
        await require_service(req, s.service_shared_secret, ("agent",))
        b = await req.json()
        return svc.add_transcript(session_id, b.get("role", "user"), b.get("text", ""))

    @app.post("/v1/firewall/scan")
    async def firewall_scan(req: Request):
        await require_service(req, s.service_shared_secret, ("agent",))
        b = await req.json()
        return svc.scan(b.get("text", ""), b.get("source", "unknown"), b.get("session_id"))

    @app.post("/v1/firewall/flag")
    async def firewall_flag(req: Request):
        """The agent's AI scam review reports a verdict. Escalate-only: Control stores it as a MEDIUM finding (purchases
        in this conversation then need an approver) and alerts the approvers. It can never approve or deny anything."""
        await require_service(req, s.service_shared_secret, ("agent",))
        b = await req.json()
        sess = svc.store.get("sessions", b.get("session_id") or "")
        if not sess:
            raise HTTPException(404, "unknown session")
        return svc.flag(sess, str(b.get("rule_id") or "ai_review.scam"), str(b.get("excerpt") or ""))

    @app.post("/v1/agent/audit")
    async def agent_audit(req: Request):
        """Agent steps (tool calls, replies) recorded into the same hash chain."""
        await require_service(req, s.service_shared_secret, ("agent",))
        b = await req.json()
        sess = svc.store.get("sessions", b.get("session_id") or "")
        payload = {**b.get("payload", {}), "session_id": sess["session_id"]} if sess else b.get("payload", {})
        ev = svc.audit.append("agent", b.get("type", "agent.step"), payload, org_id=sess["org_id"] if sess else None)
        return {"seq": ev["seq"]}

    # ---------- directory ----------
    @app.get("/v1/orgs")
    async def orgs():
        out = []
        for o in svc.store.list("orgs"):
            out.append({**o, "members": svc.members(o["org_id"])})
        return {"orgs": out}

    @app.get("/v1/orgs/{org_id}")
    async def org(org_id: str):
        o = svc.org(org_id)
        return {**o, "members": svc.members(org_id),
                "destinations": [{**d, "address": d["address"][:12] + "…"} for d in svc.destinations(org_id)],
                "policies": svc.store.list("policies", lambda p: p["org_id"] == org_id),
                "registry": svc.store.list("registry")}

    @app.get("/v1/members/{member_id}/allowance")
    async def member_allowance(member_id: str):
        m = svc.member(member_id)
        return svc.allowance({"member_id": m["member_id"], "org_id": m["org_id"]})

    # ---------- policies ----------
    @app.get("/v1/orgs/{org_id}/policies")
    async def list_policies(org_id: str):
        return {"policies": svc.store.list("policies", lambda p: p["org_id"] == org_id)}

    @app.post("/v1/orgs/{org_id}/policies")
    async def create_policy(org_id: str, req: Request):
        m = await demo_member(req)
        if m["org_id"] != org_id or "owner" not in m["roles"]:
            raise HTTPException(403, "owner only")
        return svc.save_policy(org_id, await req.json(), created_by=m["member_id"])

    @app.post("/v1/policies/validate")
    async def validate_policy(req: Request):
        from pydantic import ValidationError

        from .policy.schema import Policy
        try:
            Policy.model_validate(await req.json())
            return {"valid": True, "errors": []}
        except ValidationError as e:
            return {"valid": False, "errors": [er["msg"] for er in e.errors()]}

    @app.post("/v1/policies/{doc_id}/activate")
    async def activate(doc_id: str, req: Request):
        m = await demo_member(req)
        return svc.activate_policy(doc_id, m["member_id"])

    @app.post("/v1/policies/{doc_id}/revoke")
    async def revoke(doc_id: str, req: Request):
        m = await demo_member(req)
        return svc.revoke_policy(doc_id, m["member_id"])

    # ---------- requests / approvals ----------
    @app.get("/v1/requests")
    async def list_requests(org_id: str | None = None, member_id: str | None = None, state: str | None = None):
        return {"requests": [svc.request_detail(r["request_id"]) for r in svc.requests_for(org_id, member_id, state)]}

    @app.get("/v1/requests/{request_id}")
    async def get_request(request_id: str):
        return svc.request_detail(request_id)

    @app.post("/v1/requests/{request_id}/approve")
    async def approve(request_id: str, req: Request):
        m = await demo_member(req)
        b = await _json(req)
        return svc.vote(request_id, m["member_id"], "approve", b.get("comment"))

    @app.post("/v1/requests/{request_id}/reject")
    async def reject(request_id: str, req: Request):
        m = await demo_member(req)
        b = await _json(req)
        return svc.vote(request_id, m["member_id"], "reject", b.get("comment"))

    @app.post("/v1/requests/{request_id}/suggest")
    async def suggest(request_id: str, req: Request):
        """Approve & suggest: decline this item, pre-approve one of the alternatives the agent compared."""
        m = await demo_member(req)
        b = await _json(req)
        if not b.get("product_id"):
            raise HTTPException(400, "product_id required")
        return svc.suggest(request_id, m["member_id"], b["product_id"], b.get("qty"), b.get("comment"))

    @app.post("/v1/requests/{request_id}/withdraw")
    async def withdraw(request_id: str, req: Request):
        """The spender withdraws their own pending request (to swap it for an alternative)."""
        m = await demo_member(req)
        b = await _json(req)
        return svc.withdraw(request_id, m["member_id"], b.get("reason"))

    # ---------- sponsor settings (each edit = new signed policy version) + pause all ----------
    @app.get("/v1/orgs/{org_id}/settings")
    async def get_settings_(org_id: str):
        o = svc.org(org_id)
        active = sorted(svc.store.list("policies", lambda p: p["org_id"] == org_id and p["status"] == "active"), key=lambda p: p["policy_id"])
        return {"org_id": org_id, "paused": bool(o.get("paused")),
                "policies": [{"policy_id": p["policy_id"], "version": p["version"], "document": p["document"],
                              "activated_by": p.get("activated_by"), "activated_at": p.get("activated_at")} for p in active]}

    @app.post("/v1/orgs/{org_id}/settings")
    async def update_settings(org_id: str, req: Request):
        m = await demo_member(req)
        b = await _json(req)
        if not b.get("policy_id") or not isinstance(b.get("changes"), dict):
            raise HTTPException(400, "policy_id and changes{} required")
        doc = svc.update_settings(org_id, m["member_id"], b["policy_id"], b["changes"])
        return {"policy_id": doc["policy_id"], "version": doc["version"], "document": doc["document"]}

    @app.post("/v1/orgs/{org_id}/pause")
    async def pause(org_id: str, req: Request):
        m = await demo_member(req)
        b = await _json(req)
        o = svc.set_paused(org_id, m["member_id"], bool(b.get("paused", True)))
        return {"org_id": org_id, "paused": bool(o.get("paused"))}

    @app.post("/v1/requests/{request_id}/veto")
    async def veto(request_id: str, req: Request):
        m = await demo_member(req)
        b = await _json(req)
        return await svc.veto(request_id, m["member_id"], b.get("comment"))

    # ---------- merchants ----------
    @app.get("/v1/mandates/{mandate_id}")
    async def get_mandate(mandate_id: str, req: Request):
        await require_service(req, s.service_shared_secret, ("merchant:",))
        m = svc.mandates.get(mandate_id)
        if not m:
            raise HTTPException(404, "unknown mandate")
        return {"payload": m["payload"], "signature": m["signature"]}

    @app.post("/v1/mandates/{mandate_id}/consume")
    async def consume(mandate_id: str, req: Request):
        caller = await require_service(req, s.service_shared_secret, ("merchant:",))
        b = await req.json()
        if caller != f"merchant:{b.get('merchant_id')}":
            raise HTTPException(403, "merchant mismatch")
        ok, why = svc.consume_mandate(mandate_id, b["merchant_id"], b["cart_hash"])
        if not ok:
            return JSONResponse({"ok": False, "reason": why}, status_code=409)
        return {"ok": True}

    @app.post("/internal/merchant-events")
    async def merchant_events(req: Request):
        caller = await require_service(req, s.service_shared_secret, ("merchant:",))
        ev = await req.json()
        if caller != f"merchant:{ev.get('merchant_id')}":
            raise HTTPException(403, "merchant mismatch")
        return await svc.merchant_event(ev)

    # ---------- ledger / audit ----------
    @app.get("/v1/ledger")
    async def ledger(org_id: str, member_id: str | None = None, period: str | None = None):
        entries = svc.ledger.entries(org_id=org_id, member_id=member_id, period=period)
        return {"entries": entries, "usage": svc.ledger.usage(org_id=org_id, member_id=member_id, period=period)}

    @app.get("/v1/ledger/export.csv")
    async def ledger_csv(org_id: str, period: str | None = None):
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["at", "period", "member", "merchant", "kind", "amount_gel", "request_id"])
        for e in svc.ledger.entries(org_id=org_id, period=period):
            w.writerow([e["at"], e["period"], svc.name(e["member_id"]), e["merchant_id"], e["kind"], fmt_gel(e["amount"]), e["request_id"]])
        return PlainTextResponse(buf.getvalue(), media_type="text/csv; charset=utf-8")

    @app.get("/v1/audit")
    async def audit(after_seq: int = 0, org_id: str | None = None, limit: int = 300):
        return {"events": svc.audit.list(after_seq, org_id, limit)}

    @app.get("/v1/audit/verify")
    async def audit_verify():
        return svc.audit.verify()

    @app.get("/v1/events/stream")
    async def events_stream(org_id: str | None = None, session_id: str | None = None):
        def match(ev: dict) -> bool:
            if ev.get("type") == "ping":
                return True
            if session_id and ev.get("session_id") != session_id:
                return False
            if org_id:
                o = ev.get("org_id") or (ev.get("event") or {}).get("org_id")
                return o in (org_id, None)
            return True

        async def gen():
            async for ev in svc.bus.subscribe(match):
                yield sse_format(ev)
        return EventSourceResponse(gen())

    # ---------- demo ----------
    @app.post("/v1/demo/reset")
    async def demo_reset():
        if not s.demo_mode:
            raise HTTPException(403, "demo mode disabled")
        return await reset_demo(svc)

    @app.post("/v1/demo/requests/{request_id}/close-veto-window")
    async def close_window(request_id: str):
        if not s.demo_mode:
            raise HTTPException(403, "demo mode disabled")
        return await svc.close_veto_window(request_id)

    app.mount("/", mcp_app)  # serves /mcp; mounted last
    return app


async def _json(req: Request) -> dict:
    try:
        b = await req.json()
        return b if isinstance(b, dict) else {}
    except Exception:
        return {}


async def reset_demo(svc: ControlService) -> dict[str, Any]:
    """Deterministic demo reset: bank, merchants, control state, seed data, saved cards."""
    s = get_settings()
    data = load_seed()
    def signed(body: dict) -> dict:
        raw = json_body(body)
        return {"content": raw, "headers": {**sign_headers(s.service_shared_secret, "control", raw), "content-type": "application/json"}}

    async with httpx.AsyncClient(timeout=5) as c:
        await c.post(f"{s.tbc_base_url}/mock/admin/reset")
        await c.post(f"{s.payments_url}/demo/reset")
        await c.post(f"{s.merchants_url}/demo/reset")
        registry = (await c.get(f"{s.merchants_url}/registry")).json()["merchants"]
        for org_id, rail in org_rails(data).items():
            await c.post(f"{s.payments_url}/v1/orgs/{org_id}/rail", **signed({"rail": rail}))
        for card in saved_cards(data):
            await c.post(f"{s.payments_url}/v1/cards", **signed({"org_id": card["org_id"], "shop": card["merchant_id"],
                                                                "ref": card["rec_id"], "rail": "tbc_mock"}))
        try:
            await c.post(f"{s.notifier_url}/v1/reset")
        except Exception:
            pass
    svc.store.clear()
    clock.reset()
    summary = seed(svc, data, registry)
    return {"ok": True, **summary}


app = create_app()

"""Gateway (port 8000): the single browser origin. Serves Pavle's pages (ported from Ojakhi) on top of Nika's backend.

    uvicorn gateway.app:app --port 8000

- /app    spender page (chat, voice, photo tiles)       -> adapter over the agent + Control
- /admin  sponsor/approver page (requests, settings)    -> adapter over Control + payments
- /console audit log with hash-chain verification, /lab demo control panel (localhost only)
- /media/*, /pay/return, /flitt/callback are proxied to merchants / payments. Nothing else is exposed.

Identity is a signed cookie set by the demo sign-in (/enter/user, /enter/admin; DEMO_MODE only, mock of TBC ID).
Browser-sent X-Demo-Member / X-Service headers are never forwarded: the gateway sets identity itself.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from common.config import PRODUCT_NAME, get_settings
from common.db import DocStore
from common.service_auth import json_body, sign_headers

from . import views as V
from .firewall import events_for_observer, lab_result

log = logging.getLogger("gateway")
HERE = Path(__file__).parent
PAGES = HERE / "pages"
COOKIE = {"user": "mandati_user", "admin": "mandati_admin", "observer": "mandati_observer"}
HOP = {"connection", "keep-alive", "transfer-encoding", "te", "upgrade", "proxy-authorization", "proxy-authenticate", "trailer",
       "host", "content-length", "content-encoding"}


def local_only(request: Request) -> bool:
    host = request.client.host if request.client else ""
    forwarded = any(h in request.headers for h in ("cf-connecting-ip", "x-forwarded-for", "cf-ray"))
    return host in ("127.0.0.1", "::1", "localhost", "testclient") and not forwarded


class Backend:
    """HTTP calls to the internal services. Tests can pass in-process transports."""

    def __init__(self, http: httpx.AsyncClient | None = None):
        self.s = get_settings()
        self.http = http or httpx.AsyncClient(timeout=httpx.Timeout(30, read=180))

    async def control(self, method: str, path: str, member: str | None = None, body: Any = None) -> Any:
        raw = json_body(body) if body is not None else b""
        headers = sign_headers(self.s.service_shared_secret, "gateway", raw, subject=member)  # signed identity, not a header
        if body is not None:
            headers["content-type"] = "application/json"
        r = await self.http.request(method, f"{self.s.control_url}{path}", content=raw or None, headers=headers)
        if r.status_code >= 400:
            try:
                msg = r.json().get("error") or r.json().get("detail")
            except Exception:
                msg = r.text
            raise HTTPException(r.status_code, {"message": str(msg)[:300]})
        return r.json()

    async def signed(self, method: str, url: str, body: dict | None = None) -> Any:
        raw = json_body(body) if body is not None else b""
        headers = sign_headers(self.s.service_shared_secret, "gateway", raw)
        if body is not None:
            headers["content-type"] = "application/json"
        r = await self.http.request(method, url, content=raw or None, headers=headers)
        if r.status_code >= 400:
            raise HTTPException(r.status_code, {"message": r.text[:300]})
        return r.json()

    async def product(self, merchant_id: str, product_id: str) -> dict:
        r = await self.http.get(f"{self.s.merchants_url}/{merchant_id}/products/{product_id}")
        return r.json() if r.status_code == 200 else {}

    async def registry(self) -> dict[str, str]:
        r = await self.http.get(f"{self.s.merchants_url}/registry")
        return {m["merchant_id"]: m.get("name_ka") or m.get("name") or m["merchant_id"] for m in r.json().get("merchants", [])}

    async def chat_stream(self, session_id: str, text: str):
        """The agent's turn as it happens (text deltas, tool steps, cards, done). KeyError if the session is unknown."""
        async with self.http.stream("POST", f"{self.s.agent_url}/v1/chat/sessions/{session_id}/messages", json={"text": text}) as r:
            if r.status_code == 404:
                raise KeyError(session_id)
            r.raise_for_status()
            try:
                async for line in r.aiter_lines():
                    if line.startswith("data:"):
                        try:
                            yield json.loads(line[5:])
                        except ValueError:
                            pass
            except httpx.HTTPError as e:
                yield {"type": "error", "message": f"agent stream ended: {type(e).__name__}"}

    async def chat(self, session_id: str, text: str) -> list[dict]:
        events: list[dict] = []
        async with self.http.stream("POST", f"{self.s.agent_url}/v1/chat/sessions/{session_id}/messages", json={"text": text}) as r:
            if r.status_code == 404:
                raise KeyError(session_id)
            r.raise_for_status()
            try:
                async for line in r.aiter_lines():
                    if line.startswith("data:"):
                        try:
                            events.append(json.loads(line[5:]))
                        except ValueError:
                            pass
            except httpx.HTTPError as e:  # stream cut: keep what arrived, say so
                events.append({"type": "error", "message": f"agent stream ended: {type(e).__name__}"})
        return events


def create_app(backend: Backend | None = None, store: DocStore | None = None) -> FastAPI:
    s = get_settings()
    be = backend or Backend()
    store = store or DocStore(s.data_path / "gateway.db")
    key = hashlib.sha256(("gateway-cookie|" + s.service_shared_secret).encode()).digest()
    products: dict[str, dict] = {}  # sku -> product detail (photo, delivery days); catalog snapshots don't change at runtime
    shop_names: dict[str, str] = {}

    app = FastAPI(title=f"{PRODUCT_NAME} gateway")
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    # ---------------------------------------------------------------- identity (demo sign-in, signed cookie)
    def sign(data: dict, *, observer: bool = False) -> str:
        raw = base64.urlsafe_b64encode(json.dumps(data, separators=(",", ":")).encode()).decode()
        message = ("observer|" if observer else "") + raw
        return raw + "." + hmac.new(key, message.encode(), hashlib.sha256).hexdigest()

    def unsign(tok: str | None, *, observer: bool = False) -> dict | None:
        if not tok or "." not in tok:
            return None
        raw, sig = tok.rsplit(".", 1)
        message = ("observer|" if observer else "") + raw
        if not hmac.compare_digest(sig, hmac.new(key, message.encode(), hashlib.sha256).hexdigest()):
            return None
        try:
            session = json.loads(base64.urlsafe_b64decode(raw.encode()))
            return None if observer and session.get("expires", 0) <= time.time() else session
        except ValueError:
            return None

    def who(request: Request, role: str, *, write: bool = False) -> dict:
        ses = unsign(request.cookies.get(COOKIE[role]))
        if not ses:
            raise HTTPException(401, {"message": "sign in"})
        if write and not hmac.compare_digest(request.headers.get("x-csrf", ""), ses["csrf"]):
            raise HTTPException(403, {"message": "CSRF check failed"})
        return ses

    @app.exception_handler(HTTPException)
    async def _http(_req, exc: HTTPException):
        d = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
        return JSONResponse({"detail": d}, status_code=exc.status_code)

    async def members() -> list[dict]:
        return [m | {"org_name": o["name"], "org_id": o["org_id"]} for o in (await be.control("GET", "/v1/orgs"))["orgs"] for m in o["members"]]

    @app.get("/enter/{role}", response_class=HTMLResponse)
    async def enter_page(role: str, request: Request):
        if role not in COOKIE:
            raise HTTPException(404, "unknown")
        if not s.demo_mode:
            return HTMLResponse("<p>Sign-in requires TBC ID (not part of the demo).</p>", status_code=403)
        want = {"spender"} if role == "user" else {"owner", "approver"}
        rows = "".join(
            f"""<form method="post" action="/enter/{role}" style="margin:0"><input type="hidden" name="member_id" value="{m['member_id']}">
            <button class="choice" type="submit"><span class="t"><b>{_esc(m['display_name'])}</b><small>{_esc(m['org_name'])} · {', '.join(m['roles'])}</small></span></button></form>"""
            for m in await members() if want & set(m["roles"]))
        title = "ვინ ყიდულობს?" if role == "user" else "ვინ ადასტურებს?"
        if role == "observer":
            return HTMLResponse(_page("Firewall", f'<main class="welcome"><div class="wcard"><img src="/static/icon.svg" width="48" alt=""><h1>Firewall</h1><p>აირჩიეთ ანგარიში გადახდების შესამოწმებლად.</p>{rows}</div></main>'))
        return HTMLResponse(_page(title, f"""<main class="welcome"><div class="wcard"><div class="logo" style="width:56px;height:56px"></div>
            <h1>{title}</h1><p class="sub">სადემონსტრაციო შესვლა (TBC ID-ის იმიტაცია, MOCK).</p><div class="sec">{rows}</div>
            <div class="wnav"><a class="btn soft" href="/" style="text-decoration:none">უკან</a></div></div></main>"""))

    @app.post("/enter/{role}")
    async def enter(role: str, request: Request):
        if role not in COOKIE or not s.demo_mode:
            raise HTTPException(403, "demo sign-in disabled")
        form = await request.form()
        mid = str(form.get("member_id") or "")
        m = next((x for x in await members() if x["member_id"] == mid), None)
        want = {"spender"} if role == "user" else {"owner", "approver"}
        if not m or not want & set(m["roles"]):
            raise HTTPException(403, "this member can't use that page")
        if role == "observer":
            resp = RedirectResponse("/security", status_code=303)
            token = sign({"org_id": m["org_id"], "expires": time.time() + 8 * 3600}, observer=True)
            resp.set_cookie(COOKIE[role], token, httponly=True, samesite="lax", max_age=8 * 3600)
            return resp
        resp = RedirectResponse("/app" if role == "user" else "/admin", status_code=303)
        resp.set_cookie(COOKIE[role], sign({"member_id": mid, "org_id": m["org_id"], "name": m["display_name"], "roles": m["roles"],
                                            "csrf": secrets.token_urlsafe(18)}), httponly=True, samesite="lax", max_age=8 * 3600)
        return resp

    @app.post("/logout/{role}")
    async def logout(role: str):
        resp = RedirectResponse(f"/enter/{role}" if role in COOKIE else "/", status_code=303)
        resp.delete_cookie(COOKIE.get(role, ""))
        return resp

    # ---------------------------------------------------------------- pages
    def page(name: str) -> HTMLResponse:
        return HTMLResponse((PAGES / name).read_text(encoding="utf-8"), headers={"cache-control": "no-store"})

    @app.get("/health")
    async def health():
        return {"ok": True, "service": "gateway"}

    @app.get("/")
    async def home():
        return page("home.html")

    @app.get("/app")
    async def user_page(request: Request):
        return page("user.html") if unsign(request.cookies.get(COOKIE["user"])) else RedirectResponse("/enter/user", status_code=303)

    @app.get("/admin")
    async def admin_page(request: Request):
        return page("admin.html") if unsign(request.cookies.get(COOKIE["admin"])) else RedirectResponse("/enter/admin", status_code=303)

    # ---------------------------------------------------------------- shared helpers
    async def names() -> dict[str, str]:
        if not shop_names:
            shop_names.update(await be.registry())
        return shop_names

    async def product_infos(reqs: list[dict]) -> dict[str, dict]:
        want = set()
        for r in reqs:
            for it in (r.get("cart") or {}).get("items", []):
                want.add((r["merchant_id"], it["product_id"]))
            for a in r.get("alternatives") or []:
                want.add((r["merchant_id"], a["product_id"]))
            if r.get("suggestion"):
                want.add((r["merchant_id"], r["suggestion"]["product_id"]))
        missing = [w for w in want if V.sku(*w) not in products]
        for (m, p), info in zip(missing, await asyncio.gather(*(be.product(m, p) for m, p in missing))):
            if info:
                products[V.sku(m, p)] = info
        return products

    def handled() -> set[str]:
        return {d["id"] for d in store.list("handled")}

    async def agent_session(member_id: str, *, fresh: bool = False) -> str:
        doc = store.get("agent_sessions", member_id)
        if doc and not fresh:
            return doc["session_id"]
        r = await be.http.post(f"{s.agent_url}/v1/chat/sessions", json={"member_id": member_id})
        if r.status_code >= 400:
            raise HTTPException(502, {"message": "agent unavailable"})
        sid = r.json()["session_id"]
        store.put("agent_sessions", member_id, {"session_id": sid})
        return sid

    async def chat(member_id: str, text: str) -> list[dict]:
        sid = await agent_session(member_id)
        try:
            events = await be.chat(sid, text)
        except KeyError:  # agent was reset: start over
            return await be.chat(await agent_session(member_id, fresh=True), text)
        if events and all(e.get("type") == "error" for e in events):
            # failed before the agent did anything (e.g. Control was reset under it): safe to retry once on a fresh session
            return await be.chat(await agent_session(member_id, fresh=True), text)
        return events

    def background(coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        task.add_done_callback(lambda t: t.exception() and log.warning("background chat failed: %s", t.exception()))

    # ---------------------------------------------------------------- User page adapter (/shop/api/*, /w/shopper/*)
    @app.get("/shop/api/info")
    async def shop_info(request: Request):
        ses = who(request, "user")
        try:
            voice = (await be.http.get(f"{s.agent_url}/v1/voice")).json().get("enabled", False)
        except Exception:
            voice = False
        try:
            tts = (await be.http.get(f"{s.agent_url}/v1/voice")).json().get("tts", False)
        except Exception:
            tts = False
        return {"csrf": ses["csrf"], "voice": voice, "tts": tts, "name": ses["name"]}

    @app.post("/shop/api/chat/stream")
    async def shop_chat_stream(request: Request):
        """Same turn as /shop/api/chat, streamed: `delta` / `break` while the agent writes (so the page can speak
        each sentence as soon as it is complete), then one `result` with the reply, cards and proposal."""
        ses = who(request, "user", write=True)
        text = str((await request.json()).get("text") or "").strip()[:2000]
        if not text:
            raise HTTPException(400, {"message": "empty"})
        sid = await agent_session(ses["member_id"])

        async def gen():
            events: list[dict] = []
            stream = be.chat_stream(sid, text)
            try:
                first = await stream.__anext__()
            except KeyError:  # agent was reset: start over on a fresh session
                stream = be.chat_stream(await agent_session(ses["member_id"], fresh=True), text)
                first = None
            except StopAsyncIteration:
                stream, first = None, None
            except httpx.HTTPError:
                stream, first = None, {"type": "error", "message": "agent unavailable"}

            async def all_events():
                if first is not None:
                    yield first
                if stream is not None:
                    async for e in stream:
                        yield e
            try:
                async for ev in all_events():
                    events.append(ev)
                    t = ev.get("type")
                    if t == "text_delta" and ev.get("text"):
                        yield sse({"type": "delta", "text": ev["text"]})
                    elif t == "text_break":
                        yield sse({"type": "break"})
                    elif t == "tool_started":
                        yield sse({"type": "working"})
            except (KeyError, httpx.HTTPError) as e:
                events.append({"type": "error", "message": type(e).__name__})
            yield sse({"type": "result", **turn_result(events, await names())})

        def sse(obj: dict) -> str:
            return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"
        return StreamingResponse(gen(), media_type="text/event-stream", headers={"cache-control": "no-store", "x-accel-buffering": "no"})

    @app.post("/shop/api/tts")
    async def shop_tts(request: Request):
        """One chunk of a reply -> streamed PCM from the agent's TTS (the browser never calls the provider)."""
        who(request, "user", write=True)
        text = str((await request.json()).get("text") or "").strip()[:1200]
        if not text:
            raise HTTPException(400, {"message": "empty"})
        req = be.http.build_request("POST", f"{s.agent_url}/v1/voice/speak/stream", json={"text": text},
                                    timeout=httpx.Timeout(60, connect=5))
        r = await be.http.send(req, stream=True)
        if r.status_code != 200:
            await r.aclose()
            raise HTTPException(502, {"message": "tts unavailable"})

        async def gen():
            try:
                async for c in r.aiter_raw():
                    yield c
            finally:
                await r.aclose()
        return StreamingResponse(gen(), media_type="audio/pcm",
                                 headers={"x-sample-rate": r.headers.get("x-sample-rate", "24000"), "cache-control": "no-store"})

    @app.post("/shop/api/chat")
    async def shop_chat(request: Request):
        ses = who(request, "user", write=True)
        text = str((await request.json()).get("text") or "").strip()[:2000]
        if not text:
            raise HTTPException(400, {"message": "empty"})
        events = await chat(ses["member_id"], text)
        return turn_result(events, await names())

    def turn_result(events: list[dict], shops: dict[str, str]) -> dict:
        cards = [e["card"] for e in events if e.get("type") == "card"]
        reply = next((e.get("text") for e in reversed(events) if e.get("type") == "done"), "") or ""
        if any(e.get("type") == "error" for e in events) and not reply:
            reply = "ბოდიში, ახლა ვერ ვპასუხობ. სცადეთ ცოტა ხანში."
        out_events: list[dict] = []
        decisions = [c for c in cards if c.get("type") == "decision"]
        if decisions:
            out_events.append({"type": "proposal", "proposal_id": decisions[-1].get("request_id")})
        opts = V.options_from_cards(cards, shops)
        if opts and not decisions:
            out_events.append({"type": "options", "items": opts})
        return {"reply": reply, "events": out_events,
                "proposal": {"proposal_id": decisions[-1].get("request_id"), "status": decisions[-1].get("decision")} if decisions else None}

    @app.post("/shop/api/choose")
    async def shop_choose(request: Request):
        """Tapping a tile is the spender's own choice: it goes to the agent as their words; the agent buys it."""
        ses = who(request, "user", write=True)
        b = await request.json()
        try:
            merchant, pid = V.split_sku(str(b.get("sku")))
        except ValueError:
            raise HTTPException(400, {"message": "bad sku"})
        qty = max(1, min(int(b.get("quantity") or 1), 10))
        info = await be.product(merchant, pid)
        alts = [V.split_sku(x)[1] for x in (b.get("alternatives") or [])[:3] if str(x).startswith(merchant + ":")]
        text = (f"{V.CHOICE_PREFIX} {info.get('title_ka', pid)} ({merchant}, product_id={pid}), {qty} ცალი. კი, ვიყიდოთ."
                + (f" შედარებული ალტერნატივები იმავე მაღაზიიდან: {', '.join(alts)}." if alts else ""))
        return turn_result(await chat(ses["member_id"], text), await names())

    @app.post("/shop/api/forget")
    async def shop_forget(request: Request):
        ses = who(request, "user", write=True)
        await agent_session(ses["member_id"], fresh=True)
        return {"ok": True}

    @app.post("/shop/api/stt")
    async def shop_stt(request: Request):
        who(request, "user", write=True)
        r = await be.http.post(f"{s.agent_url}/v1/voice/transcribe", content=await request.body(),
                               headers={"content-type": request.headers.get("content-type", "audio/webm")})
        return JSONResponse(r.json() if r.status_code == 200 else {"ok": False, "error": "voice_unavailable"})

    @app.get("/w/shopper/state")
    async def shopper_state(request: Request):
        ses = who(request, "user")
        allowance = await be.control("GET", f"/v1/members/{ses['member_id']}/allowance")
        own = [r for r in (await be.control("GET", f"/v1/requests?member_id={ses['member_id']}"))["requests"]
               if r.get("member_id") == ses["member_id"] and r.get("cart") and r.get("state") != "PROPOSED"]
        infos = await product_infos(own)
        h = handled()
        ready = bool(allowance.get("has_policy")) and onboarded(ses["org_id"])
        return {"ready": ready, "paused": allowance.get("paused", False), "proposals": [V.user_proposal(r, infos, h) for r in own]}

    @app.post("/w/shopper/p/{rid}/suggestion")
    async def shopper_suggestion(rid: str, request: Request):
        """Approve & suggest, spender side: accept -> the agent buys exactly the suggested item (already approved);
        keep -> the agent re-proposes the original, which needs a fresh approval."""
        ses = who(request, "user", write=True)
        r = await be.control("GET", f"/v1/requests/{rid}")
        sug = r.get("suggestion")
        if r.get("member_id") != ses["member_id"] or not sug or rid in handled():
            raise HTTPException(409, {"message": "ეს შეთავაზება აღარ არის აქტიური."})
        action = (await request.json()).get("action")
        store.put("handled", rid, {"id": rid, "action": action})
        if action == "accept":
            text = (f"ვეთანხმები შემოთავაზებულ ვარიანტს: {sug['title_ka']} ({r['merchant_id']}, product_id={sug['product_id']}, "
                    f"{sug['qty']} ცალი). იყიდე ზუსტად ეს.")
        else:
            first = (r.get("cart") or {}).get("items", [{}])[0]
            text = f"ჩემს არჩევანს ვტოვებ: {first.get('title_ka')} ({r['merchant_id']}, product_id={first.get('product_id')}, {first.get('qty', 1)} ცალი). გაუგზავნე ხელახლა დასადასტურებლად."
        background(chat(ses["member_id"], text))
        return {"ok": True}

    @app.post("/w/shopper/p/{rid}/option")
    async def shopper_option(rid: str, request: Request):
        """The spender picks one of the alternatives on a request that still waits for approval: the old request is
        withdrawn (nothing was charged) and the agent buys the chosen item, which goes through the rules afresh."""
        ses = who(request, "user", write=True)
        b = await request.json()
        r = await be.control("GET", f"/v1/requests/{rid}")
        if r.get("member_id") != ses["member_id"] or r.get("state") != "PENDING_APPROVAL":
            raise HTTPException(409, {"message": "ამ მოთხოვნის შეცვლა აღარ შეიძლება."})
        if b.get("current_hash") and b["current_hash"] != r.get("authority_hash"):
            raise HTTPException(409, {"message": "მოთხოვნა შეიცვალა. განაახლეთ გვერდი."})
        alts = r.get("alternatives") or []
        try:
            alt = alts[int(b.get("alt_index"))]
        except (TypeError, ValueError, IndexError):
            raise HTTPException(400, {"message": "unknown alternative"})
        items = (r.get("cart") or {}).get("items") or [{}]
        qty = int(items[0].get("qty", 1)) if len(items) == 1 else 1
        await be.control("POST", f"/v1/requests/{rid}/withdraw", ses["member_id"], {"reason": f"swapped for {alt['product_id']}"})
        # the others (including the item first asked for) stay comparable for the approver
        others = [items[0].get("product_id")] + [a["product_id"] for a in alts if a["product_id"] != alt["product_id"]]
        text = (f"{V.CHOICE_PREFIX} {alt.get('title_ka') or alt['product_id']} ({r['merchant_id']}, product_id={alt['product_id']}), {qty} ცალი. "
                f"წინა მოთხოვნა გავაუქმე, ამის ნაცვლად ეს ვიყიდოთ. კი, ვიყიდოთ."
                + (f" შედარებული ალტერნატივები იმავე მაღაზიიდან: {', '.join(x for x in others if x)}." if others else ""))
        return turn_result(await chat(ses["member_id"], text), await names())

    @app.post("/w/shopper/p/{rid}/{action}")
    async def shopper_other(rid: str, action: str, request: Request):
        who(request, "user", write=True)
        raise HTTPException(409, {"message": "ამას ასისტენტთან საუბარში დაადასტურებთ."})

    # ---------------------------------------------------------------- Admin page adapter (/admin/api/*)
    def onboarded(org_id: str) -> bool:
        d = store.get("onboarding", org_id)
        return True if d is None else bool(d.get("onboarded"))

    async def admin_state(ses: dict) -> dict:
        org_id = ses["org_id"]
        settings = await be.control("GET", f"/v1/orgs/{org_id}/settings")
        org = await be.control("GET", f"/v1/orgs/{org_id}")
        pol = next(iter(settings["policies"]), None)
        doc = pol["document"] if pol else {"budget": {"amount": 0}, "approval_rules": [], "categories": {}, "merchants": {}}
        limits, cat_limits = V.limits_from_policy(doc)
        from merchants.catalog import TAXONOMY
        allow = set((doc.get("categories") or {}).get("allow") or [])
        hidden = {"shoes"}  # duplicate label of footwear
        cats = [{"key": k, "label": ka, "description": en, "on": k in allow} for k, (ka, en) in TAXONOMY.items() if k not in hidden]
        shops = await names()
        allowed_shops = set((doc.get("merchants") or {}).get("allow") or [])
        spender = next((m for m in org["members"] if "spender" in m["roles"]), None)
        spent = 0.0
        if spender:
            a = await be.control("GET", f"/v1/members/{spender['member_id']}/allowance")
            b = a.get("budget") or {}
            spent = (int(b.get("spent_tetri", 0)) + int(b.get("pending_tetri", 0))) / 100
        try:
            pay = await be.http.get(f"{s.payments_url}/v1/orgs/{org_id}")
            pay = pay.json() if pay.status_code == 200 else {}
        except Exception:
            pay = {}
        enr = (pay.get("enrollment") or {}).get("status")
        card = "ACTIVE" if pay.get("cards") or enr == "ACTIVE" else ("PENDING" if enr == "PENDING" else "NONE")
        reqs = (await be.control("GET", f"/v1/requests?org_id={org_id}"))["requests"][:30]
        infos = await product_infos(reqs)
        h = handled()
        return {"onboarded": onboarded(org_id), "csrf": ses["csrf"], "me": {"name": ses["name"], "roles": ses["roles"]},
                "org": {"id": org_id, "name": org.get("name")}, "policy_id": pol["policy_id"] if pol else None,
                "policy_version": pol["version"] if pol else None, "paused": settings.get("paused", False),
                "categories": cats, "limits": limits, "category_limits": cat_limits, "spent": spent,
                "shops": [{"id": m, "name": shops.get(m, m), "on": m in allowed_shops} for m in org.get("merchants") or []],
                "standing": [{"item_id": x["item_id"], "label": x.get("label") or x["product_id"], "max_qty": x["max_qty"],
                              "max_price": x["max_unit_price"] / 100, "shop": shops.get(x["merchant_id"], x["merchant_id"])}
                             for x in doc.get("standing_items") or []],
                "rail": pay.get("rail"), "card": card,
                "requests": [V.admin_request(r, ses["member_id"], infos, shops, h) for r in reqs]}

    @app.get("/admin/api/state")
    async def admin_state_route(request: Request):
        return await admin_state(who(request, "admin"))

    async def apply_settings(ses: dict, b: dict) -> None:
        st = await be.control("GET", f"/v1/orgs/{ses['org_id']}/settings")
        pol = next(iter(st["policies"]), None)
        if not pol:
            raise HTTPException(404, {"message": "no policy"})
        try:
            changes = V.settings_changes(pol["document"], categories=b.get("categories") or [], shops=b.get("shops") or [],
                                         limits=b.get("limits") or {}, category_limits=b.get("category_limits") or {})
        except V.SettingsError as e:
            raise HTTPException(400, {"message": str(e)})
        await be.control("POST", f"/v1/orgs/{ses['org_id']}/settings", ses["member_id"], {"policy_id": pol["policy_id"], "changes": changes})

    @app.post("/admin/api/settings")
    async def admin_settings(request: Request):
        ses = who(request, "admin", write=True)
        await apply_settings(ses, await request.json())
        return await admin_state(ses)

    @app.post("/admin/api/setup")
    async def admin_setup(request: Request):
        """First-run wizard (Ojakhi onboarding). Identity check is a client-side MOCK; settings become a signed policy version."""
        ses = who(request, "admin", write=True)
        if "owner" not in ses["roles"]:
            raise HTTPException(403, {"message": "მხოლოდ სპონსორს შეუძლია დაყენება"})
        await apply_settings(ses, await request.json())
        store.put("onboarding", ses["org_id"], {"onboarded": True})
        return {"ok": True}

    @app.post("/admin/api/pause")
    async def admin_pause(request: Request):
        ses = who(request, "admin", write=True)
        b = await request.json()
        await be.control("POST", f"/v1/orgs/{ses['org_id']}/pause", ses["member_id"], {"paused": bool(b.get("paused"))})
        return await admin_state(ses)

    @app.post("/admin/api/standing/{item_id}/remove")
    async def admin_standing_remove(item_id: str, request: Request):
        ses = who(request, "admin", write=True)
        st = await be.control("GET", f"/v1/orgs/{ses['org_id']}/settings")
        pol = st["policies"][0]
        items = [x for x in pol["document"].get("standing_items") or [] if x["item_id"] != item_id]
        await be.control("POST", f"/v1/orgs/{ses['org_id']}/settings", ses["member_id"], {"policy_id": pol["policy_id"], "changes": {"standing_items": items}})
        return await admin_state(ses)

    @app.post("/admin/api/p/{rid}/standing")
    async def admin_standing_add(rid: str, request: Request):
        """Put the exact item of a paid request on the standing list (future identical orders go through automatically)."""
        ses = who(request, "admin", write=True)
        r = await be.control("GET", f"/v1/requests/{rid}")
        items = (r.get("cart") or {}).get("items") or []
        if r.get("org_id") != ses["org_id"] or len(items) != 1:
            raise HTTPException(400, {"message": "მხოლოდ ერთი ნივთის შეკვეთა"})
        it = items[0]
        st = await be.control("GET", f"/v1/orgs/{ses['org_id']}/settings")
        pol = st["policies"][0]
        cur = [x for x in pol["document"].get("standing_items") or [] if not (x["merchant_id"] == r["merchant_id"] and x["product_id"] == it["product_id"])]
        cur.append({"item_id": f"st_{r['merchant_id']}_{it['product_id']}"[:60], "merchant_id": r["merchant_id"], "product_id": it["product_id"],
                    "label": it["title_ka"][:60], "max_qty": int(it["qty"]), "max_unit_price": int(it["unit_price_tetri"] * 1.1), "min_interval_days": 7})
        await be.control("POST", f"/v1/orgs/{ses['org_id']}/settings", ses["member_id"], {"policy_id": pol["policy_id"], "changes": {"standing_items": cur}})
        return await admin_state(ses)

    @app.post("/admin/api/p/{rid}/approve")
    async def admin_approve(rid: str, request: Request):
        """Approve this exact request, or (with alt_index) approve & suggest one of the alternatives the agent compared."""
        ses = who(request, "admin", write=True)
        b = await request.json()
        r = await be.control("GET", f"/v1/requests/{rid}")
        if b.get("authority_hash") and b["authority_hash"] != r.get("authority_hash"):
            raise HTTPException(409, {"message": "მოთხოვნა შეიცვალა. განაახლეთ გვერდი."})
        if b.get("alt_index") is not None:
            alts = r.get("alternatives") or []
            i = int(b["alt_index"])
            if not 0 <= i < len(alts):
                raise HTTPException(400, {"message": "unknown alternative"})
            await be.control("POST", f"/v1/requests/{rid}/suggest", ses["member_id"], {"product_id": alts[i]["product_id"]})
            return {"ok": True, "suggested": alts[i]["product_id"]}
        v = await be.control("POST", f"/v1/requests/{rid}/approve", ses["member_id"], {})
        return {"ok": True, "state": v.get("state")}

    @app.post("/admin/api/p/{rid}/decline")
    async def admin_decline(rid: str, request: Request):
        ses = who(request, "admin", write=True)
        await be.control("POST", f"/v1/requests/{rid}/reject", ses["member_id"], {})
        return {"ok": True}

    @app.post("/admin/api/p/{rid}/veto")
    async def admin_veto(rid: str, request: Request):
        ses = who(request, "admin", write=True)
        await be.control("POST", f"/v1/requests/{rid}/veto", ses["member_id"], {})
        return {"ok": True}

    @app.post("/admin/api/card")
    async def admin_card(request: Request):
        """Add a TEST card: Flitt sandbox verification checkout (card 4444 5555 1111 6666); the rectoken stays in payments."""
        ses = who(request, "admin", write=True)
        if "owner" not in ses["roles"]:
            raise HTTPException(403, {"message": "მხოლოდ სპონსორს შეუძლია ბარათის დამატება"})
        e = await be.signed("POST", f"{s.payments_url}/v1/enrollments", {"org_id": ses["org_id"]})
        if not e.get("checkout_url"):
            raise HTTPException(502, {"message": "ბარათის დამატება ვერ მოხერხდა"})
        return {"checkout_url": e["checkout_url"]}

    # ---------------------------------------------------------------- console (audit chain)
    @app.get("/security")
    async def security(request: Request):
        session = unsign(request.cookies.get(COOKIE["observer"]), observer=True)
        return page("security.html") if session else RedirectResponse("/enter/observer", status_code=303)

    @app.get("/security/api/events")
    async def security_events(request: Request):
        org_id = observer_org(request)
        feed = await be.control("GET", f"/v1/audit?limit=500&org_id={org_id}")
        return JSONResponse({"events": events_for_observer(feed["events"], org_id)},
                            headers={"Cache-Control": "no-store"})

    def observer_org(request: Request) -> str:
        session = unsign(request.cookies.get(COOKIE["observer"]), observer=True)
        if not session:
            raise HTTPException(401, "Observer sign-in required")
        return session["org_id"]

    @app.get("/security/api/audit")
    async def observer_audit(request: Request):
        org_id = observer_org(request)
        feed = await be.control("GET", f"/v1/audit?limit=500&org_id={org_id}")
        records = [{key: row[key] for key in ("seq", "ts", "type", "hash")}
                   for row in feed["events"] if row.get("org_id") == org_id]
        return JSONResponse({"records": records[-100:][::-1]}, headers={"Cache-Control": "no-store"})

    @app.get("/security/api/audit/verify")
    async def observer_verify(request: Request):
        observer_org(request)
        result = await be.control("GET", "/v1/audit/verify")
        return JSONResponse({"verified": result["ok"]}, headers={"Cache-Control": "no-store"})

    @app.get("/security/api/lab/{case}")
    async def observer_lab(case: str, request: Request):
        observer_org(request)
        result = lab_result(case)
        if result is None:
            raise HTTPException(404, "Unknown scenario")
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.get("/console", response_class=HTMLResponse)
    async def console(request: Request):
        if not (unsign(request.cookies.get(COOKIE["admin"])) or local_only(request)):
            return RedirectResponse("/enter/admin", status_code=303)
        return page("console.html")

    @app.get("/console/api/audit")
    async def console_audit(request: Request):
        ses = unsign(request.cookies.get(COOKIE["admin"]))
        if not (ses or local_only(request)):
            raise HTTPException(401, {"message": "sign in"})
        org = f"&org_id={ses['org_id']}" if ses and not local_only(request) else ""
        events = await be.control("GET", f"/v1/audit?limit=200{org}")
        verify = await be.control("GET", "/v1/audit/verify")
        return {"events": events.get("events", events) if isinstance(events, dict) else events, "verify": verify}

    # ---------------------------------------------------------------- lab + proxies
    from .lab import build_lab
    app.include_router(build_lab(be, store, local_only, products))

    async def proxy(request: Request, url: str) -> Response:
        headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP and not k.lower().startswith(("x-demo-", "x-service"))}
        try:
            r = await be.http.request(request.method, url, headers=headers, content=await request.body(), follow_redirects=False)
        except httpx.HTTPError:
            return HTMLResponse("<p>Service not running. Start everything with <code>python -m scripts.dev up</code>.</p>", status_code=502)
        out = Response(r.content, status_code=r.status_code)
        for k, v in r.headers.multi_items():
            if k.lower() not in HOP:
                out.headers.append(k, v)
        return out

    @app.get("/media/{path:path}")
    async def media(path: str, request: Request):
        return await proxy(request, f"{s.merchants_url}/media/{path}")

    @app.api_route("/pay/return", methods=["GET", "POST"])
    async def pay_return(request: Request):
        q = ("?" + request.url.query) if request.url.query else ""
        return await proxy(request, f"{s.payments_url}/pay/return{q}")

    @app.post("/flitt/callback")
    async def flitt_callback(request: Request):
        return await proxy(request, f"{s.payments_url}/flitt/callback")

    app.state.store = store
    return app


def _esc(x: Any) -> str:
    import html
    return html.escape(str(x or ""))


def _page(title: str, body: str) -> str:
    return f"""<!doctype html><html lang="ka"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)}</title><link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700&family=Noto+Sans+Georgian:wght@400;500;600;700&display=swap" rel="stylesheet">
<link rel="stylesheet" href="/static/app.css"><link rel="icon" href="/static/icon.svg"></head><body>{body}</body></html>"""


app = create_app()

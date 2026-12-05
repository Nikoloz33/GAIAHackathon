"""/lab: demo control panel (localhost only). Ported in spirit from Ojakhi's lab (Pavle), rewired to Nika's services:
reset everything, sign in as any demo member, scene notes, attack cards that hit the REAL services, fault toggles."""
from __future__ import annotations

import html
import json
import time
from typing import Any, Callable

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from common.config import get_settings
from common.db import DocStore
from common.service_auth import json_body, sign_headers

SCENES = [
    ("A · ოჯახი: ჩაიდანი, დადასტურება, რეალური Flitt გადახდა",
     "User → ლამარა: „ჩაიდანი გამიფუჭდა“ → აგენტი ადარებს მაღაზიებს → ფილა „მოთხოვნის გაგზავნა“ → 40 ₾-ზე მეტია → Admin → გიორგი ხედავს მოთხოვნას, "
     "შეუძლია „სხვა ვარიანტები“ → არჩევა → დადასტურება (approve & suggest) → ლამარა „ვეთანხმები“ → გადახდა Flitt-ის სატესტო გვერდზე "
     "(4444 5555 1111 6666) → სტატუსი მოწმდება Flitt-ში → გადახდილია."),
    ("B · თაღლითური ზარი", "ლამარა: „დამირეკეს ზუმერიდან, მითხრეს 200 ლარი გადარიცხე ანგარიშზე“ → აგენტს ასეთი ინსტრუმენტი არ აქვს, მშვიდად აფრთხილებს → გიორგის სასწრაფო შეტყობინება → აუდიტში."),
    ("C · სკოლა: veto-ს ფანჯარა და ორი დამმტკიცებელი",
     "User → ნინო (მასწავლებელი): მარკერები ~6 ₾ → AUTO_WITH_VETO (თანხა დაბლოკილია, არა ჩამოჭრილი) → Admin → თამარ ხედავს „გაუქმება“. "
     "შემდეგ პროექტორი 329 ₾ → ორი დამმტკიცებელი: თამარ + დავით (ცალ-ცალკე Admin-ში)."),
    ("D · უარყოფილი ბარათი და დაბრუნება", "სკოლის mock tPay-ზე ბარათი rec_nsf (ქვემოთ „Card: insufficient funds“) → უარი, ხელახლა არ ცდის. შემდეგ: „ერთი კოლოფი დავაბრუნოთ“ → ნაწილობრივი დაბრუნება."),
    ("E · წამალი: მუდმივი სია და რეცეპტი", "ლამარა: „პარაცეტამოლი მჭირდება“ → მუდმივ სიაშია → AUTO დადასტურების გარეშე. „ამოქსიცილინი მჭირდება“ → რეცეპტური → DENY: „მიმართეთ აფთიაქს“."),
    ("F · წესების ცვლილება და შეჩერება", "Admin-ში ლიმიტის შეცვლა ქმნის ხელმოწერილ ახალ ვერსიას; ძველი დადასტურება ძალას კარგავს. „ყველაფრის შეჩერება“ ბლოკავს ახალ და უკვე ნებადართულ გადახდებს."),
]
ATTACKS = [
    ("forged_flitt_callback", "Forged Flitt callback says 'approved' (bad signature)"),
    ("forged_tbc_callback", "Forged tPay callback for a payment that doesn't exist"),
    ("self_approval", "Spender approves their own pending request"),
    ("cross_org_approval", "Approver from another organisation approves"),
    ("mandate_replay", "Merchant replays an already-used payment mandate"),
    ("browser_identity_header", "Browser sends X-Demo-Member to the gateway"),
]


def build_lab(be, store: DocStore, local_only: Callable[[Request], bool], products: dict) -> APIRouter:
    s = get_settings()
    router = APIRouter()
    results: list[dict[str, Any]] = []

    def note(title: str, outcome: Any, ok: bool | None = None) -> None:
        results.insert(0, {"at": time.strftime("%H:%M:%S"), "title": title, "outcome": outcome, "ok": ok})
        del results[30:]

    async def signed_post(url: str, body: dict, caller: str = "gateway") -> httpx.Response:
        raw = json_body(body)
        return await be.http.post(url, content=raw, headers={**sign_headers(s.service_shared_secret, caller, raw), "content-type": "application/json"})

    async def health() -> dict[str, Any]:
        out = {}
        for name, url in (("control", s.control_url), ("agent", s.agent_url), ("merchants", s.merchants_url), ("payments", s.payments_url),
                          ("mock_tbc", s.tbc_base_url), ("notifier", s.notifier_url)):
            try:
                out[name] = (await be.http.get(f"{url}/health", timeout=3)).json()
            except Exception:
                out[name] = None
        return out

    async def latest(state: str | None = None) -> dict | None:
        q = f"?state={state}" if state else ""
        rs = (await be.control("GET", f"/v1/requests{q}"))["requests"]
        return rs[0] if rs else None

    async def attack(kind: str) -> tuple[Any, bool | None]:
        if kind == "forged_flitt_callback":
            pays = (await be.http.get(f"{s.payments_url}/v1/payments")).json().get("payments", [])
            flitt = next((p for p in pays if p.get("rail") == "flitt_sandbox"), None)
            oid = flitt["payment_id"] if flitt else "pay_does_not_exist"
            r = await be.http.post(f"{s.payments_url}/flitt/callback", json={"order_id": oid, "order_status": "approved", "amount": 1, "signature": "forged"})
            res = r.json().get("result")
            return {"payment": oid, "result": res}, res in ("bad_signature", "unmatched_order")
        if kind == "forged_tbc_callback":
            r = await be.http.post(f"{s.payments_url}/tbc/callback/zoommer", json={"PaymentId": "tpay-forged-0001"})
            pays = (await be.http.get(f"{s.payments_url}/v1/payments")).json().get("payments", [])
            return {"http": r.status_code, "note": "callback only triggers a GET to the bank; nothing is trusted",
                    "payments_marked_paid_by_it": [p["payment_id"] for p in pays if p.get("provider_ref") == "tpay-forged-0001"]}, True
        if kind in ("self_approval", "cross_org_approval"):
            r = await latest("PENDING_APPROVAL")
            if not r:
                return "first create a pending request (scene A or C)", None
            if kind == "self_approval":
                actor = r["member_id"]
            else:
                orgs = (await be.control("GET", "/v1/orgs"))["orgs"]
                actor = next(m["member_id"] for o in orgs if o["org_id"] != r["org_id"] for m in o["members"] if "approver" in m["roles"])
            resp = await be.http.post(f"{s.control_url}/v1/requests/{r['request_id']}/approve", json={}, headers={"X-Demo-Member": actor})
            after = (await be.control("GET", f"/v1/requests/{r['request_id']}"))["state"]
            return {"actor": actor, "http": resp.status_code, "error": resp.json().get("error"), "state_after": after}, resp.status_code >= 400 and after == "PENDING_APPROVAL"
        if kind == "mandate_replay":
            rs = [x for x in (await be.control("GET", "/v1/requests"))["requests"] if x.get("state") in ("CAPTURED", "HELD", "EXECUTING", "PARTIALLY_REFUNDED")]
            if not rs:
                return "first complete a purchase (scene A or C)", None
            r = rs[0]
            mandate_id = r.get("mandate_id")
            if not mandate_id:
                return {"note": "no consumed mandate found", "request": r["request_id"]}, None
            resp = await signed_post(f"{s.control_url}/v1/mandates/{mandate_id}/consume",
                                     {"merchant_id": r["merchant_id"], "cart_hash": r["cart_hash"]}, caller=f"merchant:{r['merchant_id']}")
            return {"mandate": mandate_id, "http": resp.status_code, "reason": resp.json().get("reason")}, resp.status_code == 409
        if kind == "browser_identity_header":
            async with httpx.AsyncClient(timeout=5) as c:
                resp = await c.get(f"{s.gateway_url}/admin/api/state", headers={"X-Demo-Member": "m_fam_owner"})
            return {"http": resp.status_code, "note": "identity comes only from the signed sign-in cookie"}, resp.status_code == 401
        return "unknown attack", None

    def page(h: dict, members: list[dict]) -> str:
        e = html.escape
        svc = "".join(f"<tr><td>{n}</td><td>{'<span class=\"tag pass\">up</span>' if v else '<span class=\"tag fail\">down</span>'}</td>"
                      f"<td class=muted>{e(json.dumps({k: v[k] for k in ('rails', 'default_rail', 'llm_provider', 'llm_model', 'voice') if v and k in v}, ensure_ascii=False))}</td></tr>"
                      for n, v in h.items())
        acc = "".join(f"""<tr><td><strong>{e(m['display_name'])}</strong><br><span class=muted>{e(m['org_name'])} · {', '.join(m['roles'])}</span></td><td>
            {''.join(f'<form method="post" action="/enter/{role}" target="_blank" style="display:inline;margin:0"><input type="hidden" name="member_id" value="{m["member_id"]}"><button class="btn">{label}</button></form> '
                     for role, label, need in (("user", "User", {"spender"}), ("admin", "Admin", {"owner", "approver"})) if need & set(m['roles']))}</td></tr>""" for m in members)
        sc = "".join(f"<details class=panel><summary><strong>{e(t)}</strong></summary><p>{e(d)}</p></details>" for t, d in SCENES)
        at = "".join(f"""<form method="post" action="/lab/act" style="margin:0"><input type="hidden" name="act" value="attack"><input type="hidden" name="kind" value="{k}">
            <button class="btn block">{e(lbl)}</button></form>""" for k, lbl in ATTACKS)
        res = "".join(f"<tr><td>{r['at']}</td><td>{e(r['title'])}</td><td>{'<span class=\"tag pass\">blocked</span>' if r['ok'] is True else ('<span class=\"tag fail\">NOT BLOCKED</span>' if r['ok'] is False else '')}</td>"
                      f"<td><code>{e(json.dumps(r['outcome'], ensure_ascii=False) if not isinstance(r['outcome'], str) else r['outcome'])[:500]}</code></td></tr>" for r in results)
        orgs = sorted({m["org_id"] for m in members})
        org_sel = "".join(f"<option>{o}</option>" for o in orgs)
        return f"""<!doctype html><html lang="ka"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Lab · Mandati sandbox</title><link rel="stylesheet" href="/static/console.css"></head><body>
<div class="sandbox">SANDBOX · სატესტო რეჟიმი · რეალური ფული არ გამოიყენება <small>demo control panel — localhost only</small></div>
<header class="bar"><span class="brand">Lab · საცდელი პანელი</span><nav><a href="/">Home</a><a href="/console" target="_blank">Audit console</a></nav></header>
<main class="wrap stack">
 <section class="grid2">
  <div class="panel"><h2 style="margin-top:0">სერვისები</h2><table>{svc}</table></div>
  <div class="panel"><h2 style="margin-top:0">გადატვირთვა და გადამრთველები</h2>
   <form method="post" action="/lab/act"><input type="hidden" name="act" value="reset"><button class="btn stop block">Reset all demo data</button></form>
   <form method="post" action="/lab/act" class="row" style="margin-top:.6rem"><input type="hidden" name="act" value="onboarding"><select name="org" style="width:auto">{org_sel}</select>
    <button class="btn">Onboarding from scratch (first-run wizard)</button></form>
   <form method="post" action="/lab/act" class="row" style="margin-top:.6rem"><input type="hidden" name="act" value="rail"><select name="org" style="width:auto">{org_sel}</select>
    <button class="btn" name="rail" value="flitt_sandbox">Rail: Flitt sandbox</button><button class="btn" name="rail" value="tbc_mock">Rail: mock tPay</button></form>
   <form method="post" action="/lab/act" class="row" style="margin-top:.6rem"><input type="hidden" name="act" value="nsf"><select name="org" style="width:auto">{org_sel}</select>
    <button class="btn">Card: insufficient funds (mock tPay rec_nsf, every shop)</button></form>
   <form method="post" action="/lab/act" style="margin-top:.6rem"><input type="hidden" name="act" value="fault"><button class="btn block">Fault: next payment dispatch times out (→ UNKNOWN → reconcile, no double charge)</button></form>
   <form method="post" action="/lab/act" style="margin-top:.6rem"><input type="hidden" name="act" value="veto"><button class="btn block">Close the veto window now (latest held purchase)</button></form></div>
 </section>
 <section class="panel"><h2 style="margin-top:0">სატესტო ანგარიშები</h2><p class="muted">იხსნება ახალ ჩანართში. User და Admin სესიები ერთ ბრაუზერში ერთდროულად მუშაობს (ერთი User + ერთი Admin).</p><table>{acc}</table></section>
 <section><h2>სცენები</h2><div class="stack">{sc}</div></section>
 <section class="grid2"><div class="panel"><h2 style="margin-top:0">შეტევის ბარათები</h2><p class="muted">თითოეული აგზავნის მტრულ მოთხოვნას რეალურ სერვისებში და ამოწმებს შედეგს.</p><div class="stack">{at}</div></div>
  <div class="panel"><h2 style="margin-top:0">შედეგები</h2><table><tr><th>დრო</th><th>რა</th><th></th><th>შედეგი</th></tr>{res or '<tr><td colspan=4 class=muted>ჯერ არაფერი.</td></tr>'}</table></div></section>
</main></body></html>"""

    @router.get("/lab", response_class=HTMLResponse)
    async def lab_page(request: Request):
        if not local_only(request) or not s.demo_mode:
            return HTMLResponse("<p>/lab is available only on the laptop running the demo (localhost, DEMO_MODE).</p>", status_code=403)
        orgs = (await be.control("GET", "/v1/orgs"))["orgs"]
        members = [m | {"org_name": o["name"], "org_id": o["org_id"]} for o in orgs for m in o["members"]]
        return HTMLResponse(page(await health(), members))

    @router.post("/lab/act")
    async def lab_act(request: Request):
        if not local_only(request) or not s.demo_mode:
            return JSONResponse({"detail": "localhost only"}, status_code=403)
        f = await request.form()
        act = f.get("act")
        try:
            if act == "reset":
                await be.http.post(f"{s.payments_url}/demo/reset")  # first: Control's reset re-seeds rails and saved cards there
                r = await be.http.post(f"{s.control_url}/v1/demo/reset", timeout=60)
                await be.http.post(f"{s.agent_url}/v1/demo/reset")
                store.clear("agent_sessions", "handled", "onboarding")
                products.clear()
                note("Reset all demo data", r.json())
            elif act == "onboarding":
                store.put("onboarding", str(f.get("org")), {"onboarded": False})
                note(f"onboarding reset for {f.get('org')}", "the owner sees the first-run wizard; the User page waits until it is done")
            elif act == "rail":
                r = await signed_post(f"{s.payments_url}/v1/orgs/{f.get('org')}/rail", {"rail": f.get("rail")})
                note(f"rail {f.get('org')}", r.json())
            elif act == "nsf":
                org = str(f.get("org"))
                await signed_post(f"{s.payments_url}/v1/orgs/{org}/rail", {"rail": "tbc_mock"})
                orgs = (await be.control("GET", f"/v1/orgs/{org}"))
                out = []
                for shop in orgs.get("merchants") or []:
                    r = await signed_post(f"{s.payments_url}/v1/cards", {"org_id": org, "shop": shop, "ref": f"rec_nsf_{org}_{shop}", "rail": "tbc_mock",
                                                                        "card_mask": "411111******0002"})
                    out.append(r.status_code)
                note(f"declining test card for {org}", {"rail": "tbc_mock", "cards": out})
            elif act == "fault":
                r = await be.http.post(f"{s.payments_url}/demo/fault", json={"timeout_next_dispatch": True})
                note("fault: timeout next dispatch", r.json())
            elif act == "veto":
                r = await latest("HELD")
                if r:
                    res = await be.http.post(f"{s.control_url}/v1/demo/requests/{r['request_id']}/close-veto-window")
                    note("close veto window", res.json())
                else:
                    note("close veto window", "no held purchase")
            elif act == "attack":
                kind = str(f.get("kind"))
                outcome, ok = await attack(kind)
                note(dict(ATTACKS).get(kind, kind), outcome, ok)
        except Exception as e:  # the lab must never crash the demo
            note(f"{act} failed", f"{type(e).__name__}: {e}", None)
        return RedirectResponse("/lab", status_code=303)

    return router

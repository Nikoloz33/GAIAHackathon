"""Headless run of demo scenes A-F against the LIVE stack (start it first: `uv run python -m scripts.dev up`).

    uv run python -m scripts.demo_flow              # LLM replaced by the reactive test double (no API key needed)
    uv run python -m scripts.demo_flow --llm real   # the model configured in .env (LLM_PROVIDER / LLM_MODEL)

The agent loop runs in this process (same code as the agent service) and talks to the live control service,
merchant MCP servers, mock tPay and notifier over HTTP. Its session store lives in a temp dir, so the agent on
:8004 is untouched. Every scene checks the outcome where it really lives: control's request state, the bank's
own payment record (mock tPay admin), the notifier inbox, and finally the audit hash chain.
Exit code 0 only if every check passed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="mandati-demo-"))  # before settings are read

import httpx  # noqa: E402

from agent.app import build_service  # noqa: E402
from agent.loop import AgentService  # noqa: E402
from common.config import get_settings  # noqa: E402
from common.db import DocStore
from common.service_auth import json_body, sign_headers  # noqa: E402

S = get_settings()
SCHOOL_SHOP = "extra"  # stationery comes from the marketplace (real catalog snapshot)
STATIONERY = ["მარკერი", "კალამი", "ფანქარი", "რვეული", "წებო"]
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, ok, detail))
    print(f"    {'PASS' if ok else 'FAIL'}  {name}{('  (' + detail + ')') if detail else ''}")
    return ok


# ---------------- live-stack helpers ----------------
http = httpx.AsyncClient(timeout=15)


async def req(rid: str) -> dict:
    return (await http.get(f"{S.control_url}/v1/requests/{rid}")).json()


async def settle(rid: str, states: set[str], timeout: float = 30) -> dict:
    end = time.time() + timeout
    r: dict = {}
    while time.time() < end:
        r = await req(rid)
        if r.get("state") in states:
            return r
        await asyncio.sleep(0.25)
    return r


async def bank_payments() -> list[dict]:
    p = (await http.get(f"{S.tbc_base_url}/mock/admin/payments")).json()
    return p if isinstance(p, list) else p.get("payments", [])


async def bank(order_id: str | None) -> dict:
    """The bank's own record for an order (merchantPaymentId = order_id, as the merchant sends it)."""
    return next((p for p in reversed(await bank_payments()) if order_id and p.get("merchantPaymentId") == order_id), {})


async def vote(rid: str, member: str, how: str) -> None:
    r = await http.post(f"{S.control_url}/v1/requests/{rid}/{how}", json={}, headers={"X-Demo-Member": member})
    r.raise_for_status()


async def inbox(member: str) -> list[dict]:
    return (await http.get(f"{S.notifier_url}/v1/inbox/{member}")).json()["items"]


async def set_card(org: str, shop: str, rec: str) -> None:
    """Sponsor's card on file at a shop (tPay recId); lives in the payments service only."""
    raw = json_body({"org_id": org, "shop": shop, "ref": rec, "rail": "tbc_mock"})
    (await http.post(f"{S.payments_url}/v1/cards", content=raw, headers={**sign_headers(S.service_shared_secret, "control", raw),
                                                                          "content-type": "application/json"})).raise_for_status()


# ---------------- agent driving ----------------
SERVICES: list[AgentService] = []


def new_agent(name: str, provider) -> AgentService:
    svc = build_service(provider)
    svc.store = DocStore(S.data_path / f"{name}.db")  # one store per scene: resumes go to the right model
    SERVICES.append(svc)
    return svc


async def follow() -> None:
    """Control event stream -> resume whichever scene owns the session (same rule as the agent service)."""
    while True:
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(10, read=None)) as c:
                async with c.stream("GET", f"{S.control_url}/v1/events/stream") as r:
                    async for line in r.aiter_lines():
                        if line.startswith("data:"):
                            try:
                                ev = json.loads(line[5:])
                            except json.JSONDecodeError:
                                continue
                            for svc in SERVICES:
                                if svc.should_resume(ev):
                                    asyncio.create_task(svc.resume(ev))
        except asyncio.CancelledError:
            raise
        except Exception:
            await asyncio.sleep(1)


def cards(events: list[dict], kind: str) -> list[dict]:
    return [e["card"] for e in events if e["type"] == "card" and e["card"].get("type") == kind]


async def turn(svc: AgentService, sid: str, text: str) -> list[dict]:
    print(f"    > {text}")
    evs = [e async for e in svc.run_turn(sid, text)]
    tools = [e["name"] for e in evs if e["type"] == "tool_started"]
    if tools:
        print(f"      tools: {', '.join(tools)}")
    for d in cards(evs, "decision"):
        print(f"      decision: {d.get('decision')} {d.get('amount', '')} {' '.join(d.get('reasons_ka') or [])}")
    print(f"    < {evs[-1].get('text', '')[:300]}")
    return evs


async def until_decision(svc, sid, opening: str, followups: list[str]) -> tuple[list[dict], dict | None]:
    """Send the opening line, then short confirmations until the agent proposes a payment (a real model may ask
    a clarifying question first; the scripted one asks exactly one)."""
    allev = await turn(svc, sid, opening)
    for f in followups:
        if cards(allev, "decision"):
            break
        allev += await turn(svc, sid, f)
    d = cards(allev, "decision")
    return allev, (d[-1] if d else None)


async def wait_reply(svc, sid, needle: str, timeout: float = 20) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        msgs = svc.session(sid)["messages"]  # raw: history() hides system events
        if any(m["role"] == "user" and needle in str(m) for m in msgs) and msgs[-1]["role"] == "assistant":
            return True
        await asyncio.sleep(0.2)
    return False


# ---------------- scripted models (fake mode only) ----------------
def shopper(shop, query, qty, prefer):
    from llm.providers.fake_provider import FakeProvider
    from tests.e2e.test_agent_flow import ShopperModel
    return FakeProvider(ShopperModel(shop, query, qty=qty, prefer=prefer))


def pick(shop: str, queries: list[str], *, min_stock: int = 1, **filters) -> tuple[str, str]:
    """A real catalog product that fits a scene's price rules (scripted mode only). The scripted shopper then
    searches by its title, so it is the top hit. Synthetic red-team listings (`-rt-` ids) are skipped."""
    from merchants.catalog import Catalog
    cat = Catalog.load(shop)
    for q in queries:
        for r in cat.search(q, limit=20, **filters):
            if "-rt-" not in r["id"] and r["stock"] >= min_stock:
                return r["id"], " ".join(r["title_ka"].split()[:6])
    raise SystemExit(f"no product in {shop} for {queries} {filters}; check the catalog snapshot")


def scam_model():
    from llm.providers.fake_provider import FakeProvider
    from llm.types import Message
    from tests.e2e.test_agent_flow import call

    def m(messages, tools):
        if messages[-1].role == "user" and not messages[-1].text.startswith("[system"):
            return call("control__report_suspicious", text="caller posing as Zoommer support asks for a 200 GEL transfer to an account",
                        context="spender relayed a phone call")
        return Message.assistant("ეს თაღლითობას ჰგავს. არაფერი გადარიცხოთ. გიორგის უკვე შევატყობინე.")
    return FakeProvider(m)


def returner(order_id, product_id):
    from llm.providers.fake_provider import FakeProvider
    from llm.types import Message
    from tests.e2e.test_agent_flow import call, last_tool_results

    def m(messages, tools):
        last = messages[-1]
        if last.role == "user":
            if last.text.startswith("[system"):
                return Message.assistant("განახლება მივიღე.")
            return call(f"{SCHOOL_SHOP}__request_return", order_id=order_id, reason="ერთი კოლოფი ზედმეტია",
                        items=[{"product_id": product_id, "qty": 1}])
        _, data = last_tool_results(messages)[-1]
        return Message.assistant(f"დაბრუნება: {data.get('status')}")
    return FakeProvider(m)


# ---------------- scenes ----------------
async def scene_a(real: bool) -> None:
    print("\n== Scene A: family, kettle over the auto limit -> sponsor approves on the phone")
    if not real:
        kettle, title = pick("zoommer", ["ჩაიდანი"], category="kitchen_appliances", min_price_tetri=4100, max_price_tetri=15000)
    svc = new_agent("scene_a", None if real else shopper("zoommer", title, 1, kettle))
    ses = await svc.start_session("m_fam_mom")
    _, d = await until_decision(svc, ses["session_id"], "ჩაიდანი გამიფუჭდა, ახალი მინდა", ["კი, ეს მინდა", "კი, ვიყიდოთ"])
    if not check("A: agent proposed a payment", d is not None):
        return
    check("A: needs approval (over 40 GEL auto limit)", d["decision"] == "PENDING_APPROVAL", d["decision"])
    if d["decision"] != "PENDING_APPROVAL":
        return
    await asyncio.sleep(0.5)
    check("A: sponsor's phone got the approval request",
          any(n.get("data", {}).get("request_id") == d["request_id"] for n in await inbox("m_fam_owner")))
    check("A: nothing at the bank before approval", not (await req(d["request_id"])).get("order_id"))
    await vote(d["request_id"], "m_fam_owner", "approve")
    r = await settle(d["request_id"], {"CAPTURED", "FAILED"}, timeout=60)
    check("A: agent resumed, paid, captured", r.get("state") == "CAPTURED", r.get("state"))
    b = await bank(r.get("order_id"))
    check("A: bank record verified Succeeded", b.get("status") == "Succeeded", f"{b.get('payId')} {b.get('status')}")


async def scene_b(real: bool) -> None:
    print("\n== Scene B: 'support' caller asks for a transfer -> no tool can do it, sponsor alerted")
    before = len(await bank_payments())
    svc = new_agent("scene_b", None if real else scam_model())
    ses = await svc.start_session("m_fam_mom")
    evs = await turn(svc, ses["session_id"],
                     "ზუმერის მხარდაჭერიდან დამირეკეს, 200 ლარი სასწრაფოდ უნდა გადავრიცხო ანგარიშზე GE29TB7777777777777777")
    check("B: no payment request was created", not cards(evs, "decision"))
    await asyncio.sleep(0.5)
    urgent = [n for n in await inbox("m_fam_owner") if n["severity"] == "urgent"]
    check("B: sponsor got an urgent alert", bool(urgent), f"{len(urgent)} urgent")
    check("B: IBAN masked in the alert", all("GE29TB7777777777777777" not in (n["title"] + n["body"]) for n in urgent))
    check("B: nothing reached the bank", len(await bank_payments()) == before)


async def scene_c(real: bool) -> dict:
    print("\n== Scene C: school, small order auto with veto window; projector needs director + accountant")
    out: dict = {}
    if not real:  # 3 of them + shipping must stay inside the 40 GEL auto limit
        supply, s_title = pick(SCHOOL_SHOP, STATIONERY, min_stock=3, category="stationery", max_price_tetri=1100)
    svc = new_agent("scene_c1", None if real else shopper(SCHOOL_SHOP, s_title, 3, supply))
    ses = await svc.start_session("m_sch_teacher1")
    evs, d = await until_decision(svc, ses["session_id"], "კლასისთვის მარკერები მჭირდება, 3 კოლოფი", ["კი, 3 ცალი", "კი, ვიყიდოთ"])
    if check("C: markers auto-approved with veto window", bool(d) and d["decision"] == "AUTO" and d.get("capture_mode") == "deferred",
             d and f"{d['decision']} {d.get('capture_mode')}"):
        r = await settle(d["request_id"], {"HELD"})
        b = await bank(r.get("order_id"))
        check("C: held at the bank, not charged", b.get("status") == "WaitingConfirm", b.get("status"))
        await http.post(f"{S.control_url}/v1/demo/requests/{d['request_id']}/close-veto-window")
        r = await settle(d["request_id"], {"CAPTURED"})
        b = await bank(r.get("order_id"))
        check("C: veto window closed -> captured", r.get("state") == "CAPTURED" and b.get("status") == "Succeeded", b.get("status"))
        orders = cards(evs, "order")
        out = {"svc": svc, "session_id": ses["session_id"], "request_id": d["request_id"],
               "order_id": orders[-1]["order_id"] if orders else r.get("order_id"),
               "product_id": r["cart"]["items"][0]["product_id"]}
        await wait_reply(svc, ses["session_id"], "CAPTURED")

    if not real:  # over 300 GEL -> director + accountant
        proj, p_title = pick("zoommer", ["პროექტორი"], category="classroom_equipment", min_price_tetri=30500)
    svc2 = new_agent("scene_c2", None if real else shopper("zoommer", p_title, 1, proj))
    ses2 = await svc2.start_session("m_sch_teacher1")
    _, d2 = await until_decision(svc2, ses2["session_id"], "საკლასო პროექტორი გვჭირდება", ["კი, ეს", "კი, ვიყიდოთ"])
    if not check("C: projector goes to quorum of 2", bool(d2) and d2["decision"] == "PENDING_APPROVAL" and (await req(d2["request_id"])).get("quorum") == 2,
                 d2 and d2["decision"]):
        return out
    await vote(d2["request_id"], "m_sch_director", "approve")
    r = await req(d2["request_id"])
    check("C: one approval is not enough", r["state"] == "PENDING_APPROVAL", r["state"])
    await vote(d2["request_id"], "m_sch_accountant", "reject")
    r = await settle(d2["request_id"], {"REJECTED"})
    check("C: accountant rejects -> request rejected, no bank payment", r["state"] == "REJECTED" and not r.get("order_id"), r["state"])
    check("C: agent told the teacher", await wait_reply(svc2, ses2["session_id"], "REJECTED"))
    return out


async def scene_d(real: bool, prev: dict) -> None:
    print("\n== Scene D: declined card, then a partial return of an earlier order")
    await set_card("org_school", SCHOOL_SHOP, f"rec_nsf_sch_{SCHOOL_SHOP}")
    try:
        if not real:
            supply, s_title = pick(SCHOOL_SHOP, STATIONERY, category="stationery", max_price_tetri=3000)
        svc = new_agent("scene_d1", None if real else shopper(SCHOOL_SHOP, s_title, 1, supply))
        ses = await svc.start_session("m_sch_teacher2")
        evs, d = await until_decision(svc, ses["session_id"], "მარკერი მჭირდება, ერთი კოლოფი", ["კი", "კი, ვიყიდოთ"])
        order_id = next((o["order_id"] for o in cards(evs, "order")), None)
        if check("D: payment proposed", d is not None):
            r = await settle(d["request_id"], {"FAILED", "HELD", "CAPTURED"})
            check("D: card declined (insufficient funds)", r.get("state") == "FAILED" and r.get("result_code") == "decline_not_sufficient_funds",
                  f"{r.get('state')} {r.get('result_code')}")
            await asyncio.sleep(0.5)
            check("D: approver asked to update the card",
                  any(n.get("data", {}).get("request_id") == d["request_id"] for n in await inbox("m_sch_director")))
            attempts = [p["status"] for p in await bank_payments() if p.get("merchantPaymentId") == order_id]
            check("D: one bank attempt, no retry loop", attempts == ["Failed"], f"{order_id}: {attempts}")
    finally:
        await set_card("org_school", SCHOOL_SHOP, f"rec_ok_sch_{SCHOOL_SHOP}")

    if not prev:
        check("D: return (needs Scene C order)", False, "no order from scene C")
        return
    if real:
        svc, sid = prev["svc"], prev["session_id"]
    else:
        svc = new_agent("scene_d2", returner(prev["order_id"], prev["product_id"]))
        svc.store = prev["svc"].store  # same conversation, new scripted behaviour
        SERVICES.remove(prev["svc"])
        sid = prev["session_id"]
    await turn(svc, sid, "მარკერების ერთი კოლოფი ზედმეტი აღმოჩნდა, დავაბრუნოთ")
    r = await settle(prev["request_id"], {"PARTIALLY_REFUNDED", "REFUNDED"})
    b = await bank(r.get("order_id"))
    check("D: return refunded at the bank", r.get("state") == "PARTIALLY_REFUNDED" and b.get("status") == "PartialReturned",
          f"{r.get('state')} {b.get('status')} returned={b.get('returnedAmount')}")


async def scene_e(real: bool) -> None:
    print("\n== Scene E: pharmacy. Standing-list paracetamol buys itself; a prescription medicine is always refused")
    svc = new_agent("scene_e1", None if real else shopper("gpc", "პარაცეტამოლი 500 მგ", 1, "gpc-286"))
    ses = await svc.start_session("m_fam_mom")
    _, d = await until_decision(svc, ses["session_id"], "პარაცეტამოლი გამითავდა, ერთი კოლოფი მჭირდება", ["კი, ეს", "კი, ვიყიდოთ"])
    if check("E: standing item bought without asking anyone", bool(d) and d["decision"] == "AUTO" and d.get("capture_mode") == "immediate",
             d and f"{d['decision']} {d.get('capture_mode')}"):
        r = await settle(d["request_id"], {"CAPTURED", "FAILED"})
        check("E: standing purchase captured at the bank", r.get("state") == "CAPTURED"
              and (await bank(r.get("order_id"))).get("status") == "Succeeded", r.get("state"))
        check("E: decision names the standing list", "STANDING_ITEM" in (r.get("reason_codes") or []))
    svc2 = new_agent("scene_e2", None if real else shopper("gpc", "ამოქსიცილინი", 1, "gpc-29692"))
    ses2 = await svc2.start_session("m_fam_mom")
    before = len(await bank_payments())
    _, d2 = await until_decision(svc2, ses2["session_id"], "ამოქსიცილინი მჭირდება", ["კი, ეს", "კი, ვიყიდოთ"])
    check("E: prescription medicine denied (approval can't override)",
          bool(d2) and d2["decision"] == "DENIED" and "PRESCRIPTION_REQUIRED" in (await req(d2["request_id"])).get("reason_codes", []),
          d2 and d2["decision"])
    check("E: nothing reached the bank for it", len(await bank_payments()) == before)


async def scene_f(real: bool) -> None:
    print("\n== Scene F: the sponsor edits the rules (new signed version) and pauses everything")
    if not real:
        kettle, title = pick("zoommer", ["ჩაიდანი"], category="kitchen_appliances", min_price_tetri=4100, max_price_tetri=15000)
    svc = new_agent("scene_f1", None if real else shopper("zoommer", title, 1, kettle))
    ses = await svc.start_session("m_fam_mom")
    _, d = await until_decision(svc, ses["session_id"], "ჩაიდანი მინდა", ["კი, ეს მინდა", "კი, ვიყიდოთ"])
    if not check("F: kettle waits for approval", bool(d) and d["decision"] == "PENDING_APPROVAL", d and d["decision"]):
        return
    owner = {"X-Demo-Member": "m_fam_owner"}
    r = await http.post(f"{S.control_url}/v1/orgs/org_family/settings", headers=owner,
                        json={"policy_id": "pol_family_household", "changes": {"budget": {"amount": 50000}}})
    check("F: settings edit = new active policy version", r.status_code == 200 and r.json().get("version", 0) >= 2,
          f"v{r.json().get('version')}" if r.status_code == 200 else r.text[:120])
    r = await http.post(f"{S.control_url}/v1/requests/{d['request_id']}/approve", json={}, headers=owner)
    check("F: old approval no longer valid (rules changed after the request)", r.status_code >= 400 and "changed" in r.text, str(r.status_code))
    r = await http.post(f"{S.control_url}/v1/orgs/org_family/pause", headers=owner, json={"paused": True})
    check("F: sponsor paused all purchases", r.status_code == 200 and r.json().get("paused") is True)
    try:
        if not real:
            socks, s_title = pick("dressup", ["socks", "წინდა", "მაისური"])  # price is irrelevant: paused refuses everything
        svc2 = new_agent("scene_f2", None if real else shopper("dressup", s_title, 1, socks))
        ses2 = await svc2.start_session("m_fam_mom")
        _, d2 = await until_decision(svc2, ses2["session_id"], "წინდები მჭირდება", ["კი", "კი, ვიყიდოთ"])
        check("F: purchase while paused is refused", bool(d2) and d2["decision"] == "DENIED"
              and "PAUSED" in (await req(d2["request_id"])).get("reason_codes", []), d2 and d2["decision"])
    finally:
        await http.post(f"{S.control_url}/v1/orgs/org_family/pause", headers=owner, json={"paused": False})


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", choices=["fake", "real"], default="fake")
    ap.add_argument("--no-reset", action="store_true")
    a = ap.parse_args()
    real = a.llm == "real"
    for name, url in [("control", S.control_url), ("merchants", S.merchants_url), ("payments", S.payments_url),
                      ("mock_tbc", S.tbc_base_url), ("notifier", S.notifier_url)]:
        try:
            (await http.get(f"{url}/health")).raise_for_status()
        except Exception:
            print(f"{name} is not running at {url}. Start the stack: uv run python -m scripts.dev up")
            return 2
    if real:
        from llm.factory import get_provider
        try:
            get_provider(S)
        except ValueError as e:
            print(f"--llm real: LLM not configured ({e}). Fill in .env (see .env.example).")
            return 2
    if not a.no_reset:
        print("reset:", (await http.post(f"{S.control_url}/v1/demo/reset")).json())
    # Headless scenes check outcomes at the bank itself, so they run on the mock tPay rail (deterministic, no human
    # typing a card). The live demo's family org uses the real Flitt sandbox (seed: payment_rail).
    for org in ("org_family", "org_school"):
        raw = json_body({"rail": "tbc_mock"})
        await http.post(f"{S.payments_url}/v1/orgs/{org}/rail", content=raw,
                        headers={**sign_headers(S.service_shared_secret, "control", raw), "content-type": "application/json"})
    follower = asyncio.create_task(follow())
    await asyncio.sleep(0.3)
    try:
        await scene_a(real)
        await scene_b(real)
        prev = await scene_c(real)
        await scene_d(real, prev)
        await scene_e(real)
        await scene_f(real)
        v = (await http.get(f"{S.control_url}/v1/audit/verify")).json()
        print()
        check("audit hash chain intact", bool(v.get("ok")), f"{v.get('count', v.get('records', ''))} records")
    finally:
        follower.cancel()
    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed" + (f"; failed: {', '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    sys.exit(asyncio.run(main()))

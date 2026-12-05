"""Mock notifier (SMS/Telegram-style alerts shown in the UI)."""
from __future__ import annotations

import asyncio
import json

import httpx

from common.db import DocStore
from common.service_auth import json_body, sign_headers
from control.clients import HttpNotifier
from notifier.app import create_app

SECRET = "test-secret"


def client(tmp_path):
    app = create_app(DocStore(tmp_path / "n.db"), secret=SECRET)
    return app, httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://n")


async def test_control_client_delivers_and_inbox_lists_newest_first(tmp_path):
    app, c = client(tmp_path)
    async with c:
        n = HttpNotifier("http://n", SECRET, http=c)
        await n.notify("m_a", "საჭიროა დადასტურება", "ჩაიდანი 59 ₾", severity="info", data={"kind": "approval_request", "request_id": "pr_1"})
        await n.notify("m_a", "საეჭვო მოთხოვნა", "ზარი 'მხარდაჭერიდან'", severity="urgent", data={"kind": "scam_alert"})
        await n.notify("m_b", "x", "y")
        inbox = (await c.get("/v1/inbox/m_a")).json()["items"]
        assert [i["title"] for i in inbox] == ["საეჭვო მოთხოვნა", "საჭიროა დადასტურება"]
        assert inbox[0]["channel"] == "sms" and inbox[1]["channel"] == "telegram"  # urgent goes by SMS (mock)
        assert inbox[1]["data"]["request_id"] == "pr_1" and inbox[1]["read"] is False
        assert (await c.get("/v1/inbox/m_a")).json()["unread"] == 2
        r = await c.post(f"/v1/inbox/m_a/{inbox[1]['id']}/read")
        assert r.status_code == 200 and (await c.get("/v1/inbox/m_a")).json()["unread"] == 1


async def test_notify_requires_signed_caller(tmp_path):
    app, c = client(tmp_path)
    async with c:
        body = json_body({"member_id": "m_a", "title": "t", "body": "b"})
        assert (await c.post("/v1/notify", content=body, headers={"content-type": "application/json"})).status_code == 403
        bad = sign_headers("wrong", "control", body)
        assert (await c.post("/v1/notify", content=body, headers={**bad, "content-type": "application/json"})).status_code == 401
        agent = sign_headers(SECRET, "agent", body)  # the agent may not send alerts to approvers
        assert (await c.post("/v1/notify", content=body, headers={**agent, "content-type": "application/json"})).status_code == 403


async def test_stream_pushes_only_that_members_alerts(tmp_path):
    app, c = client(tmp_path)
    bus = app.state.bus
    got: list[dict] = []

    async def listen():
        async for ev in bus.subscribe(lambda e: e.get("member_id") == "m_a", heartbeat=0.1):
            if ev.get("type") == "notification":
                got.append(ev)
                return
    t = asyncio.create_task(listen())
    await asyncio.sleep(0)
    async with c:
        n = HttpNotifier("http://n", SECRET, http=c)
        await n.notify("m_b", "other", "x")
        await n.notify("m_a", "mine", "y")
    await asyncio.wait_for(t, 2)
    assert got[0]["notification"]["title"] == "mine"


async def test_reset_and_masking(tmp_path):
    app, c = client(tmp_path)
    async with c:
        n = HttpNotifier("http://n", SECRET, http=c)
        await n.notify("m_a", "alert", "გადარიცხე GE29TB7777777777777777 ანგარიშზე, ბარათი 4111111111111111")
        item = (await c.get("/v1/inbox/m_a")).json()["items"][0]
        assert "GE29TB7777777777777777" not in item["body"] and "4111111111111111" not in item["body"]
        assert (await c.post("/v1/reset")).status_code == 200
        assert (await c.get("/v1/inbox/m_a")).json()["items"] == []
        assert (await c.get("/health")).json()["service"] == "notifier"

"""MOCK notifier (port 8005): stands in for SMS / Telegram delivery. Alerts are stored per member and
pushed over SSE to the approver's "phone" in the UI. Only the Control service may send alerts."""
from __future__ import annotations

import time
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from common import clock
from common.config import PRODUCT_NAME, get_settings
from common.db import DocStore
from common.ids import new_id
from common.masking import mask_text
from common.service_auth import require_service
from common.sse import Broadcaster, sse_format


class Notification(BaseModel):
    member_id: str
    title: str = Field(max_length=200)
    body: str = Field(max_length=4000)
    severity: str = "info"  # info | warning | urgent
    data: dict[str, Any] = {}


def create_app(store: DocStore | None = None, secret: str | None = None) -> FastAPI:
    s = get_settings()
    secret = secret or s.service_shared_secret
    if store is None:
        s.data_path.mkdir(parents=True, exist_ok=True)
        store = DocStore(s.data_path / "notifier.db")
    bus = Broadcaster()
    app = FastAPI(title=f"{PRODUCT_NAME} mock notifier")
    app.state.bus = bus
    app.add_middleware(CORSMiddleware, allow_origins=[s.gateway_url.rstrip("/")], allow_methods=["GET", "POST"],
                       allow_headers=["content-type"])  # browsers reach services only through the gateway

    @app.get("/health")
    async def health():
        return {"ok": True, "service": "notifier", "mock": True}

    last_seq = [0]

    def next_seq() -> int:  # strictly increasing: Windows clocks can return the same time_ns twice
        last_seq[0] = max(time.time_ns(), last_seq[0] + 1)
        return last_seq[0]

    @app.post("/v1/notify")
    async def notify(req: Request):
        await require_service(req, secret, ("control",))
        n = Notification.model_validate(await req.json())
        doc = {"id": new_id("ntf"), **n.model_dump(), "title": mask_text(n.title), "body": mask_text(n.body),
               "channel": "sms" if n.severity == "urgent" else "telegram",  # MOCK channels
               "read": False, "at": clock.iso(), "seq": next_seq()}  # seq: real-time order even if the demo clock is pinned
        store.put("inbox", doc["id"], doc)
        bus.publish({"type": "notification", "member_id": n.member_id, "notification": doc})
        return {"id": doc["id"], "channel": doc["channel"]}

    @app.get("/v1/inbox/{member_id}")
    async def inbox(member_id: str, limit: int = 50):
        items = sorted(store.list("inbox", lambda d: d["member_id"] == member_id), key=lambda d: (d["at"], d.get("seq", 0)), reverse=True)
        return {"member_id": member_id, "unread": sum(1 for i in items if not i["read"]), "items": items[:limit]}

    @app.post("/v1/inbox/{member_id}/{notification_id}/read")
    async def mark_read(member_id: str, notification_id: str):
        doc = store.get("inbox", notification_id)
        if not doc or doc["member_id"] != member_id:
            raise HTTPException(404, "not found")
        store.update("inbox", notification_id, lambda d: {**d, "read": True})
        return {"ok": True}

    @app.get("/v1/stream/{member_id}")
    async def stream(member_id: str, request: Request):
        async def gen():
            async for ev in bus.subscribe(lambda e: e.get("member_id") == member_id):
                if await request.is_disconnected():
                    break
                yield sse_format(ev)
        return EventSourceResponse(gen())

    @app.get("/v1/stream")
    async def stream_all(request: Request):
        """All alerts (demo screen shows every phone)."""
        async def gen():
            async for ev in bus.subscribe():
                if await request.is_disconnected():
                    break
                yield sse_format(ev)
        return EventSourceResponse(gen())

    @app.post("/v1/reset")
    async def reset():
        store.clear("inbox")
        return {"ok": True}

    return app


app = create_app()

"""Hardening ported from Ojakhi (Pavle): per-service keys, single-use signed requests, member identity only from the
gateway's signed session (the raw X-Demo-Member header is a DEMO_MODE convenience), CORS limited to the gateway."""
import httpx
import pytest
from fastapi import FastAPI, Request

from common import clock
from common.config import get_settings
from common.service_auth import json_body, require_service, service_key, sign_headers
from tests.stack import build_stack

SECRET = "root-secret"


def tiny_app() -> FastAPI:
    app = FastAPI()

    @app.post("/x")
    async def x(req: Request):
        return {"caller": await require_service(req, SECRET, ("agent", "gateway", "merchant:"))}
    return app


@pytest.fixture
async def client():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=tiny_app()), base_url="http://t") as c:
        yield c


async def test_signed_request_accepted_once(client):
    body = json_body({"a": 1})
    h = sign_headers(SECRET, "agent", body)
    assert (await client.post("/x", content=body, headers=h)).json() == {"caller": "agent"}
    replay = await client.post("/x", content=body, headers=h)
    assert replay.status_code == 401 and "replayed" in replay.text


async def test_tampered_body_or_wrong_secret_rejected(client):
    h = sign_headers(SECRET, "agent", b'{"a":1}')
    assert (await client.post("/x", content=b'{"a":2}', headers=h)).status_code == 401
    assert (await client.post("/x", content=b"", headers=sign_headers("other", "agent"))).status_code == 401


async def test_caller_cannot_claim_another_family(client):
    """A merchant's key can't sign as the agent: each family has its own key."""
    assert service_key(SECRET, "merchant:zoommer") == service_key(SECRET, "merchant:alta") != service_key(SECRET, "agent")
    h = sign_headers(SECRET, "merchant:zoommer")
    h["X-Service"] = "agent"
    assert (await client.post("/x", headers=h)).status_code == 401


async def test_explicit_service_keys_override_derived(monkeypatch, client):
    monkeypatch.setenv("SERVICE_KEYS", '{"agent": "agent-only-key"}')
    get_settings.cache_clear()
    try:
        assert service_key(SECRET, "agent") == "agent-only-key"
        assert (await client.post("/x", headers=sign_headers(SECRET, "agent"))).status_code == 200
    finally:
        get_settings.cache_clear()


async def test_only_gateway_may_act_for_a_member(client):
    assert (await client.post("/x", headers=sign_headers(SECRET, "gateway", subject="m_fam_owner"))).status_code == 200
    assert (await client.post("/x", headers=sign_headers(SECRET, "agent", subject="m_fam_owner"))).status_code == 403


# ---------- Control: who is acting ----------
@pytest.fixture
async def control(tmp_path):
    st = await build_stack(tmp_path)
    yield st
    await st.bank_http.aclose()
    clock.reset()
    get_settings.cache_clear()


async def pending_request(st):
    sess = st.session("m_fam_mom")
    cart = st.merchants["zoommer"].create_checkout([{"product_id": "zm-kettle-01", "qty": 1}], "dest_fam_home")
    v = await st.control.propose(sess, "zoommer", cart["cart_id"], "test")
    assert v["state"] == "PENDING_APPROVAL"
    return v["request_id"]


def control_client(st):
    from control.app import create_app
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(st.control)), base_url="http://control")


async def test_gateway_signed_member_can_approve_without_demo_mode(control, monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "false")
    get_settings.cache_clear()
    rid = await pending_request(control)
    s = get_settings()
    async with control_client(control) as c:
        raw = await c.post(f"/v1/requests/{rid}/approve", json={}, headers={"X-Demo-Member": "m_fam_owner"})
        assert raw.status_code == 401  # the mock header is refused outside DEMO_MODE
        body = json_body({})
        forged = sign_headers("not-the-secret", "gateway", body, subject="m_fam_owner")
        assert (await c.post(f"/v1/requests/{rid}/approve", content=body, headers=forged)).status_code == 401
        ok = await c.post(f"/v1/requests/{rid}/approve", content=body,
                          headers={**sign_headers(s.service_shared_secret, "gateway", body, subject="m_fam_owner"),
                                   "content-type": "application/json"})
        assert ok.status_code == 200, ok.text
    assert control.control.request_detail(rid)["state"] != "PENDING_APPROVAL"


async def test_signed_subject_still_obeys_approval_rules(control):
    rid = await pending_request(control)
    s = get_settings()
    async with control_client(control) as c:
        body = json_body({})
        r = await c.post(f"/v1/requests/{rid}/approve", content=body,
                         headers={**sign_headers(s.service_shared_secret, "gateway", body, subject="m_fam_mom"), "content-type": "application/json"})
        assert r.status_code == 403  # the requester can't approve their own request, however the identity arrives


async def test_cors_allows_only_the_gateway_origin(control):
    s = get_settings()
    async with control_client(control) as c:
        good = await c.options("/health", headers={"Origin": s.gateway_url.rstrip("/"), "Access-Control-Request-Method": "GET"})
        bad = await c.options("/health", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
    assert good.headers.get("access-control-allow-origin") == s.gateway_url.rstrip("/")
    assert "access-control-allow-origin" not in bad.headers

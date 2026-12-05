"""Contract tests for the mock TBC tPay service (shape per CLAUDE.md Â§6 + developers.tbcbank.ge)."""
import asyncio

import httpx
import pytest

from common import clock
from mock_tbc.app import create_app

APIKEY = "test-apikey"
SECRET = "test-secret"


@pytest.fixture
async def env():
    clock.reset()
    callbacks: list[tuple[str, dict]] = []

    async def sink(url: str, body: dict) -> None:
        callbacks.append((url, body))

    app = create_app(api_key=APIKEY, client_secret=SECRET, callback_delay=0, processing_delay=0,
                     slow_seconds=0.05, timeout_seconds=0.05, callback_sender=sink, public_base="http://mock")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://mock") as c:
        # bank-side merchant settings ("dashboard"): default callback URL + saveCard enablement
        for cid in ("mock-zoommer", "mock-alta"):
            r = await c.post("/mock/admin/merchants", json={"client_id": cid, "callback_url": "http://merchant/cb", "save_card_enabled": cid == "mock-zoommer"})
            assert r.status_code == 200
        yield c, callbacks, app
    clock.reset()


async def token(c, client_id="mock-zoommer"):
    r = await c.post("/v1/tpay/access-token", headers={"apikey": APIKEY},
                     data={"client_id": client_id, "client_secret": SECRET})
    assert r.status_code == 200, r.text
    return {"apikey": APIKEY, "Authorization": f"Bearer {r.json()['access_token']}"}


async def wait_status(c, h, pay_id, statuses, tries=50):
    for _ in range(tries):
        r = await c.get(f"/v1/tpay/payments/{pay_id}", headers=h)
        if r.json()["status"] in statuses:
            return r.json()
        await asyncio.sleep(0.01)
    raise AssertionError(f"status never reached {statuses}: {r.json()['status']}")


def body(**kw):
    b = {"amount": {"currency": "GEL", "total": 149.90, "subTotal": 139.90, "tax": 0, "shipping": 10.0},
         "returnurl": "https://merchant.ge/return", "callbackUrl": "http://merchant/cb", "methods": [5],
         "merchantPaymentId": "ORDER-1", "description": "Kettle"}
    b.update(kw)
    return b


async def register_card(c, rec_id, client_id="mock-zoommer"):
    r = await c.post("/mock/admin/cards", json={"recId": rec_id, "client_id": client_id})
    assert r.status_code == 200


# ---------- auth ----------
async def test_token_rejects_bad_apikey_with_problem_json(env):
    c, _, _ = env
    r = await c.post("/v1/tpay/access-token", headers={"apikey": "nope"}, data={"client_id": "mock-zoommer", "client_secret": SECRET})
    assert r.status_code == 401
    assert r.headers["content-type"].startswith("application/problem+json")
    p = r.json()
    assert p["title"] == "Invalid Api Key" and p["status"] == 401 and p["systemCode"].startswith("tpay-access-token.401.")


async def test_token_bad_secret_is_400(env):
    c, _, _ = env
    r = await c.post("/v1/tpay/access-token", headers={"apikey": APIKEY}, data={"client_id": "mock-zoommer", "client_secret": "x"})
    assert r.status_code == 400


async def test_token_shape_and_expiry(env):
    c, _, _ = env
    r = await c.post("/v1/tpay/access-token", headers={"apikey": APIKEY}, data={"client_id": "mock-zoommer", "client_secret": SECRET})
    j = r.json()
    assert j["token_type"] == "Bearer" and j["expires_in"] == 86400 and j["access_token"]
    h = {"apikey": APIKEY, "Authorization": f"Bearer {j['access_token']}"}
    assert (await c.post("/v1/tpay/payments", headers=h, json=body())).status_code == 200
    clock.shift(86401)
    assert (await c.post("/v1/tpay/payments", headers=h, json=body(merchantPaymentId="O2"))).status_code == 401


async def test_endpoints_require_both_headers(env):
    c, _, _ = env
    h = await token(c)
    assert (await c.post("/v1/tpay/payments", headers={"apikey": APIKEY}, json=body())).status_code == 401
    assert (await c.post("/v1/tpay/payments", headers={"Authorization": h["Authorization"]}, json=body())).status_code == 401


# ---------- create / details ----------
async def test_create_payment_shape(env):
    c, _, _ = env
    h = await token(c)
    r = await c.post("/v1/tpay/payments", headers=h, json=body())
    j = r.json()
    assert r.status_code == 200
    assert j["status"] == "Created" and j["currency"] == "GEL" and j["amount"] == 149.90 and j["httpStatusCode"] == 200
    rels = {l["rel"]: l for l in j["links"]}
    assert rels["approval_url"]["method"] == "REDIRECT" and j["payId"] in rels["approval_url"]["uri"]
    assert rels["self"]["method"] == "GET"


@pytest.mark.parametrize("override", [
    {"description": "x" * 31},
    {"extra": "x" * 26},
    {"extra2": "x" * 53},
    {"amount": {"currency": "RUB", "total": 1}},
    {"amount": {"currency": "GEL", "total": 0}},
    {"methods": [99]},
    {"returnurl": None},
])
async def test_create_validation_problem_json(env, override):
    c, _, _ = env
    h = await token(c)
    r = await c.post("/v1/tpay/payments", headers=h, json=body(**override))
    assert r.status_code == 400
    assert r.json()["systemCode"].startswith("tpay-payments.400.")


async def test_create_is_idempotent_on_merchant_payment_id_mock_behaviour(env):
    c, _, _ = env
    h = await token(c)
    a = (await c.post("/v1/tpay/payments", headers=h, json=body())).json()
    b = (await c.post("/v1/tpay/payments", headers=h, json=body())).json()
    assert a["payId"] == b["payId"]


async def test_details_unknown_payment_404(env):
    c, _, _ = env
    h = await token(c)
    assert (await c.get("/v1/tpay/payments/tpay-nope", headers=h)).status_code == 404


async def test_other_merchant_cannot_read_payment(env):
    c, _, _ = env
    h1 = await token(c, "mock-zoommer")
    h2 = await token(c, "mock-alta")
    pid = (await c.post("/v1/tpay/payments", headers=h1, json=body())).json()["payId"]
    assert (await c.get(f"/v1/tpay/payments/{pid}", headers=h2)).status_code == 404


# ---------- checkout page ----------
async def test_checkout_page_pay_preauth_with_save_card(env):
    c, cbs, _ = env
    h = await token(c)
    pid = (await c.post("/v1/tpay/payments", headers=h, json=body(preAuth=True, saveCard=True))).json()["payId"]
    page = await c.get(f"/mock/checkout/{pid}")
    assert page.status_code == 200 and "149.90" in page.text
    assert (await c.post(f"/mock/checkout/{pid}/pay")).status_code in (200, 303)
    d = await wait_status(c, h, pid, {"WaitingConfirm"})
    assert d["recurringCard"]["recId"].startswith("rec_ok_")
    assert d["resultCode"] == "approved"
    await asyncio.sleep(0.02)
    assert ("http://merchant/cb", {"PaymentId": pid}) in cbs


async def test_save_card_requires_bank_enablement(env):
    c, _, _ = env
    h = await token(c, "mock-alta")
    r = await c.post("/v1/tpay/payments", headers=h, json=body(saveCard=True))
    assert r.status_code == 400


async def test_checkout_decline_and_expire(env):
    c, cbs, _ = env
    h = await token(c)
    p1 = (await c.post("/v1/tpay/payments", headers=h, json=body(merchantPaymentId="A"))).json()["payId"]
    await c.post(f"/mock/checkout/{p1}/decline")
    assert (await wait_status(c, h, p1, {"Failed"}))["resultCode"] == "decline_general"
    p2 = (await c.post("/v1/tpay/payments", headers=h, json=body(merchantPaymentId="B", expirationMinutes=1))).json()["payId"]
    clock.shift(61)
    assert (await c.get(f"/v1/tpay/payments/{p2}", headers=h)).json()["status"] == "Expired"


# ---------- execution (saved card) ----------
async def test_execution_preauth_ok_then_callback(env):
    c, cbs, _ = env
    h = await token(c)
    await register_card(c, "rec_ok_fam")
    r = await c.post("/v1/tpay/payments/execution", headers=h, json={
        "recId": "rec_ok_fam", "money": {"amount": 59.0, "currency": "GEL"}, "preAuth": True,
        "initiator": "merchant", "merchantPaymentId": "ord_1"})
    assert r.status_code == 200
    j = r.json()
    assert j["status"] in ("Processing", "WaitingConfirm") and j["recurringCard"]["recId"] == "rec_ok_fam"
    assert isinstance(j["links"], dict)
    d = await wait_status(c, h, j["payId"], {"WaitingConfirm"})
    assert d["initiator"] == "Merchant" and d["preAuth"] in ("true", "True", True)


@pytest.mark.parametrize("rec,code", [("rec_nsf_x", "decline_not_sufficient_funds"), ("rec_fraud_x", "decline_suspected_fraud"), ("rec_expired_x", "decline_expired_card")])
async def test_execution_declines(env, rec, code):
    c, cbs, _ = env
    h = await token(c)
    await register_card(c, rec)
    pid = (await c.post("/v1/tpay/payments/execution", headers=h, json={"recId": rec, "money": {"amount": 10, "currency": "GEL"}, "merchantPaymentId": rec})).json()["payId"]
    d = await wait_status(c, h, pid, {"Failed"})
    assert d["resultCode"] == code


async def test_execution_slow_card(env):
    c, _, _ = env
    h = await token(c)
    await register_card(c, "rec_slow_x")
    pid = (await c.post("/v1/tpay/payments/execution", headers=h, json={"recId": "rec_slow_x", "money": {"amount": 10, "currency": "GEL"}})).json()["payId"]
    assert (await c.get(f"/v1/tpay/payments/{pid}", headers=h)).json()["status"] == "Processing"
    await wait_status(c, h, pid, {"Succeeded"})


async def test_rec_id_belongs_to_the_merchant_that_saved_it(env):
    c, _, _ = env
    await register_card(c, "rec_ok_z", client_id="mock-zoommer")
    h_alta = await token(c, "mock-alta")
    r = await c.post("/v1/tpay/payments/execution", headers=h_alta, json={"recId": "rec_ok_z", "money": {"amount": 10, "currency": "GEL"}})
    assert r.status_code == 400


async def test_deleted_card_cannot_be_charged(env):
    c, _, _ = env
    h = await token(c)
    await register_card(c, "rec_ok_d")
    assert (await c.post("/v1/tpay/payments/rec_ok_d/delete", headers=h)).status_code == 200
    r = await c.post("/v1/tpay/payments/execution", headers=h, json={"recId": "rec_ok_d", "money": {"amount": 10, "currency": "GEL"}})
    assert r.status_code == 400


async def _held(c, h, amount=150.0, mpid="ord_h"):
    await register_card(c, "rec_ok_h")
    pid = (await c.post("/v1/tpay/payments/execution", headers=h, json={"recId": "rec_ok_h", "money": {"amount": amount, "currency": "GEL"}, "preAuth": True, "merchantPaymentId": mpid})).json()["payId"]
    await wait_status(c, h, pid, {"WaitingConfirm"})
    return pid


# ---------- completion ----------
async def test_completion_rules(env):
    c, _, _ = env
    h = await token(c)
    pid = await _held(c, h)
    assert (await c.post(f"/v1/tpay/payments/{pid}/completion", headers=h, json={"amount": 151})).status_code == 400
    r = await c.post(f"/v1/tpay/payments/{pid}/completion", headers=h, json={"amount": 120})
    j = r.json()
    assert r.status_code == 200 and j["status"] == "Succeeded" and j["amount"] == 150 and j["confirmedAmount"] == 120
    # single call only
    assert (await c.post(f"/v1/tpay/payments/{pid}/completion", headers=h, json={"amount": 10})).status_code == 400
    d = (await c.get(f"/v1/tpay/payments/{pid}", headers=h)).json()
    assert d["confirmedAmount"] == 120


async def test_completion_after_30_days_rejected(env):
    c, _, _ = env
    h = await token(c)
    pid = await _held(c, h)
    clock.shift(31 * 86400)
    h = await token(c)
    assert (await c.post(f"/v1/tpay/payments/{pid}/completion", headers=h, json={"amount": 10})).status_code == 400


# ---------- cancel / refund ----------
async def test_cancel_preauth_partial_rejected_full_void_ok(env):
    c, _, _ = env
    h = await token(c)
    pid = await _held(c, h)
    assert (await c.post(f"/v1/tpay/payments/{pid}/cancel", headers=h, json={"amount": 20})).status_code == 400
    assert (await c.post(f"/v1/tpay/payments/{pid}/cancel", headers=h, json={})).status_code == 200
    d = await wait_status(c, h, pid, {"Returned"})
    assert d["returnedAmount"] == 150


async def test_cancel_partial_once_per_transaction_day(env):
    c, _, _ = env
    h = await token(c)
    pid = await _held(c, h)
    await c.post(f"/v1/tpay/payments/{pid}/completion", headers=h, json={"amount": 100})
    assert (await c.post(f"/v1/tpay/payments/{pid}/cancel", headers=h, json={"amount": 20})).status_code == 200
    d = await wait_status(c, h, pid, {"PartialReturned"})
    assert d["returnedAmount"] == 20
    assert (await c.post(f"/v1/tpay/payments/{pid}/cancel", headers=h, json={"amount": 10})).status_code == 400
    clock.shift(86400)
    h = await token(c)
    assert (await c.post(f"/v1/tpay/payments/{pid}/cancel", headers=h, json={"amount": 10})).status_code == 200
    assert (await c.post(f"/v1/tpay/payments/{pid}/cancel", headers=h, json={"amount": 71})).status_code == 400  # exceeds remaining 70
    assert (await c.post(f"/v1/tpay/payments/{pid}/cancel", headers=h, json={"amount": 70})).status_code == 200
    d = await wait_status(c, h, pid, {"Returned"})
    assert d["returnedAmount"] == 100


async def test_cancel_created_payment_rejected(env):
    c, _, _ = env
    h = await token(c)
    pid = (await c.post("/v1/tpay/payments", headers=h, json=body())).json()["payId"]
    assert (await c.post(f"/v1/tpay/payments/{pid}/cancel", headers=h, json={})).status_code == 400


# ---------- mock scenarios ----------
async def test_scenario_500_creates_nothing(env):
    c, _, _ = env
    h = await token(c)
    r = await c.post("/v1/tpay/payments", headers={**h, "X-Mock-Scenario": "500"}, json=body())
    assert r.status_code == 500
    assert (await c.get("/mock/admin/payments")).json()["payments"] == []


async def test_scenario_timeout_then_retry_returns_same_payment(env):
    c, _, _ = env
    h = await token(c)
    await register_card(c, "rec_ok_t")
    req = {"recId": "rec_ok_t", "money": {"amount": 10, "currency": "GEL"}, "merchantPaymentId": "ord_t"}
    with pytest.raises(asyncio.TimeoutError):  # client gives up; bank already processed it
        await asyncio.wait_for(c.post("/v1/tpay/payments/execution", headers={**h, "X-Mock-Scenario": "timeout"}, json=req), 0.01)
    await asyncio.sleep(0.1)
    again = (await c.post("/v1/tpay/payments/execution", headers=h, json=req)).json()
    assert len((await c.get("/mock/admin/payments")).json()["payments"]) == 1
    assert again["payId"] == (await c.get("/mock/admin/payments")).json()["payments"][0]["payId"]


@pytest.mark.parametrize("scenario,expected", [("duplicate_callback", 2), ("no_callback", 0)])
async def test_callback_scenarios(env, scenario, expected):
    c, cbs, _ = env
    h = await token(c)
    await register_card(c, "rec_ok_s")
    pid = (await c.post("/v1/tpay/payments/execution", headers={**h, "X-Mock-Scenario": scenario}, json={"recId": "rec_ok_s", "money": {"amount": 10, "currency": "GEL"}})).json()["payId"]
    await wait_status(c, h, pid, {"Succeeded"})
    await asyncio.sleep(0.2)
    assert len([x for x in cbs if x[1] == {"PaymentId": pid}]) == expected


async def test_admin_payments_lists_bank_state(env):
    c, _, _ = env
    h = await token(c)
    await c.post("/v1/tpay/payments", headers=h, json=body())
    j = (await c.get("/mock/admin/payments")).json()
    assert j["mock"] is True and len(j["payments"]) == 1
    assert (await c.post("/mock/admin/reset")).status_code == 200
    assert (await c.get("/mock/admin/payments")).json()["payments"] == []

"""Payments service over the Flitt sandbox rail, with a fake Flitt transport (no network).

Ported in spirit from Ojakhi's payments tests (Pavle): signatures, sandbox guard, persist-first, UNKNOWN never
resent, refunds confirmed only by the provider's cumulative reversal amount, callbacks only trigger a status query.
"""
from __future__ import annotations

import hashlib
import json

import httpx
import pytest

from common.db import DocStore
from payments.rails.base import RailUnknown
from payments.rails.flitt import (FLITT_SANDBOX_MERCHANT_ID, FlittClient, FlittRail, SandboxRefused, flitt_signature,
                                  flitt_verify)
from payments.service import PaymentsError, PaymentsService


class FakeFlitt:
    """Just enough of pay.flitt.com: checkout/url, recurring, status, capture, reverse (preauth aware)."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.orders: dict[str, dict] = {}
        self.decline = False
        self.timeout_paths: set[str] = set()
        self.bad_signature = False

    def count(self, path: str) -> int:
        return sum(1 for p, _ in self.calls if p == path)

    def signed(self, data: dict) -> httpx.Response:
        data = dict(data)
        data["signature"] = "bad" if self.bad_signature else flitt_signature("test", data)
        return httpx.Response(200, json={"response": data})

    def pay(self, oid: str, *, decline: bool = False) -> None:
        """The payer finishes the hosted page with a test card."""
        o = self.orders[oid]
        o["order_status"] = "declined" if decline else "approved"
        if decline:
            o["response_code"] = "1037"

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        data = json.loads(request.content)["request"]
        assert flitt_verify("test", data) and data["merchant_id"] == FLITT_SANDBOX_MERCHANT_ID
        path = request.url.path.removeprefix("/api")
        self.calls.append((path, data))
        if path in self.timeout_paths:
            raise httpx.ReadTimeout("simulated", request=request)
        oid = data["order_id"]
        if path in ("/checkout/url", "/recurring"):
            self.orders[oid] = {"order_id": oid, "merchant_id": FLITT_SANDBOX_MERCHANT_ID, "amount": data["amount"],
                                "currency": data["currency"], "order_status": "created", "reversal_amount": 0,
                                "preauth": data.get("preauth", "N"), "capture_status": None, "masked_card": "444455XXXXXX6666",
                                "response_status": "success"}
            if path == "/checkout/url":
                if data.get("verification") == "Y":
                    self.orders[oid]["rectoken"] = "rt_secret_token"
                return httpx.Response(200, json={"response": {"response_status": "success", "checkout_url": f"https://pay.flitt.com/c/{oid}"}})
            self.orders[oid]["order_status"] = "declined" if self.decline else "approved"
            if self.decline:
                self.orders[oid]["response_code"] = "1037"
            return self.signed(self.orders[oid])
        o = self.orders.get(oid)
        if o is None:
            return httpx.Response(200, json={"response": {"response_status": "failure", "error_message": "Order not found"}})
        if path == "/status/order_id":
            return self.signed(o)
        if path == "/capture/order_id":
            o["capture_status"] = "captured"
            o["capture_amount"] = data["amount"]
            return self.signed({"order_id": oid, "response_status": "success", "capture_status": "captured"})
        if path == "/reverse/order_id":
            o["reversal_amount"] = o["reversal_amount"] + int(data["amount"])
            if o["reversal_amount"] >= o["amount"]:
                o["order_status"] = "reversed"
            return self.signed({"order_id": oid, "response_status": "success", "reverse_status": "approved"})
        raise AssertionError(path)


@pytest.fixture
def env(tmp_path):
    fake = FakeFlitt()
    http = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    rail = FlittRail(FlittClient(http=http), callback_url="https://x/flitt/callback", return_url="https://x/pay/return")
    notified: list[tuple[str, str]] = []

    async def notify(shop, pid):
        notified.append((shop, pid))

    svc = PaymentsService(DocStore(tmp_path / "p.db"), {"flitt_sandbox": rail}, default_rail="flitt_sandbox", notify=notify)
    return svc, fake, notified


async def create(svc, order="ord_1", amount=5900, preauth=True):
    return await svc.create(shop="zoommer", org_id="org_family", order_id=order, amount_tetri=amount, description="kettle",
                            preauth=preauth)


def test_signature_known_vector():
    p = {"order_id": "x1", "merchant_id": 1549901, "order_desc": "d", "currency": "GEL", "amount": 100, "empty": ""}
    assert flitt_signature("test", p) == hashlib.sha1(b"test|100|GEL|1549901|d|x1").hexdigest()
    p["signature"] = flitt_signature("test", p)
    assert flitt_verify("test", p)
    p["amount"] = 999
    assert not flitt_verify("test", p)


@pytest.mark.parametrize("creds", [(1549901, "production"), (1234567, "test"), ("1549901", "test")])
def test_sandbox_guard_refuses_other_credentials(creds):
    with pytest.raises(SandboxRefused):
        FlittClient(*creds)


async def test_hosted_checkout_awaits_payer_then_held_then_captured(env):
    svc, fake, notified = env
    v = await create(svc)
    assert v["status"] == "AWAITING_PAYER" and v["approval_url"].startswith("https://pay.flitt.com/")
    assert fake.calls[0][1]["preauth"] == "Y"
    fake.pay(v["payment_id"])
    v = await svc.refresh(v["payment_id"], notify=True)
    assert v["status"] == "HELD" and notified == [("zoommer", v["payment_id"])]
    v = await svc.capture(v["payment_id"])
    assert v["status"] == "PAID" and v["confirmed_tetri"] == 5900


async def test_saved_card_preauth_and_void(env):
    svc, fake, _ = env
    svc.save_card("org_family", "zoommer", "rt_abc", "444455XXXXXX6666")
    v = await create(svc)
    assert v["mode"] == "saved_card" and v["status"] == "HELD"
    rec_call = next(d for p, d in fake.calls if p == "/recurring")
    assert rec_call["rectoken"] == "rt_abc" and rec_call["preauth"] == "Y"
    v = await svc.void(v["payment_id"])
    assert v["status"] == "VOIDED"


async def test_card_ref_never_leaves_the_service(env):
    svc, *_ = env
    svc.save_card("org_family", "zoommer", "rt_super_secret", "444455XXXXXX6666")
    assert "rt_super_secret" not in json.dumps(svc.cards_for("org_family"))
    v = await create(svc)
    assert "rt_super_secret" not in json.dumps(v)


async def test_decline_is_failed_with_code(env):
    svc, fake, _ = env
    svc.save_card("org_family", "zoommer", "rt_abc")
    fake.decline = True
    v = await create(svc)
    assert v["status"] == "FAILED" and v["result_code"] == "1037"


async def test_timeout_is_unknown_never_resent_then_reconciled(env):
    svc, fake, _ = env
    svc.save_card("org_family", "zoommer", "rt_abc")
    svc.fault_timeout_next = True  # the provider got it, our side "timed out"
    fake.timeout_paths.add("/status/order_id")  # and the provider can't be read for a while
    v = await create(svc)
    assert v["status"] == "UNKNOWN"
    await svc.reconcile()
    assert svc._rec(v["payment_id"])["status"] == "UNKNOWN"
    fake.timeout_paths.clear()
    await svc.reconcile()
    assert fake.count("/recurring") == 1  # never re-dispatched
    assert svc._rec(v["payment_id"])["status"] == "HELD"


async def test_create_is_idempotent_per_order(env):
    svc, fake, _ = env
    a = await create(svc)
    b = await create(svc)
    assert a["payment_id"] == b["payment_id"] and fake.count("/checkout/url") == 1


async def test_bad_provider_signature_is_never_paid(env):
    svc, fake, _ = env
    svc.save_card("org_family", "zoommer", "rt_abc")
    fake.bad_signature = True
    v = await create(svc)
    assert v["status"] == "UNKNOWN"


async def test_refund_confirmed_by_cumulative_reversal_and_bounded(env):
    svc, fake, _ = env
    svc.save_card("org_family", "zoommer", "rt_abc")
    v = await create(svc, amount=9000, preauth=False)
    assert v["status"] == "PAID"
    r = await svc.refund(v["payment_id"], 3000)
    assert r["status"] == "PARTIALLY_REFUNDED" and r["returned_tetri"] == 3000 and r["refund"]["status"] == "REFUNDED"
    with pytest.raises(PaymentsError, match="exceeds"):
        await svc.refund(v["payment_id"], 7000)
    r = await svc.refund(v["payment_id"], 6000)
    assert r["status"] == "REFUNDED" and fake.count("/reverse/order_id") == 2


async def test_refund_unknown_stays_pending_and_is_not_resent(env):
    svc, fake, _ = env
    svc.save_card("org_family", "zoommer", "rt_abc")
    v = await create(svc, amount=5000, preauth=False)
    fake.timeout_paths.add("/reverse/order_id")
    r = await svc.refund(v["payment_id"], 2000)
    assert r["refund"]["status"] == "PENDING"
    with pytest.raises(PaymentsError, match="still being confirmed"):
        await svc.refund(v["payment_id"], 1000)
    assert fake.count("/reverse/order_id") == 1


async def test_callback_bad_signature_ignored_good_one_only_triggers_status(env):
    svc, fake, notified = env
    v = await create(svc)
    fake.pay(v["payment_id"])
    forged = {"order_id": v["payment_id"], "order_status": "approved", "amount": 5900, "signature": "bad"}
    assert await svc.handle_flitt_callback(forged) == "bad_signature"
    assert notified == []
    good = {"order_id": v["payment_id"], "order_status": "approved"}
    good["signature"] = flitt_signature("test", good)
    n_status = fake.count("/status/order_id")
    assert await svc.handle_flitt_callback(good) == "status_checked"
    assert fake.count("/status/order_id") == n_status + 1  # state came from the status query, not the callback
    assert svc._rec(v["payment_id"])["status"] == "HELD"


async def test_enrollment_saves_rectoken_for_the_org(env):
    svc, fake, _ = env
    e = await svc.enroll("org_family")
    assert e["status"] == "PENDING" and e["checkout_url"].startswith("https://")
    fake.orders[e["enrollment_id"]]["order_status"] = "approved"
    e = await svc.refresh_enrollment(e["enrollment_id"])
    assert e["status"] == "ACTIVE"
    assert svc.card("org_family", "extra")["ref"] == "rt_secret_token"  # one Flitt merchant: card valid at every shop


async def test_status_mismatch_is_unknown_not_paid(env):
    svc, fake, _ = env
    svc.save_card("org_family", "zoommer", "rt_abc")
    v = await create(svc)
    fake.orders[v["payment_id"]]["amount"] = 1  # provider says a different amount
    with pytest.raises(RailUnknown):
        await svc.rails["flitt_sandbox"].status(svc._rec(v["payment_id"]))

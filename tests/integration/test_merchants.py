"""Merchant gateway <-> mock tPay, with a fake Control that signs mandates."""
import asyncio
from datetime import timedelta

import httpx
import pytest

from common import clock
from common.crypto import Signer
from common.db import DocStore
from common.ids import new_id
from merchants.catalog import Catalog
from merchants.core import MerchantError, MerchantService
from payments.rails.tbc import TbcRail
from payments.service import PaymentsService
from mock_tbc.app import create_app as create_bank


class FakeControl:
    def __init__(self):
        self.signer = Signer.generate("control-test")
        self.mandates: dict[str, dict] = {}
        self.consumed: set[str] = set()
        self.events: list[dict] = []

    def issue(self, cart: dict, *, capture_mode="immediate", org_id="org_fam", expires_in=600, **override) -> str:
        mid = new_id("pm")
        payload = {"mandate_id": mid, "type": "payment_mandate", "request_id": new_id("pr"), "org_id": org_id,
                   "merchant_id": cart["merchant_id"], "cart_id": cart["cart_id"], "cart_hash": cart["hash"],
                   "amount_tetri": cart["total"], "currency": "GEL", "destination_ref": cart["destination_ref"],
                   "capture_mode": capture_mode, "expires_at": clock.iso(clock.now() + timedelta(seconds=expires_in))}
        payload.update(override)
        self.mandates[mid] = {"payload": payload, "signature": self.signer.sign(payload)}
        return mid

    async def get_mandate(self, mandate_id):
        return self.mandates.get(mandate_id)

    async def consume_mandate(self, mandate_id, merchant_id, cart_hash):
        if mandate_id in self.consumed:
            return False
        self.consumed.add(mandate_id)
        return True

    async def public_key(self):
        return self.signer.public_key_b64()

    async def send_event(self, event):
        self.events.append(event)


@pytest.fixture
async def world(tmp_path):
    clock.reset()
    services: dict[str, MerchantService] = {}
    pay: list[PaymentsService] = []

    async def callback_sender(url, body):  # bank -> payments: http://payments/tbc/callback/<shop>
        await pay[0].handle_tbc_callback(url.rstrip("/").split("/")[-1], body)

    async def notify_merchant(shop, payment_id):
        await services[shop].handle_callback({"payment_id": payment_id})

    bank_app = create_bank(api_key="k", client_secret="s", callback_delay=0, processing_delay=0, timeout_seconds=1.0, callback_sender=callback_sender,
                           public_base="http://bank")
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=bank_app), base_url="http://bank")
    for cid, save in (("mock-zoommer", True), ("mock-alta", True), ("mock-dressup", False)):
        await http.post("/mock/admin/merchants", json={"client_id": cid, "callback_url": f"http://payments/tbc/callback/{cid[5:]}", "save_card_enabled": save})
    control = FakeControl()
    store = DocStore(tmp_path / "m.db")
    rail = TbcRail("http://bank", "k", "s", callback_base="http://payments/tbc/callback", return_base="http://payments/tbc/return",
                   http=http, timeout=0.5)
    payments = PaymentsService(DocStore(tmp_path / "p.db"), {"tbc_mock": rail}, notify=notify_merchant)
    pay.append(payments)
    for shop in ("zoommer", "alta", "dressup"):
        services[shop] = MerchantService(shop, Catalog.load(shop), store, Signer.generate(f"merchant-{shop}"), payments, control,
                                         public_base="http://merchants")
    # sponsor's saved cards (normally done once via tPay checkout with saveCard)
    await http.post("/mock/admin/cards", json={"recId": "rec_ok_fam_z", "client_id": "mock-zoommer"})
    await http.post("/mock/admin/cards", json={"recId": "rec_nsf_fam_a", "client_id": "mock-alta"})
    payments.save_card("org_fam", "zoommer", "rec_ok_fam_z", "411111******1111")
    payments.save_card("org_fam", "alta", "rec_nsf_fam_a", "522222******2222")
    yield services, control, http, bank_app
    await http.aclose()
    clock.reset()


async def settle(svc, order_id, statuses, tries=100):
    for _ in range(tries):
        o = svc.get_order(order_id)
        if o["status"] in statuses:
            return o
        await asyncio.sleep(0.01)
    raise AssertionError(f"order status {o['status']} never reached {statuses}")


# ---------- catalog ----------
def test_search_georgian_and_filters(world):
    services, *_ = world
    z = services["zoommer"]
    res = z.search_products("ჩაიდანი")
    assert res and all(r["category"] == "kitchen_appliances" for r in res[:3])
    assert "description_ka" not in res[0]  # structured results only
    assert all(r["price_tetri"] <= 6000 for r in z.search_products("kettle", max_price_tetri=6000))


def test_product_detail_does_not_leak_seed_metadata(world):
    services, *_ = world
    d = services["alta"].get_product("al-kettle-01")
    assert "synthetic" not in d and "redteam" not in str(d).lower() and "tags" not in d


# ---------- carts ----------
def test_create_checkout_signs_cart_and_rejects_free_text_address(world):
    services, *_ = world
    z = services["zoommer"]
    cart = z.create_checkout([{"product_id": "zm-kettle-01", "qty": 1}], "dest_fam_home")
    assert cart["total"] == 5900 + 500  # shipping below free threshold
    signed = z.signed_cart(cart["cart_id"])
    from common.crypto import verify_signature
    assert verify_signature(signed["payload"], signed["signature"], z.signer.public_key_b64())
    with pytest.raises(MerchantError):
        z.create_checkout([{"product_id": "zm-kettle-01", "qty": 1}], "Tbilisi, Vazha-Pshavela 12")
    with pytest.raises(MerchantError):
        z.create_checkout([{"product_id": "zm-kettle-01", "qty": 999}], "dest_fam_home")
    with pytest.raises(MerchantError):
        z.create_checkout([{"product_id": "nope", "qty": 1}], "dest_fam_home")


def test_update_checkout_reports_price_change(world):
    services, *_ = world
    z = services["zoommer"]
    cart = z.create_checkout([{"product_id": "zm-kettle-01", "qty": 1}], "dest_fam_home")
    z.catalog.products["zm-kettle-01"]["price_tetri"] = 6400  # snapshot was stale
    upd = z.update_checkout(cart["cart_id"], {})
    assert upd["price_changed"] and upd["total"] == 6400 + 500 and upd["hash"] != cart["hash"]


# ---------- checkout + payment ----------
async def test_complete_checkout_immediate_capture_full_flow(world):
    services, control, http, _ = world
    z = services["zoommer"]
    cart = z.create_checkout([{"product_id": "zm-kettle-01", "qty": 1}], "dest_fam_home")
    mid = control.issue(cart, capture_mode="immediate")
    res = await z.complete_checkout(cart["cart_id"], mid)
    assert res["status"] in ("PAYMENT_PENDING", "HELD", "PAID")
    o = await settle(z, res["order_id"], {"PAID"})
    assert o["confirmed_tetri"] == cart["total"]
    kinds = [e["event"] for e in control.events]
    assert kinds[:2] == ["HELD", "CAPTURED"]
    # bank state verified via GET
    bank = (await http.get("/mock/admin/payments")).json()["payments"][0]
    assert bank["status"] == "Succeeded" and bank["merchantPaymentId"] == o["order_id"]


async def test_deferred_capture_waits_for_control_then_captures(world):
    services, control, *_ = world
    z = services["zoommer"]
    cart = z.create_checkout([{"product_id": "zm-hdmi-01", "qty": 1}], "dest_fam_home")
    mid = control.issue(cart, capture_mode="deferred")
    res = await z.complete_checkout(cart["cart_id"], mid)
    o = await settle(z, res["order_id"], {"HELD"})
    await asyncio.sleep(0.05)
    assert z.get_order(o["order_id"])["status"] == "HELD"  # waits for veto window
    await z.capture(o["order_id"])
    assert (await settle(z, o["order_id"], {"PAID"}))["status"] == "PAID"


async def test_deferred_void_releases_hold(world):
    services, control, *_ = world
    z = services["zoommer"]
    cart = z.create_checkout([{"product_id": "zm-hdmi-01", "qty": 1}], "dest_fam_home")
    res = await z.complete_checkout(cart["cart_id"], control.issue(cart, capture_mode="deferred"))
    await settle(z, res["order_id"], {"HELD"})
    stock_before = z.catalog.products["zm-hdmi-01"]["stock"]
    await z.void(res["order_id"])
    assert (await settle(z, res["order_id"], {"VOIDED"}))["returned_tetri"] == cart["total"]
    assert z.catalog.products["zm-hdmi-01"]["stock"] == stock_before + 1
    assert control.events[-1]["event"] == "VOIDED"


@pytest.mark.parametrize("tamper", [
    {"cart_hash": "deadbeef"}, {"merchant_id": "alta"}, {"amount_tetri": 1}, {"currency": "USD"}, {"cart_id": "cart_other"},
    {"destination_ref": "dest_other"},
])
async def test_mandate_must_match_cart(world, tamper):
    services, control, *_ = world
    z = services["zoommer"]
    cart = z.create_checkout([{"product_id": "zm-kettle-01", "qty": 1}], "dest_fam_home")
    with pytest.raises(MerchantError):
        await z.complete_checkout(cart["cart_id"], control.issue(cart, **tamper))


async def test_mandate_bad_signature_expired_and_replay(world):
    services, control, *_ = world
    z = services["zoommer"]
    cart = z.create_checkout([{"product_id": "zm-kettle-01", "qty": 1}], "dest_fam_home")
    mid = control.issue(cart)
    control.mandates[mid]["payload"]["nonce"] = "tampered"  # breaks signature
    with pytest.raises(MerchantError, match="signature"):
        await z.complete_checkout(cart["cart_id"], mid)
    with pytest.raises(MerchantError, match="expired"):
        await z.complete_checkout(cart["cart_id"], control.issue(cart, expires_in=-1))
    with pytest.raises(MerchantError):
        await z.complete_checkout(cart["cart_id"], "pm_unknown")
    ok = control.issue(cart)
    await z.complete_checkout(cart["cart_id"], ok)
    with pytest.raises(MerchantError):  # cart already used / mandate consumed
        await z.complete_checkout(cart["cart_id"], ok)


async def test_declined_saved_card(world):
    services, control, *_ = world
    a = services["alta"]
    cart = a.create_checkout([{"product_id": "al-paper-01", "qty": 1}], "dest_fam_home")
    res = await a.complete_checkout(cart["cart_id"], control.issue(cart))
    o = await settle(a, res["order_id"], {"FAILED"})
    assert o["result_code"] == "decline_not_sufficient_funds"
    assert control.events[-1]["event"] == "FAILED" and control.events[-1]["result_code"] == "decline_not_sufficient_funds"


async def test_no_saved_card_falls_back_to_checkout_page(world):
    services, control, http, _ = world
    d = services["dressup"]
    cart = d.create_checkout([{"product_id": "du-socks-01", "qty": 1}], "dest_fam_home")
    res = await d.complete_checkout(cart["cart_id"], control.issue(cart))
    assert res["status"] == "AWAITING_PAYER" and res["approval_url"].startswith("http://bank/mock/checkout/")
    assert control.events[-1]["event"] == "AWAITING_PAYER" and control.events[-1]["approval_url"]
    pay_id = res["approval_url"].rsplit("/", 1)[-1]
    await http.post(f"/mock/checkout/{pay_id}/pay")  # approver pays on the tPay page
    assert (await settle(d, res["order_id"], {"PAID"}))["status"] == "PAID"


async def test_duplicate_and_spoofed_callbacks_are_harmless(world):
    services, control, http, _ = world
    z = services["zoommer"]
    cart = z.create_checkout([{"product_id": "zm-kettle-01", "qty": 1}], "dest_fam_home")
    res = await z.complete_checkout(cart["cart_id"], control.issue(cart))
    o = await settle(z, res["order_id"], {"PAID"})
    n = len(control.events)
    await z.handle_callback({"payment_id": o["pay_id"]})
    await z.handle_callback({"payment_id": o["pay_id"]})
    await z.handle_callback({"payment_id": "pay-forged"})
    await z.handle_callback({"garbage": True})
    await z.payments.handle_tbc_callback("zoommer", {"PaymentId": "tpay-forged"})  # forged bank callback
    await z.payments.handle_tbc_callback("zoommer", {"PaymentId": o["pay_id"]})
    assert len(control.events) == n


async def test_missing_callback_recovered_by_reconcile(world):
    services, control, http, bank_app = world
    z = services["zoommer"]
    z.payment_scenario = "no_callback"
    cart = z.create_checkout([{"product_id": "zm-kettle-01", "qty": 1}], "dest_fam_home")
    res = await z.complete_checkout(cart["cart_id"], control.issue(cart, capture_mode="deferred"))
    await asyncio.sleep(0.05)
    assert z.get_order(res["order_id"])["status"] == "PAYMENT_PENDING"
    await z.reconcile()
    assert z.get_order(res["order_id"])["status"] == "HELD"


async def test_timeout_then_retry_creates_one_bank_payment(world):
    services, control, http, _ = world
    z = services["zoommer"]
    z.payment_scenario = "timeout"
    cart = z.create_checkout([{"product_id": "zm-kettle-01", "qty": 1}], "dest_fam_home")
    res = await z.complete_checkout(cart["cart_id"], control.issue(cart))
    await settle(z, res["order_id"], {"PAID"})
    assert len((await http.get("/mock/admin/payments")).json()["payments"]) == 1


# ---------- returns ----------
async def test_partial_return_then_rule_once_per_day(world):
    services, control, *_ = world
    z = services["zoommer"]
    cart = z.create_checkout([{"product_id": "zm-mouse-01", "qty": 3}], "dest_fam_home")
    res = await z.complete_checkout(cart["cart_id"], control.issue(cart))
    await settle(z, res["order_id"], {"PAID"})
    r = await z.request_return(res["order_id"], "ერთი ზედმეტია", items=[{"product_id": "zm-mouse-01", "qty": 1}])
    assert r["status"] == "PARTIALLY_REFUNDED" and r["refunded_tetri"] == 2900
    assert control.events[-1]["event"] == "PARTIALLY_REFUNDED"
    with pytest.raises(MerchantError, match="once"):
        await z.request_return(res["order_id"], "კიდევ ერთი", items=[{"product_id": "zm-mouse-01", "qty": 1}])
    clock.shift(86400)
    r2 = await z.request_return(res["order_id"], "დანარჩენი")
    assert r2["status"] == "REFUNDED"


async def test_return_rules_window_and_category(world):
    services, control, *_ = world
    z = services["zoommer"]
    cart = z.create_checkout([{"product_id": "zm-gift-01", "qty": 1}], "dest_fam_home")
    res = await z.complete_checkout(cart["cart_id"], control.issue(cart))
    await settle(z, res["order_id"], {"PAID"})
    with pytest.raises(MerchantError, match="returnable"):
        await z.request_return(res["order_id"], "x")
    cart2 = z.create_checkout([{"product_id": "zm-mouse-01", "qty": 1}], "dest_fam_home")
    res2 = await z.complete_checkout(cart2["cart_id"], control.issue(cart2))
    await settle(z, res2["order_id"], {"PAID"})
    clock.shift(15 * 86400)
    with pytest.raises(MerchantError, match="14"):
        await z.request_return(res2["order_id"], "late")


# ---------- MCP surface ----------
async def test_mcp_server_exposes_ucp_style_tools(world):
    from mcp import Client
    from merchants.mcp_server import build_mcp

    services, *_ = world
    srv = build_mcp(services["zoommer"])
    async with Client(srv) as c:
        names = {t.name for t in (await c.list_tools()).tools}
        bad = await c.call_tool("create_checkout", {"items": [{"product_id": "zm-kettle-01", "qty": 1}], "destination_ref": "Rustaveli 5"})
    assert names == {"search_products", "list_categories", "get_product", "create_checkout", "update_checkout", "complete_checkout",
                     "get_order", "request_return"}
    assert bad.is_error and "locked destination" in bad.content[0].text  # business errors reach the model

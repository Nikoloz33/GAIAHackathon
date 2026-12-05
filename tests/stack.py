"""In-process test stack: mock bank (ASGI) + payments service + merchant services + control service, wired together
without network. Same code paths as production, only the transports are swapped."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from common import clock
from common.crypto import Signer
from common.db import DocStore
from control.firewall import Firewall
from control.seeding import load_seed, saved_cards, seed
from control.service import ControlService
from merchants.catalog import SHOPS, Catalog
from merchants.core import MerchantService
from payments.rails.tbc import TbcRail
from payments.service import PaymentsService
from mock_tbc.app import create_app as create_bank


class InProcControl:
    """Merchant -> Control adapter."""

    def __init__(self, svc: ControlService):
        self.svc = svc

    async def get_mandate(self, mandate_id):
        m = self.svc.mandates.get(mandate_id)
        return {"payload": m["payload"], "signature": m["signature"]} if m else None

    async def consume_mandate(self, mandate_id, merchant_id, cart_hash):
        return self.svc.consume_mandate(mandate_id, merchant_id, cart_hash)[0]

    async def public_key(self):
        return self.svc.signer.public_key_b64()

    async def send_event(self, event):
        await self.svc.merchant_event(event)


class InProcMerchants:
    """Control -> Merchants adapter."""

    def __init__(self) -> None:
        self.services: dict[str, MerchantService] = {}

    async def get_signed_cart(self, merchant_id, cart_id):
        return self.services[merchant_id].signed_cart(cart_id)

    async def get_product(self, merchant_id, product_id):
        return self.services[merchant_id].get_product(product_id)

    async def capture(self, merchant_id, order_id):
        return await self.services[merchant_id].capture(order_id)

    async def void(self, merchant_id, order_id):
        return await self.services[merchant_id].void(order_id)


class RecordingNotifier:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def notify(self, member_id, title, body, *, severity="info", data=None):
        self.sent.append({"member_id": member_id, "title": title, "body": body, "severity": severity, "data": data or {}})

    def to(self, member_id: str, kind: str | None = None) -> list[dict]:
        return [n for n in self.sent if n["member_id"] == member_id and (kind is None or n["data"].get("kind") == kind)]


@dataclass
class Stack:
    control: ControlService
    merchants: dict[str, MerchantService]
    bank_http: httpx.AsyncClient
    notifier: RecordingNotifier
    payments: PaymentsService
    sessions: dict[str, dict] = field(default_factory=dict)

    def notes(self, member_id: str, kind: str | None = None) -> list[dict]:
        return [n for n in self.control.store.list("notifications")
                if n["member_id"] == member_id and (kind is None or n["data"].get("kind") == kind)]

    def session(self, member_id: str) -> dict:
        if member_id not in self.sessions:
            self.sessions[member_id] = self.control.create_session(member_id)
        return self.sessions[member_id]

    async def settle(self, request_id: str, states: set[str], tries: int = 200) -> dict:
        for _ in range(tries):
            r = self.control._req(request_id)
            if r["state"] in states:
                return r
            await asyncio.sleep(0.01)
        raise AssertionError(f"request stuck in {r['state']}, wanted {states}")

    async def set_card(self, org_id: str, merchant_id: str, rec_id: str) -> None:
        await self.bank_http.post("/mock/admin/cards", json={"recId": rec_id, "client_id": f"mock-{merchant_id}"})
        self.payments.save_card(org_id, merchant_id, rec_id, "411111******1111", rail="tbc_mock")


async def build_stack(tmp: Path, firewall: Firewall | None = None, demo_veto_seconds: int | None = 1) -> Stack:
    from datetime import datetime
    clock.reset()
    clock.set_now(datetime.now(clock.TBILISI).replace(hour=12, minute=0))  # deterministic: outside quiet hours
    merch = InProcMerchants()
    payments_ref: list[PaymentsService] = []

    async def callback_sender(url: str, body: dict) -> None:  # bank -> payments (http://payments/tbc/callback/<shop>)
        await payments_ref[0].handle_tbc_callback(url.rstrip("/").split("/")[-1], body)

    async def notify_merchant(shop: str, payment_id: str) -> None:  # payments -> merchant
        await merch.services[shop].handle_callback({"payment_id": payment_id})

    bank = create_bank(api_key="k", client_secret="s", callback_delay=0, processing_delay=0, timeout_seconds=1.0,
                       callback_sender=callback_sender, public_base="http://bank")
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=bank), base_url="http://bank")
    notifier = RecordingNotifier()
    from control.firewall.input_scan import InputFirewall
    svc = ControlService(DocStore(tmp / "control.db"), Signer.generate("control"), merch, notifier=notifier, firewall=firewall or InputFirewall(),
                         keys_dir=tmp / "keys", demo_veto_seconds=demo_veto_seconds)
    rail = TbcRail("http://bank", "k", "s", callback_base="http://payments/tbc/callback", return_base="http://payments/tbc/return",
                   http=http, timeout=0.5)
    payments = PaymentsService(DocStore(tmp / "payments.db"), {"tbc_mock": rail}, notify=notify_merchant)
    payments_ref.append(payments)
    mstore = DocStore(tmp / "merchants.db")
    for shop in SHOPS:
        await http.post("/mock/admin/merchants", json={"client_id": f"mock-{shop}", "callback_url": f"http://payments/tbc/callback/{shop}",
                                                       "save_card_enabled": True})
        merch.services[shop] = MerchantService(shop, Catalog.load(shop), mstore, Signer.generate(f"merchant-{shop}"), payments,
                                               InProcControl(svc), public_base="http://merchants")
    data = load_seed()
    registry = [{"merchant_id": sh, **SHOPS[sh], "public_key": sv.signer.public_key_b64(), "mcp_url": f"inproc://{sh}"}
                for sh, sv in merch.services.items()]
    seed(svc, data, registry)
    st = Stack(svc, merch.services, http, notifier, payments)
    for c in saved_cards(data):
        await st.set_card(c["org_id"], c["merchant_id"], c["rec_id"])
    return st

"""AP2-style mandates, extended with roles (CLAUDE.md §7.7).

- Intent Mandate  = the active policy, signed by the sponsor (owner).            AP2: IntentMandate
- Cart Mandate    = the merchant-signed cart (merchants/core.py).                  AP2: CartMandate (merchant_authorization)
- Payment Mandate = issued here after policy + approvals; bound to cart hash,     AP2: PaymentMandate
                    amount, merchant, nonce, 10-minute expiry; lists approvers.

Signatures: Ed25519 over canonical JSON with MOCK keys (AP2 uses JWT / SD-JWT VCs; same idea, simpler encoding).
Our extension fields (x_roles) carry spender != authoriser, quorum and org budget context.
"""
from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Any

from common import clock
from common.crypto import Signer, verify_signature
from common.db import DocStore
from common.ids import new_id
from common.money import to_decimal

COLL = "mandates"
TTL = timedelta(minutes=10)


def intent_mandate(policy: dict[str, Any], org: dict[str, Any], description_ka: str) -> dict[str, Any]:
    """AP2 IntentMandate fields + x_roles extension (the full policy document)."""
    return {
        "type": "ap2.IntentMandate",
        "natural_language_description": description_ka,
        "merchants": policy.get("merchants", {}).get("allow") or None,
        "skus": None,
        "requires_refundability": False,
        "user_cart_confirmation_required": False,  # sponsor pre-authorised within these rules
        "intent_expiry": policy.get("expires_at"),
        "x_roles": {"org_id": org["org_id"], "policy_id": policy["policy_id"], "version": policy.get("version", 1), "policy": policy},
    }


class MandateService:
    def __init__(self, store: DocStore, signer: Signer):
        self.store = store
        self.signer = signer

    def issue(self, req: dict[str, Any], approvals: list[dict[str, Any]], capture_mode: str) -> dict[str, Any]:
        """Revokes any earlier unconsumed mandate for this request (only one live mandate)."""
        with self.store.lock:
            for m in self.store.list(COLL, lambda m: m["request_id"] == req["request_id"] and not m.get("consumed_at") and not m.get("revoked")):
                self.store.put(COLL, m["mandate_id"], {**m, "revoked": True})
            now = clock.now()
            mid = new_id("pm")
            cart = req["cart"]
            payload = {
                "type": "ap2.PaymentMandate",
                "mandate_id": mid,
                "request_id": req["request_id"],
                "org_id": req["org_id"],
                "spender_id": req["member_id"],
                "merchant_id": req["merchant_id"],
                "cart_id": req["cart_id"],
                "cart_hash": req["cart_hash"],
                "amount_tetri": req["total"],
                "currency": "GEL",
                "destination_ref": cart.get("destination_ref"),
                "capture_mode": capture_mode,
                "intent_mandate_ref": f"{req['policy_id']}@v{req.get('policy_version', 1)}",
                "nonce": secrets.token_hex(12),
                "issued_at": clock.iso(now),
                "expires_at": clock.iso(now + TTL),
                # AP2-shaped contents (W3C PaymentItem amounts are decimal currency units)
                "payment_mandate_contents": {
                    "payment_mandate_id": mid,
                    "payment_details_id": req["cart_id"],
                    "payment_details_total": {"label": "Total", "amount": {"currency": "GEL", "value": to_decimal(req["total"])}},
                    "payment_response": {"request_id": req["request_id"], "method_name": "tbc.tpay"},
                    "merchant_agent": req["merchant_id"],
                    "timestamp": clock.iso(now),
                },
                "x_roles": {
                    "spender": req["member_id"],
                    "authorisers": [a["member_id"] for a in approvals if a.get("vote") == "approve"],
                    "approvals": approvals,
                    "quorum": {"required": req.get("quorum") or 0, "met": len([a for a in approvals if a.get("vote") == "approve"])},
                    "decision": req.get("decision"),
                    # revision-bound authority: approvals are for this exact cart under this policy version
                    "authority_hash": req.get("authority_hash"),
                },
            }
            doc = {"mandate_id": mid, "request_id": req["request_id"], "payload": payload, "signature": self.signer.sign(payload),
                   "expires_at": payload["expires_at"], "consumed_at": None, "revoked": False}
            self.store.put(COLL, mid, doc)
        return doc

    def get(self, mandate_id: str) -> dict[str, Any] | None:
        return self.store.get(COLL, mandate_id)

    def consume(self, mandate_id: str, merchant_id: str, cart_hash: str) -> tuple[bool, str]:
        """Atomic single use. Returns (ok, reason)."""
        with self.store.lock:
            m = self.store.get(COLL, mandate_id)
            if not m:
                return False, "unknown mandate"
            p = m["payload"]
            if m.get("revoked"):
                return False, "mandate revoked"
            if m.get("consumed_at"):
                return False, "mandate already used"
            if clock.parse(m["expires_at"]) <= clock.now():
                return False, "mandate expired"
            if p["merchant_id"] != merchant_id or p["cart_hash"] != cart_hash:
                return False, "mandate does not match merchant/cart"
            if not verify_signature(p, m["signature"], self.signer.public_key_b64()):
                return False, "bad signature"
            self.store.put(COLL, mandate_id, {**m, "consumed_at": clock.iso()})
        return True, "ok"

    def revoke_all(self, request_id: str) -> None:
        with self.store.lock:
            for m in self.store.list(COLL, lambda m: m["request_id"] == request_id and not m.get("consumed_at")):
                self.store.put(COLL, m["mandate_id"], {**m, "revoked": True})

    def live_for(self, request_id: str) -> dict[str, Any] | None:
        ms = self.store.list(COLL, lambda m: m["request_id"] == request_id and not m.get("revoked") and not m.get("consumed_at")
                             and clock.parse(m["expires_at"]) > clock.now())
        return ms[-1] if ms else None

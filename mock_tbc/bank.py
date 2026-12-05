"""MOCK bank state + tPay payment state machine. In-memory; reset via /mock/admin/reset.

Behaviour follows CLAUDE.md §6 and developers.tbcbank.ge. Mock-only behaviour is marked MOCK.
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from common import clock

from .errors import TpayError

FINAL = {"Succeeded", "Failed", "Expired", "WaitingConfirm", "Returned", "PartialReturned"}
METHODS = {4, 5, 7, 8, 9, 14}
CURRENCIES = {"GEL", "USD", "EUR"}

# MOCK: saved-card outcome is chosen by recId prefix (CLAUDE.md §6.12)
CARD_OUTCOMES: list[tuple[str, tuple[str, str | None]]] = [
    ("rec_ok", ("ok", "approved")),
    ("rec_nsf", ("fail", "decline_not_sufficient_funds")),
    ("rec_fraud", ("fail", "decline_suspected_fraud")),
    ("rec_expired", ("fail", "decline_expired_card")),
    ("rec_slow", ("slow", "approved")),
]


def card_outcome(rec_id: str) -> tuple[str, str | None]:
    for prefix, outcome in CARD_OUTCOMES:
        if rec_id.startswith(prefix):
            return outcome
    return ("ok", "approved")


def D(x: Any) -> Decimal:
    return Decimal(str(x)).quantize(Decimal("0.01"))


def num(d: Decimal | None) -> float | None:
    return None if d is None else float(d)


@dataclass
class Card:
    rec_id: str
    client_id: str
    card_mask: str = "411111******1111"
    expiry: str = "1229"
    deleted: bool = False


@dataclass
class MerchantSettings:
    client_id: str
    callback_url: str | None = None
    save_card_enabled: bool = False


@dataclass
class Payment:
    pay_id: str
    client_id: str
    currency: str
    amount: Decimal
    pre_auth: bool
    status: str = "Created"
    confirmed_amount: Decimal = Decimal("0.00")
    returned_amount: Decimal = Decimal("0.00")
    rec_id: str | None = None  # card used (execution)
    saved_rec_id: str | None = None  # card saved by this payment (saveCard)
    initiator: str = "client"
    result_code: str | None = None
    merchant_payment_id: str | None = None
    callback_url: str | None = None
    return_url: str | None = None
    description: str | None = None
    extra: str | None = None
    extra2: str | None = None
    methods: list[int] = field(default_factory=lambda: [5])
    save_card: bool = False
    language: str = "KA"
    transaction_id: str | None = None
    rrn: str | None = None
    card_mask: str | None = None
    scenario: str | None = None
    created_at: datetime = field(default_factory=clock.now)
    expires_at: datetime | None = None
    authorized_at: datetime | None = None
    succeeded_at: datetime | None = None
    completed: bool = False
    partial_cancels_on_tx_day: int = 0
    history: list[tuple[str, str]] = field(default_factory=list)

    def set_status(self, status: str) -> None:
        self.status = status
        self.history.append((clock.iso(), status))


class Bank:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.payments: dict[str, Payment] = {}
        self.cards: dict[str, Card] = {}
        self.tokens: dict[str, tuple[str, datetime]] = {}
        self.merchants: dict[str, MerchantSettings] = {}
        self.callback_log: list[dict[str, Any]] = []

    # ---------- auth ----------
    def issue_token(self, client_id: str) -> tuple[str, int]:
        tok = "mock." + secrets.token_urlsafe(24)
        self.tokens[tok] = (client_id, clock.now() + timedelta(seconds=86400))
        return tok, 86400

    def client_for_token(self, token: str | None, method: str) -> str:
        entry = self.tokens.get(token or "")
        if not entry:
            raise TpayError(401, method, "Invalid or missing access token", 2)
        client_id, exp = entry
        if clock.now() >= exp:
            raise TpayError(401, method, "Access token expired", 3)
        return client_id

    def merchant(self, client_id: str) -> MerchantSettings:
        return self.merchants.setdefault(client_id, MerchantSettings(client_id))

    # ---------- lookup ----------
    def get(self, client_id: str, pay_id: str, method: str) -> Payment:
        p = self.payments.get(pay_id)
        if not p or p.client_id != client_id:
            raise TpayError(404, method, f"Payment {pay_id} not found")
        self.expire_if_due(p)
        return p

    def find_by_mpid(self, client_id: str, mpid: str | None) -> Payment | None:
        """MOCK idempotency: TBC documents no idempotency key, so the mock de-duplicates on
        (client, merchantPaymentId). Label: mock behaviour."""
        if not mpid:
            return None
        for p in self.payments.values():
            if p.client_id == client_id and p.merchant_payment_id == mpid:
                return p
        return None

    def expire_if_due(self, p: Payment) -> bool:
        if p.status == "Created" and p.expires_at and clock.now() >= p.expires_at:
            p.set_status("Expired")
            return True
        return False

    @staticmethod
    def new_pay_id() -> str:
        return "tpay-" + secrets.token_hex(6)

    # ---------- transitions ----------
    def authorize(self, p: Payment, approved: bool, result_code: str | None) -> None:
        """Processing -> WaitingConfirm | Succeeded | Failed"""
        if p.status != "Processing":
            return
        if approved:
            p.result_code = "approved"
            p.authorized_at = clock.now()
            p.transaction_id = p.transaction_id or secrets.token_hex(8)
            p.rrn = p.rrn or str(secrets.randbelow(10**12)).zfill(12)
            if p.pre_auth:
                p.set_status("WaitingConfirm")
            else:
                p.confirmed_amount = p.amount
                p.succeeded_at = clock.now()
                p.set_status("Succeeded")
            if p.save_card and not p.saved_rec_id:
                rec = "rec_ok_" + secrets.token_hex(5)
                self.cards[rec] = Card(rec, p.client_id, card_mask=p.card_mask or "411111******1111")
                p.saved_rec_id = rec
        else:
            p.result_code = result_code or "decline_general"
            p.set_status("Failed")

    def complete(self, p: Payment, amount: Any, method: str) -> None:
        if not p.pre_auth or p.status != "WaitingConfirm":
            raise TpayError(400, method, f"Completion not allowed in status {p.status}", 1)
        if p.completed:
            raise TpayError(400, method, "Completion is a single call", 2)
        if p.authorized_at and clock.now() > p.authorized_at + timedelta(days=30):
            raise TpayError(400, method, "Completion must happen within 30 days of pre-authorization", 3)
        amt = p.amount if amount is None else D(amount)
        if amt <= 0 or amt > p.amount:
            raise TpayError(400, method, "Amount should not exceed transaction amount", 4)
        p.set_status("PaymentCompletionProcessing")
        p.completed = True
        p.confirmed_amount = amt  # difference released to the customer automatically
        p.succeeded_at = clock.now()
        p.set_status("Succeeded")

    def cancel(self, p: Payment, amount: Any, method: str) -> None:
        if p.status == "WaitingConfirm":
            if amount is not None and D(amount) != p.amount:
                raise TpayError(400, method, "For preAuth payments a partial amount cannot be cancelled before completion; use completion with a smaller amount", 1)
            p.set_status("CancelPaymentProcessing")
            p.returned_amount = p.amount
            p.set_status("Returned")
            return
        if p.status not in ("Succeeded", "PartialReturned"):
            raise TpayError(400, method, f"Cancel not allowed in status {p.status}", 2)
        remaining = p.confirmed_amount - p.returned_amount
        amt = remaining if amount is None else D(amount)
        if amt <= 0 or amt > remaining:
            raise TpayError(400, method, "Amount should not exceed transaction amount", 3)
        partial = amt < remaining
        tx_day = clock.now_local().date() == (p.succeeded_at or p.created_at).astimezone(clock.TBILISI).date()
        if partial and tx_day:
            if p.partial_cancels_on_tx_day >= 1:
                raise TpayError(400, method, "On the day of the transaction a partial amount can be cancelled only once", 4)
            p.partial_cancels_on_tx_day += 1
        p.set_status("CancelPaymentProcessing")
        p.returned_amount += amt
        p.set_status("Returned" if p.returned_amount >= p.confirmed_amount else "PartialReturned")

    # ---------- views ----------
    def links(self, p: Payment, base: str) -> list[dict[str, str]]:
        return [
            {"uri": f"{base}/v1/tpay/payments/{p.pay_id}", "method": "GET", "rel": "self"},
            {"uri": f"{base}/mock/checkout/{p.pay_id}", "method": "REDIRECT", "rel": "approval_url"},
        ]

    def recurring_card(self, p: Payment) -> dict | None:
        rec = p.rec_id or p.saved_rec_id
        if not rec:
            return None
        c = self.cards.get(rec)
        return {"recId": rec, "cardMask": c.card_mask if c else p.card_mask, "expiryDate": c.expiry if c else None}

    def details(self, p: Payment, base: str) -> dict[str, Any]:
        return {
            "payId": p.pay_id,
            "status": p.status,
            "currency": p.currency,
            "amount": num(p.amount),
            "confirmedAmount": num(p.confirmed_amount),
            "returnedAmount": num(p.returned_amount),
            "links": self.links(p, base),
            "transactionId": p.transaction_id,
            "recurringCard": self.recurring_card(p),
            "paymentMethod": 5 if p.rec_id else (p.methods[0] if p.methods else 5),
            "RNN": p.rrn,  # field name as documented by TBC
            "extra": p.extra,
            "extra2": p.extra2,
            "preAuth": "true" if p.pre_auth else "false",
            "initiator": "Merchant" if p.initiator == "merchant" else "client",
            "resultCode": p.result_code,
            "PaymentCardNumber": p.card_mask if p.result_code == "approved" else None,
            "isBnpl": False,
            "httpStatusCode": 200,
            "developerMessage": None,
            "userMessage": None,
        }

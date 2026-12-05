"""Rail-neutral payment interface.

A payment record (owned by PaymentsService) is a dict with at least:
payment_id, rail, shop, org_id, order_id, amount_tetri, shipping_tetri, description, preauth, mode
("saved_card" | "hosted"), status, provider_ref, captured.

Neutral statuses (what merchants and control see, whatever the rail):
  PROCESSING      dispatched, outcome not final yet
  AWAITING_PAYER  hosted checkout: the payer must finish on the bank/PSP page
  HELD            pre-authorised: money held, not charged
  PAID            captured / charged
  FAILED          declined (result_code says why)
  EXPIRED         hosted checkout never completed
  VOIDED          hold released, no money moved
  PARTIALLY_REFUNDED / REFUNDED
  UNKNOWN         the request may have reached the provider; only status queries resolve it, never a resend
"""
from __future__ import annotations

from typing import Any, Protocol

NEUTRAL_STATUSES = ("PROCESSING", "AWAITING_PAYER", "HELD", "PAID", "FAILED", "EXPIRED", "VOIDED",
                    "PARTIALLY_REFUNDED", "REFUNDED", "UNKNOWN")
OPEN_STATUSES = ("PROCESSING", "AWAITING_PAYER", "UNKNOWN")


class RailDeclined(Exception):
    """The provider definitively refused the payment (no money moved)."""

    def __init__(self, result_code: str, message: str = ""):
        super().__init__(message or result_code)
        self.result_code = result_code


class RailRejected(Exception):
    """The provider refused a follow-up operation (capture, void, refund)."""


class RailUnknown(Exception):
    """The request may or may not have reached the provider. Never resend; reconcile by status."""


class Rail(Protocol):
    name: str
    # True if resending hold() with the same record can never create a second charge (provider de-duplicates).
    hold_resend_safe: bool

    async def hold(self, rec: dict[str, Any], card: dict[str, Any] | None, scenario: str | None = None) -> dict[str, Any]:
        """Start the payment. Returns {"provider_ref": str, "approval_url": str|None}. Raises RailDeclined / RailUnknown."""

    async def status(self, rec: dict[str, Any]) -> dict[str, Any]:
        """Query the provider (the verification step). Returns {"status", "confirmed_tetri", "returned_tetri",
        "result_code", "card_mask"} with a neutral status. Raises RailUnknown if the provider can't be read."""

    async def capture(self, rec: dict[str, Any]) -> None: ...

    async def void(self, rec: dict[str, Any]) -> None: ...

    async def refund(self, rec: dict[str, Any], amount_tetri: int) -> None: ...

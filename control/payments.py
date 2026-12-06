"""PaymentRequest state machine (Control's source of truth). Whitelisted transitions only."""
from __future__ import annotations

TERMINAL = {"DENIED", "REJECTED", "EXPIRED", "FAILED", "VOIDED", "REFUNDED", "WITHDRAWN"}

TRANSITIONS: dict[str, set[str]] = {
    "PROPOSED": {"DENIED", "QUEUED", "PENDING_APPROVAL", "AUTHORIZED"},
    "QUEUED": {"DENIED", "PENDING_APPROVAL", "AUTHORIZED", "EXPIRED"},
    "PENDING_APPROVAL": {"AUTHORIZED", "REJECTED", "EXPIRED", "WITHDRAWN"},  # WITHDRAWN: the spender swapped it for an alternative
    "AUTHORIZED": {"EXECUTING", "EXPIRED", "VOIDED"},
    "EXECUTING": {"HELD", "FAILED", "AWAITING_PAYER", "CAPTURED", "VOIDED"},
    "AWAITING_PAYER": {"HELD", "FAILED", "CAPTURED"},
    "HELD": {"CAPTURED", "VOIDED"},
    "CAPTURED": {"PARTIALLY_REFUNDED", "REFUNDED"},
    "PARTIALLY_REFUNDED": {"PARTIALLY_REFUNDED", "REFUNDED"},
}

# Budget reservation is held in these states (pending approvals count against the budget).
RESERVING = {"PENDING_APPROVAL", "AUTHORIZED", "EXECUTING", "AWAITING_PAYER", "HELD"}


class TransitionError(Exception):
    pass


def can(src: str, dst: str) -> bool:
    return dst in TRANSITIONS.get(src, set())


def check(src: str, dst: str) -> None:
    if not can(src, dst):
        raise TransitionError(f"illegal transition {src} -> {dst}")

"""Money is integer minor units (tetri) everywhere. Decimal GEL only at the tPay edge."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal


def to_decimal(tetri: int) -> float:
    return float((Decimal(tetri) / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def from_decimal(amount: float | int | str | Decimal) -> int:
    return int((Decimal(str(amount)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def fmt_gel(tetri: int) -> str:
    """Human format used in Georgian UI/messages: 59.00 ₾"""
    return f"{tetri / 100:.2f} ₾"

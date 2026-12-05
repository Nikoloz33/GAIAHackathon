"""Single clock for all deterministic logic. Demo mode can shift it (e.g. jump past a veto window)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

_offset = timedelta(0)
TBILISI = ZoneInfo("Asia/Tbilisi")


def now() -> datetime:
    return datetime.now(timezone.utc) + _offset


def now_local(tz: str = "Asia/Tbilisi") -> datetime:
    return now().astimezone(ZoneInfo(tz))


def shift(seconds: float) -> None:
    global _offset
    _offset += timedelta(seconds=seconds)


def set_now(dt: datetime) -> None:
    """Move the shared clock so that now() == dt (tests / demo rehearsals). Time keeps flowing."""
    global _offset
    _offset = dt - datetime.now(timezone.utc)


def reset() -> None:
    global _offset
    _offset = timedelta(0)


def iso(dt: datetime | None = None) -> str:
    return (dt or now()).isoformat()


def parse(s: str) -> datetime:
    dt = datetime.fromisoformat(s)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

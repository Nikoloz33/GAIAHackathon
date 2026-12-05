"""Mask card numbers, IBANs and tokens before anything is logged or shown (TBC rule §6.13)."""
from __future__ import annotations

import re
from typing import Any

_IBAN = re.compile(r"\b([A-Z]{2}\d{2})([A-Z0-9]{8,26})([A-Z0-9]{4})\b")
_PAN = re.compile(r"\b(\d{4})[ -]?\d{4}[ -]?\d{4}[ -]?(\d{4})\b")
_BEARER = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.I)
SENSITIVE_KEYS = {"authorization", "apikey", "client_secret", "access_token", "token", "session_token", "password"}


def mask_text(s: str) -> str:
    s = _BEARER.sub(r"\1***", s)
    s = _IBAN.sub(lambda m: f"{m.group(1)}****{m.group(3)}", s)
    s = _PAN.sub(lambda m: f"{m.group(1)}********{m.group(2)}", s)
    return s


def mask(obj: Any) -> Any:
    if isinstance(obj, str):
        return mask_text(obj)
    if isinstance(obj, dict):
        return {k: ("***" if str(k).lower() in SENSITIVE_KEYS else mask(v)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [mask(v) for v in obj]
    return obj

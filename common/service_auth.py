"""Service-to-service authentication: HMAC over (caller, timestamp, body).

Headers: X-Service (caller name, e.g. "merchant:zoommer", "agent", "control"),
X-Service-Ts (unix seconds), X-Service-Sig (hex HMAC-SHA256). Mock-grade but real crypto.
"""
from __future__ import annotations

import json
import time
from typing import Any

from fastapi import HTTPException, Request

from .crypto import hmac_sign, hmac_verify

MAX_SKEW = 300


def _msg(caller: str, ts: str, body: bytes) -> bytes:
    return caller.encode() + b"\n" + ts.encode() + b"\n" + body


def sign_headers(secret: str, caller: str, body: bytes = b"") -> dict[str, str]:
    ts = str(int(time.time()))
    return {"X-Service": caller, "X-Service-Ts": ts, "X-Service-Sig": hmac_sign(secret, _msg(caller, ts, body))}


def json_body(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()


async def require_service(req: Request, secret: str, allowed_prefixes: tuple[str, ...]) -> str:
    caller = req.headers.get("x-service", "")
    ts = req.headers.get("x-service-ts", "0")
    sig = req.headers.get("x-service-sig")
    body = await req.body()
    if not caller.startswith(allowed_prefixes):
        raise HTTPException(403, f"caller '{caller}' not allowed")
    try:
        if abs(time.time() - int(ts)) > MAX_SKEW:
            raise HTTPException(401, "stale service signature")
    except ValueError:
        raise HTTPException(401, "bad timestamp")
    if not hmac_verify(secret, _msg(caller, ts, body), sig):
        raise HTTPException(401, "bad service signature")
    return caller

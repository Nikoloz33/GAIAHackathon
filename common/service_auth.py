"""Service-to-service authentication: HMAC over (caller, timestamp, nonce, subject, body).

Headers: X-Service (caller, e.g. "merchant:zoommer", "agent", "control", "gateway"), X-Service-Ts (unix seconds),
X-Service-Nonce (random, single use), X-Service-Subject (optional: the member the caller acts for; only the
gateway may set it), X-Service-Sig (hex HMAC-SHA256).

Per-service keys (hardening ported from Ojakhi's per-service tokens): each caller family ("agent", "merchant",
"control", "gateway", "payments") signs with its own key. Set them with SERVICE_KEYS='{"agent": "...", ...}';
unset keys are derived from SERVICE_SHARED_SECRET for local runs. Verification is constant time, and a nonce
can be used only once inside the freshness window, so a captured request can't be replayed.
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from typing import Any

from fastapi import HTTPException, Request

from .crypto import hmac_sign, hmac_verify

MAX_SKEW = 300
_seen: dict[str, float] = {}
_seen_lock = threading.Lock()


def service_key(root: str, caller: str) -> str:
    family = caller.split(":", 1)[0]
    try:
        from .config import get_settings
        explicit = (get_settings().service_keys or {}).get(family)
    except Exception:
        explicit = None
    return explicit or hmac_sign(root, f"mandati-service-key|{family}".encode())


def _msg(caller: str, ts: str, nonce: str, subject: str, body: bytes) -> bytes:
    return "\n".join((caller, ts, nonce, subject)).encode() + b"\n" + body


def sign_headers(secret: str, caller: str, body: bytes = b"", subject: str | None = None) -> dict[str, str]:
    ts, nonce = str(int(time.time())), secrets.token_hex(12)
    h = {"X-Service": caller, "X-Service-Ts": ts, "X-Service-Nonce": nonce,
         "X-Service-Sig": hmac_sign(service_key(secret, caller), _msg(caller, ts, nonce, subject or "", body))}
    if subject:
        h["X-Service-Subject"] = subject
    return h


def json_body(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()


def _fresh_nonce(nonce: str, now: float) -> bool:
    with _seen_lock:
        if len(_seen) > 1000:
            for k in [k for k, exp in _seen.items() if exp < now]:
                del _seen[k]
        if not nonce or nonce in _seen:
            return False
        _seen[nonce] = now + 2 * MAX_SKEW
        return True


async def verify_service(req: Request, secret: str, allowed_prefixes: tuple[str, ...]) -> tuple[str, str | None]:
    """-> (caller, subject). Raises 401/403 unless the request carries a fresh, valid signature from an allowed caller."""
    caller = req.headers.get("x-service", "")
    ts = req.headers.get("x-service-ts", "0")
    nonce = req.headers.get("x-service-nonce", "")
    subject = req.headers.get("x-service-subject", "")
    sig = req.headers.get("x-service-sig")
    body = await req.body()
    if not caller.startswith(allowed_prefixes):
        raise HTTPException(403, f"caller '{caller}' not allowed")
    try:
        now = time.time()
        if abs(now - int(ts)) > MAX_SKEW:
            raise HTTPException(401, "stale service signature")
    except ValueError:
        raise HTTPException(401, "bad timestamp")
    if not hmac_verify(service_key(secret, caller), _msg(caller, ts, nonce, subject, body), sig):
        raise HTTPException(401, "bad service signature")
    if not _fresh_nonce(nonce, now):
        raise HTTPException(401, "replayed service request")
    return caller, subject or None


async def require_service(req: Request, secret: str, allowed_prefixes: tuple[str, ...]) -> str:
    caller, subject = await verify_service(req, secret, allowed_prefixes)
    if subject and not caller.startswith("gateway"):
        raise HTTPException(403, "only the gateway may act for a member")
    return caller

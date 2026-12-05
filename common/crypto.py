"""Canonical JSON, hashing, Ed25519 signatures and HMAC.

All keys are MOCK keys generated locally for the demo (label: mock). In production
these would live in an HSM / KMS (control) or the merchant's own key store.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.exceptions import InvalidSignature


def canonical_json(obj: Any) -> bytes:
    """Deterministic JSON: sorted keys, no whitespace, UTF-8."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def hash_obj(obj: Any) -> str:
    return sha256_hex(canonical_json(obj))


def b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class Signer:
    """Ed25519 signer with a key id. Keys persist under KEYS_DIR/<kid>.pem (mock keys)."""

    def __init__(self, kid: str, private_key: Ed25519PrivateKey):
        self.kid = kid
        self._sk = private_key

    @classmethod
    def generate(cls, kid: str) -> "Signer":
        return cls(kid, Ed25519PrivateKey.generate())

    @classmethod
    def load_or_create(cls, kid: str, keys_dir: Path) -> "Signer":
        keys_dir.mkdir(parents=True, exist_ok=True)
        path = keys_dir / f"{kid}.pem"
        if path.exists():
            sk = serialization.load_pem_private_key(path.read_bytes(), password=None)
            assert isinstance(sk, Ed25519PrivateKey)
            return cls(kid, sk)
        signer = cls.generate(kid)
        path.write_bytes(
            signer._sk.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )
        return signer

    def public_key_b64(self) -> str:
        raw = self._sk.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        return b64(raw)

    def sign(self, payload: Any) -> dict:
        sig = self._sk.sign(canonical_json(payload))
        return {"alg": "Ed25519", "kid": self.kid, "sig": b64(sig)}


def verify_signature(payload: Any, signature: dict, public_key_b64: str) -> bool:
    if not signature or signature.get("alg") != "Ed25519":
        return False
    try:
        pk = Ed25519PublicKey.from_public_bytes(unb64(public_key_b64))
        pk.verify(unb64(signature["sig"]), canonical_json(payload))
        return True
    except (InvalidSignature, ValueError, KeyError, TypeError):
        return False


def hmac_sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def hmac_verify(secret: str, body: bytes, signature: str | None) -> bool:
    if not signature:
        return False
    return hmac.compare_digest(hmac_sign(secret, body), signature)

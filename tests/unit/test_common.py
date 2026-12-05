from common.crypto import Signer, canonical_json, hash_obj, hmac_sign, hmac_verify, verify_signature
from common.masking import mask, mask_text
from common.money import fmt_gel, from_decimal, to_decimal


def test_canonical_json_is_order_independent():
    assert canonical_json({"b": 1, "a": "ა"}) == canonical_json({"a": "ა", "b": 1})
    assert hash_obj({"b": 1, "a": 2}) == hash_obj({"a": 2, "b": 1})


def test_ed25519_sign_verify_and_tamper(tmp_path):
    s = Signer.load_or_create("test", tmp_path)
    payload = {"cart_id": "c1", "total": 5900}
    sig = s.sign(payload)
    assert verify_signature(payload, sig, s.public_key_b64())
    assert not verify_signature({**payload, "total": 1}, sig, s.public_key_b64())
    other = Signer.generate("other")
    assert not verify_signature(payload, sig, other.public_key_b64())
    # persisted key reloads identically
    assert Signer.load_or_create("test", tmp_path).public_key_b64() == s.public_key_b64()


def test_hmac():
    sig = hmac_sign("k", b"body")
    assert hmac_verify("k", b"body", sig)
    assert not hmac_verify("k", b"body2", sig)
    assert not hmac_verify("k", b"body", None)


def test_masking():
    assert mask_text("pay to GE29TB7777777777777777 now") == "pay to GE29****7777 now"
    assert mask_text("card 4111 1111 1111 1234") == "card 4111********1234"
    assert mask({"Authorization": "Bearer abc", "x": "Bearer zzz.yyy"}) == {"Authorization": "***", "x": "Bearer ***"}


def test_money():
    assert from_decimal(149.90) == 14990
    assert to_decimal(14990) == 149.9
    assert fmt_gel(5900) == "59.00 ₾"

from datetime import datetime, timezone

import pytest

from common import clock
from common.crypto import Signer, verify_signature
from common.db import DocStore
from control import approvals as ap
from control.audit import AuditLog
from control.ledger import Ledger, period_key
from control.mandates import MandateService
from control.payments import TERMINAL, TRANSITIONS, TransitionError, check

MEMBERS = [
    {"member_id": "m_director", "roles": ["owner", "approver"]},
    {"member_id": "m_accountant", "roles": ["approver"]},
    {"member_id": "m_teacher", "roles": ["spender"]},
    {"member_id": "m_teacher_approver", "roles": ["spender", "approver"]},
]


# ---------- approvals ----------
def test_resolve_roles_and_ids_excludes_requester():
    assert ap.resolve(["role:approver"], MEMBERS) == ["m_accountant", "m_director", "m_teacher_approver"]
    assert ap.resolve(["role:approver"], MEMBERS, exclude="m_teacher_approver") == ["m_accountant", "m_director"]
    assert ap.resolve(["m_director", "m_ghost"], MEMBERS) == ["m_director"]


def test_quorum_two_both_must_approve():
    elig = ["m_accountant", "m_director"]
    votes, out = ap.cast([], elig, 2, "m_director", "approve", requester="m_teacher")
    assert out == "pending"
    votes, out = ap.cast(votes, elig, 2, "m_accountant", "approve", requester="m_teacher")
    assert out == "approved"


def test_any_rejection_rejects():
    elig = ["m_accountant", "m_director"]
    votes, _ = ap.cast([], elig, 2, "m_director", "approve")
    _, out = ap.cast(votes, elig, 2, "m_accountant", "reject")
    assert out == "rejected"


def test_self_approval_ineligible_duplicate_and_conflict():
    elig = ["m_director"]
    with pytest.raises(ap.ApprovalError) as e:
        ap.cast([], elig + ["m_teacher"], 1, "m_teacher", "approve", requester="m_teacher")
    assert e.value.code == "self_approval"
    with pytest.raises(ap.ApprovalError) as e:
        ap.cast([], elig, 1, "m_accountant", "approve")
    assert e.value.code == "not_eligible"
    votes, out = ap.cast([], ["m_director", "m_accountant"], 2, "m_director", "approve")
    same, out2 = ap.cast(votes, ["m_director", "m_accountant"], 2, "m_director", "approve")
    assert out2 == "noop" and same == votes
    with pytest.raises(ap.ApprovalError) as e:
        ap.cast(votes, ["m_director", "m_accountant"], 2, "m_director", "reject")
    assert e.value.code == "conflict"


def test_policy_quorum_check():
    rules = [{"then": "APPROVE", "approvers": ["role:approver"], "quorum": 3}]
    probs = ap.check_policy_quorum(rules, MEMBERS, ["m_teacher_approver"])
    assert probs and "only 2" in probs[0]
    assert ap.check_policy_quorum([{"then": "APPROVE", "approvers": ["m_director", "m_accountant"], "quorum": 2}], MEMBERS, ["m_teacher"]) == []


# ---------- state machine ----------
def test_state_machine_whitelist():
    check("PROPOSED", "AUTHORIZED")
    check("HELD", "VOIDED")
    with pytest.raises(TransitionError):
        check("DENIED", "AUTHORIZED")
    with pytest.raises(TransitionError):
        check("PENDING_APPROVAL", "CAPTURED")
    with pytest.raises(TransitionError):
        check("CAPTURED", "VOIDED")
    for t in TERMINAL - {"REFUNDED"}:
        assert t not in TRANSITIONS


# ---------- ledger ----------
def _req(rid="pr_1", total=5000, member="m_teacher", period="2026-12"):
    return {"request_id": rid, "org_id": "org_s", "member_id": member, "policy_id": "pol", "merchant_id": "alta", "period": period, "total": total}


def test_ledger_reserve_release_capture_refund_idempotent(tmp_path):
    lg = Ledger(DocStore(tmp_path / "c.db"))
    r = _req()
    lg.reserve(r)
    lg.reserve(r)
    assert lg.usage(member_id="m_teacher", period="2026-12") == {"spent": 0, "reserved": 5000, "used": 5000, "captured": 0, "refunded": 0}
    lg.capture(r, 4800)
    lg.capture(r, 4800)
    u = lg.usage(member_id="m_teacher", period="2026-12")
    assert u["spent"] == 4800 and u["reserved"] == 0
    lg.refund(r, "ev1", 1000)
    lg.refund(r, "ev1", 1000)
    assert lg.usage(member_id="m_teacher", period="2026-12")["spent"] == 3800
    r2 = _req("pr_2", 3000)
    lg.reserve(r2)
    lg.release(r2)
    assert lg.usage(member_id="m_teacher", period="2026-12")["reserved"] == 0


def test_period_key_uses_tbilisi_time():
    # 2026-11-30 21:30 UTC is already 2026-12-01 01:30 in Tbilisi (UTC+4)
    dt = datetime(2026, 11, 30, 21, 30, tzinfo=timezone.utc)
    assert period_key("month", dt) == "2026-12"
    assert period_key("day", dt) == "2026-12-01"


# ---------- audit ----------
def test_audit_chain_and_tamper_detection(tmp_path):
    store = DocStore(tmp_path / "a.db")
    log = AuditLog(store)
    for i in range(5):
        log.append("agent", "tool_call", {"i": i, "auth": "Bearer secret", "iban": "GE29TB7777777777777777"})
    assert log.verify()["ok"] and log.verify()["count"] == 5
    ev = store.get("audit", f"{3:09d}")
    assert "secret" not in ev["payload"]["auth"] and "7777777777777777" not in ev["payload"]["iban"]
    ev["payload"]["i"] = 99
    store.put("audit", f"{3:09d}", ev)
    v = log.verify()
    assert not v["ok"] and v["broken_at_seq"] == 3


# ---------- mandates ----------
def test_mandate_issue_consume_single_use_and_reissue(tmp_path):
    clock.reset()
    signer = Signer.generate("control")
    ms = MandateService(DocStore(tmp_path / "m.db"), signer)
    req = {**_req(), "cart_id": "cart_1", "cart_hash": "h1", "cart": {"destination_ref": "dest_x"}, "quorum": 1, "decision": "APPROVE"}
    m1 = ms.issue(req, [{"member_id": "m_director", "vote": "approve"}], "immediate")
    assert verify_signature(m1["payload"], m1["signature"], signer.public_key_b64())
    p = m1["payload"]
    assert p["amount_tetri"] == 5000 and p["x_roles"]["authorisers"] == ["m_director"]
    assert p["payment_mandate_contents"]["payment_details_total"]["amount"]["value"] == 50.0
    m2 = ms.issue(req, [], "immediate")  # re-issue revokes m1
    assert ms.consume(m1["mandate_id"], "alta", "h1") == (False, "mandate revoked")
    assert ms.consume(m2["mandate_id"], "zoommer", "h1")[0] is False
    assert ms.consume(m2["mandate_id"], "alta", "h1") == (True, "ok")
    assert ms.consume(m2["mandate_id"], "alta", "h1") == (False, "mandate already used")


def test_mandate_expiry(tmp_path):
    clock.reset()
    ms = MandateService(DocStore(tmp_path / "m.db"), Signer.generate("control"))
    req = {**_req(), "cart_id": "c", "cart_hash": "h", "cart": {}, "quorum": 0}
    m = ms.issue(req, [], "deferred")
    clock.shift(601)
    assert ms.consume(m["mandate_id"], "alta", "h") == (False, "mandate expired")
    clock.reset()

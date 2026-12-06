"""Control features ported from Ojakhi's Wall (Pavle): editable settings (new signed policy versions), pause all,
standing list (exact-item AUTO), medicine rules (prescription = hard DENY), approve & suggest, revision-bound
authority (approvals and mandates bound to the exact cart + policy version)."""
import pytest

from common import clock
from control.service import ControlError
from tests.stack import build_stack


@pytest.fixture
async def st(tmp_path):
    s = await build_stack(tmp_path)
    yield s
    await s.bank_http.aclose()
    clock.reset()


async def buy(st, member, merchant, items, dest="dest_fam_home", alternatives=None):
    sess = st.session(member)
    cart = st.merchants[merchant].create_checkout(items, dest)
    view = await st.control.propose(sess, merchant, cart["cart_id"], "test justification", alternatives=alternatives)
    return cart, view


def pharmacy_settings(st, **standing):
    """The sponsor allows the pharmacy + OTC medicines (each needs approval) and puts paracetamol on the standing list."""
    cur = st.control.policy_for(st.control.member("m_fam_mom"))["document"]
    entry = {"item_id": "st_para", "merchant_id": "gpc", "product_id": "gpc-para-01", "label": "პარაცეტამოლი",
             "max_qty": 2, "max_unit_price": 600, "min_interval_days": 7, **standing}
    return st.control.update_settings("org_family", "m_fam_owner", "pol_family_household", {
        "merchants": {"allow": cur["merchants"]["allow"] + ["gpc"]},
        "categories": {"allow": cur["categories"]["allow"] + ["medicines", "health_devices"],
                       "deny": [c for c in cur["categories"]["deny"] if c != "medicines"]},
        "approval_rules": [{"if": "category in [medicines]", "then": "APPROVE", "approvers": ["role:approver"], "quorum": 1}]
                          + cur["approval_rules"],
        "standing_items": [entry],
    })


# ---------- editable settings ----------
async def test_settings_edit_creates_new_signed_version(st):
    before = st.control.policy_for(st.control.member("m_fam_mom"))
    doc = st.control.update_settings("org_family", "m_fam_owner", "pol_family_household", {"budget": {"amount": 50000, "period": "month"}})
    assert doc["status"] == "active" and doc["version"] == before["version"] + 1
    assert st.control._intent_valid(doc)
    assert st.control.store.get("policies", before["id"])["status"] == "superseded"
    assert st.control.allowance(st.session("m_fam_mom"))["budget"]["limit_tetri"] == 50000
    assert any(e["type"] == "policy.activated" for e in st.control.audit.list(limit=10))


async def test_settings_edit_is_owner_only_and_validated(st):
    with pytest.raises(ControlError):
        st.control.update_settings("org_family", "m_fam_mom", "pol_family_household", {"budget": {"amount": 1}})
    with pytest.raises(ControlError):  # quorum 3 is impossible with one approver
        st.control.update_settings("org_family", "m_fam_owner", "pol_family_household", {
            "approval_rules": [{"if": "always", "then": "APPROVE", "approvers": ["role:approver"], "quorum": 3}]})
    with pytest.raises(ControlError):  # unknown setting keys are refused, not silently dropped
        st.control.update_settings("org_family", "m_fam_owner", "pol_family_household", {"applies_to": {"roles": ["viewer"]}})
    assert st.control.policy_for(st.control.member("m_fam_mom"))["version"] == 1


async def test_settings_change_invalidates_pending_approval(st):
    """Revision-bound authority: an approval is for the exact cart under the exact rules the approver saw."""
    _, v = await buy(st, "m_fam_mom", "zoommer", [{"product_id": "zm-kettle-01", "qty": 1}])
    assert v["state"] == "PENDING_APPROVAL" and v["authority_hash"]
    st.control.update_settings("org_family", "m_fam_owner", "pol_family_household", {"per_item_max": 20000})
    with pytest.raises(ControlError, match="changed"):
        st.control.vote(v["request_id"], "m_fam_owner", "approve")


async def test_mandate_carries_authority_hash_and_consume_rechecks_rules(st):
    cart, v = await buy(st, "m_fam_mom", "zoommer", [{"product_id": "zm-kettle-01", "qty": 1}])
    v = st.control.vote(v["request_id"], "m_fam_owner", "approve")
    mand = st.control.mandates.get(v["payment_mandate_id"])["payload"]
    assert mand["x_roles"]["authority_hash"] == v["authority_hash"]
    # rules edited after approval but before the merchant charges: the final claim refuses
    st.control.update_settings("org_family", "m_fam_owner", "pol_family_household", {"per_item_max": 20000})
    ok, why = st.control.consume_mandate(v["payment_mandate_id"], "zoommer", mand["cart_hash"])
    assert not ok and "changed" in why


# ---------- pause all ----------
async def test_pause_blocks_new_purchases_and_authorized_mandates(st):
    cart, v = await buy(st, "m_fam_mom", "dressup", [{"product_id": "du-socks-01", "qty": 1}])
    assert v["state"] == "AUTHORIZED"
    with pytest.raises(ControlError):
        st.control.set_paused("org_family", "m_fam_mom", True)
    st.control.set_paused("org_family", "m_fam_owner", True)
    with pytest.raises(Exception, match="paused"):
        await st.merchants["dressup"].complete_checkout(cart["cart_id"], v["payment_mandate_id"])
    _, v2 = await buy(st, "m_fam_mom", "dressup", [{"product_id": "du-scarf-01", "qty": 1}])
    assert v2["state"] == "DENIED" and "PAUSED" in v2["reason_codes"]
    assert "შეჩერ" in st.control.allowance(st.session("m_fam_mom"))["rules_ka"]
    st.control.set_paused("org_family", "m_fam_owner", False)
    _, v3 = await buy(st, "m_fam_mom", "dressup", [{"product_id": "du-gloves-01", "qty": 1}])
    assert v3["state"] == "AUTHORIZED"


# ---------- standing list + medicine ----------
async def test_standing_item_is_auto_without_veto_then_interval_needs_approval(st):
    pharmacy_settings(st)
    await st.set_card("org_family", "gpc", "rec_ok_fam_gpc")
    cart, v = await buy(st, "m_fam_mom", "gpc", [{"product_id": "gpc-para-01", "qty": 1}])
    assert v["state"] == "AUTHORIZED" and v["capture_mode"] == "immediate" and "STANDING_ITEM" in v["reason_codes"]
    await pay_and_settle(st, "gpc", cart, v)
    _, again = await buy(st, "m_fam_mom", "gpc", [{"product_id": "gpc-para-01", "qty": 1}])
    assert again["state"] == "PENDING_APPROVAL" and "STANDING_INTERVAL" in again["reason_codes"]


async def pay_and_settle(st, merchant, cart, v):
    await st.merchants[merchant].complete_checkout(cart["cart_id"], v["payment_mandate_id"])
    return await st.settle(v["request_id"], {"CAPTURED"})


async def test_standing_item_over_quantity_or_price_needs_approval(st):
    pharmacy_settings(st, max_qty=1)
    _, v = await buy(st, "m_fam_mom", "gpc", [{"product_id": "gpc-para-01", "qty": 2}])
    assert v["state"] == "PENDING_APPROVAL"
    st.control.update_settings("org_family", "m_fam_owner", "pol_family_household", {"standing_items": [
        {"item_id": "st_para", "merchant_id": "gpc", "product_id": "gpc-para-01", "max_qty": 2, "max_unit_price": 400}]})
    _, v = await buy(st, "m_fam_mom", "gpc", [{"product_id": "gpc-para-01", "qty": 1}])
    assert v["state"] == "PENDING_APPROVAL"


async def test_other_otc_medicine_needs_approval(st):
    pharmacy_settings(st)
    _, v = await buy(st, "m_fam_mom", "gpc", [{"product_id": "gpc-ibu-01", "qty": 1}])
    assert v["state"] == "PENDING_APPROVAL" and v["approvers"] == ["გიორგი"]


async def test_prescription_medicine_is_always_denied(st):
    pharmacy_settings(st)
    st.control.update_settings("org_family", "m_fam_owner", "pol_family_household", {"standing_items": [
        {"item_id": "st_amox", "merchant_id": "gpc", "product_id": "gpc-amox-01", "max_qty": 1, "max_unit_price": 1000}]})
    _, v = await buy(st, "m_fam_mom", "gpc", [{"product_id": "gpc-amox-01", "qty": 1}])
    assert v["state"] == "DENIED" and "PRESCRIPTION_REQUIRED" in v["reason_codes"]
    assert any("აფთიაქ" in r for r in v["reasons_ka"])


async def test_medicine_denied_by_default_policy(st):
    st.control.update_settings("org_family", "m_fam_owner", "pol_family_household", {
        "merchants": {"allow": ["zoommer", "alta", "dressup", "gpc"]}})
    _, v = await buy(st, "m_fam_mom", "gpc", [{"product_id": "gpc-para-01", "qty": 1}])
    assert v["state"] == "DENIED" and "CATEGORY_DENIED" in v["reason_codes"]


# ---------- approve & suggest ----------
async def test_approver_suggests_alternative_and_spender_accepts(st):
    _, v = await buy(st, "m_fam_mom", "zoommer", [{"product_id": "zm-kettle-02", "qty": 1}], alternatives=["zm-kettle-01", "zm-kettle-03"])
    assert v["state"] == "PENDING_APPROVAL"
    detail = st.control.request_detail(v["request_id"])
    assert [a["product_id"] for a in detail["alternatives"]] == ["zm-kettle-01", "zm-kettle-03"]
    s = st.control.suggest(v["request_id"], "m_fam_owner", "zm-kettle-01", comment="ეს უფრო იაფია")
    assert s["state"] == "REJECTED" and s["suggestion"]["product_id"] == "zm-kettle-01"
    assert "zm-kettle-01" in s["next_step"]
    # the spender accepts: the new cart is pre-approved by the suggesting approver (bound to that exact item)
    _, v2 = await buy(st, "m_fam_mom", "zoommer", [{"product_id": "zm-kettle-01", "qty": 1}])
    assert v2["state"] == "AUTHORIZED" and v2["approved_by"] == ["გიორგი"] and v2["payment_mandate_id"]
    # the pre-approval is single use
    _, v3 = await buy(st, "m_fam_mom", "zoommer", [{"product_id": "zm-kettle-01", "qty": 1}])
    assert v3["state"] == "PENDING_APPROVAL"


async def test_keeping_original_choice_needs_fresh_approval(st):
    _, v = await buy(st, "m_fam_mom", "zoommer", [{"product_id": "zm-kettle-02", "qty": 1}], alternatives=["zm-kettle-01"])
    st.control.suggest(v["request_id"], "m_fam_owner", "zm-kettle-01")
    _, again = await buy(st, "m_fam_mom", "zoommer", [{"product_id": "zm-kettle-02", "qty": 1}])
    assert again["state"] == "PENDING_APPROVAL"


async def test_suggestion_must_be_an_allowed_item_from_the_same_shop(st):
    _, v = await buy(st, "m_fam_mom", "zoommer", [{"product_id": "zm-kettle-02", "qty": 1}])
    with pytest.raises(ControlError):
        st.control.suggest(v["request_id"], "m_fam_owner", "zm-gift-01")  # gift cards are denied
    with pytest.raises(ControlError):
        st.control.suggest(v["request_id"], "m_fam_owner", "nope-01")
    with pytest.raises(ControlError):
        st.control.suggest(v["request_id"], "m_fam_mom", "zm-kettle-01")  # requester can't
    assert st.control.request_detail(v["request_id"])["state"] == "PENDING_APPROVAL"


# ---------- limits ask the approver instead of blocking; spender can withdraw to swap ----------
async def test_spender_withdraws_pending_request_and_budget_is_released(st):
    _, v = await buy(st, "m_fam_mom", "zoommer", [{"product_id": "zm-kettle-02", "qty": 1}], alternatives=["zm-kettle-01"])
    assert v["state"] == "PENDING_APPROVAL"
    reserved = st.control.allowance(st.session("m_fam_mom"))["budget"]["pending_tetri"]
    assert reserved > 0
    with pytest.raises(ControlError):  # nobody else can withdraw it
        st.control.withdraw(v["request_id"], "m_fam_owner")
    w = st.control.withdraw(v["request_id"], "m_fam_mom", "swap")
    assert w["state"] == "WITHDRAWN"
    assert st.control.allowance(st.session("m_fam_mom"))["budget"]["pending_tetri"] == 0
    with pytest.raises(ControlError):  # and the approver can no longer approve it
        st.control.vote(v["request_id"], "m_fam_owner", "approve")


async def test_small_order_over_the_monthly_budget_goes_to_approval(st):
    st.control.update_settings("org_family", "m_fam_owner", "pol_family_household",
                               {"budget": {"amount": 500, "period": "month"}, "on_limit_exceeded": "ESCALATE"})
    _, v = await buy(st, "m_fam_mom", "dressup", [{"product_id": "du-socks-01", "qty": 1}])  # under the 40 GEL auto limit
    assert v["state"] == "PENDING_APPROVAL" and "BUDGET_EXCEEDED" in v["reason_codes"]
    assert "არ იბლოკება" in st.control.allowance(st.session("m_fam_mom"))["rules_ka"]


async def test_order_over_the_per_order_limit_goes_to_approval(st):
    st.control.update_settings("org_family", "m_fam_owner", "pol_family_household", {"per_item_max": 1000, "on_limit_exceeded": "ESCALATE"})
    _, v = await buy(st, "m_fam_mom", "zoommer", [{"product_id": "zm-kettle-01", "qty": 1}])
    assert v["state"] == "PENDING_APPROVAL" and "PER_ITEM_MAX" in v["reason_codes"]

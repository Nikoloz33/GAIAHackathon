"""Gateway mappers: Control requests/policies <-> the JSON shapes Pavle's pages expect."""
import pytest

from control.policy.schema import Policy
from gateway import views as v

DOC = {
    "budget": {"amount": 30000, "currency": "GEL", "period": "month"}, "per_item_max": 15000,
    "categories": {"allow": ["kitchen_appliances", "medicines"], "deny": ["gift_cards", "alcohol"]},
    "merchants": {"allow": ["zoommer", "gpc"]},
    "approval_rules": [
        {"if": "category in [medicines]", "then": "APPROVE", "approvers": ["role:approver"], "quorum": 1},
        {"if": "total <= 4000", "then": "AUTO_WITH_VETO", "veto_window_minutes": 120},
        {"if": "total > 4000", "then": "APPROVE", "approvers": ["role:approver"], "quorum": 1},
    ],
}


def req(state="PENDING_APPROVAL", **kw):
    r = {"request_id": "req_1", "state": state, "merchant_id": "zoommer", "amount_tetri": 5900, "decision": "APPROVE",
         "cart": {"items": [{"product_id": "zm-kettle-01", "title_ka": "ჩაიდანი", "qty": 1}], "shipping_tetri": 0},
         "reasons": [], "reasons_ka": [], "votes": [], "eligible": ["m_fam_owner"], "created_at": "2026-12-06T10:00:00+04:00",
         "spender_words": ["ჩაიდანი გამიფუჭდა"], "authority_hash": "h1"}
    r.update(kw)
    return r


PRODUCTS = {"zoommer:zm-kettle-01": {"image_url": "/media/k1.png", "delivery_days": 2, "title_ka": "ჩაიდანი"},
            "zoommer:zm-kettle-03": {"image_url": "/media/k3.png", "delivery_days": 1, "title_ka": "იაფი ჩაიდანი"}}


def test_sku_roundtrip_and_bad_sku():
    assert v.split_sku(v.sku("gpc", "gpc-286")) == ("gpc", "gpc-286")
    with pytest.raises(ValueError):
        v.split_sku("nocolon")


def test_options_from_cards_dedupes_sorts_and_caps():
    items = [{"id": f"p{i}", "merchant_id": "zoommer", "price_tetri": 1000 - i, "title_ka": f"x{i}"} for i in range(10)]
    cards = [{"type": "products", "items": items + items[:2]}, {"type": "text"}]
    out = v.options_from_cards(cards, {"zoommer": "ზუმერი"})
    assert len(out) == 8 and out[0]["price_tetri"] == 991 and out[0]["shop"] == "ზუმერი"
    assert len({o["sku"] for o in out}) == 8


def test_user_proposal_maps_states():
    p = v.user_proposal(req(), PRODUCTS, set())
    assert p["status"] == "AWAITING_PAYER_APPROVAL" and p["quote"]["total"] == 5900
    assert p["quote"]["lines"][0]["image_url"] == "/media/k1.png"
    assert v.user_proposal(req("CAPTURED"), PRODUCTS, set())["status"] == "PAID"


def test_user_proposal_pending_suggestion_until_handled():
    sug = {"product_id": "zm-kettle-03", "title_ka": "იაფი ჩაიდანი", "qty": 1, "price_tetri": 3900}
    p = v.user_proposal(req("REJECTED", suggestion=sug), PRODUCTS, set())
    assert p["status"] == "AWAITING_SHOPPER_ACCEPTANCE" and p["quote"]["total"] == 3900 and p["suggestion"]
    assert v.user_proposal(req("REJECTED", suggestion=sug), PRODUCTS, {"req_1"})["status"] == "DECLINED_BY_PAYER"


def test_admin_request_status_per_member():
    assert v.admin_request(req(), "m_fam_owner", PRODUCTS, {}, set())["status"] == "AWAITING_PAYER_APPROVAL"
    voted = req(votes=[{"member_id": "m_fam_owner", "vote": "approve"}])
    assert v.admin_request(voted, "m_fam_owner", PRODUCTS, {}, set())["status"] == "WAITING_OTHERS"
    assert v.admin_request(req(), "m_other", PRODUCTS, {}, set())["status"] == "WAITING_OTHERS"


def test_admin_request_held_veto_only_for_vetoers():
    r = req("HELD", capture_mode="deferred", veto_deadline="2026-12-06T12:00:00+04:00", vetoers=["m_fam_owner"])
    assert v.admin_request(r, "m_fam_owner", PRODUCTS, {}, set())["can_veto"] is True
    assert v.admin_request(r, "m_fam_mom", PRODUCTS, {}, set())["can_veto"] is False


def test_admin_request_alternatives_carry_photos_and_index():
    r = req(alternatives=[{"product_id": "zm-kettle-03", "title_ka": "იაფი ჩაიდანი", "price_tetri": 3900}])
    a = v.admin_request(r, "m_fam_owner", PRODUCTS, {"zoommer": "ზუმერი"}, set())["alternatives"][0]
    assert a["index"] == 0 and a["img"] == "/media/k3.png" and a["price"] == 39.0 and a["shop"] == "ზუმერი"


def test_admin_shows_spender_own_words_not_tile_tap():
    r = req(spender_words=["ჩაიდანი გამიფუჭდა", v.CHOICE_PREFIX + " ჩაიდანი (zoommer, product_id=zm-kettle-01), 1 ცალი."])
    assert v.admin_request(r, "m_fam_owner", PRODUCTS, {}, set())["words"] == "ჩაიდანი გამიფუჭდა"
    assert v.spender_words([v.CHOICE_PREFIX + " x"]) == v.CHOICE_PREFIX + " x"
    assert v.spender_words(None) == ""


def test_checks_trace():
    rs = [{"code": "PRESCRIPTION_REQUIRED", "kind": "hard", "text_ka": "რეცეპტური"},
          {"code": "FIREWALL_MEDIUM", "kind": "signal", "text_ka": "საეჭვო"}]
    out = {c["n"]: c["result"] for c in v.checks(rs, "DENIED")}
    assert out[3] == "fail" and out[5] == "flag" and out[1] == "pass" and out[9] == "fail"
    assert v.checks([], "APPROVE")[-1]["result"] == "info"


def test_limits_from_policy():
    lim, cats = v.limits_from_policy(DOC)
    assert lim == {"month": 300, "order": 150, "auto": 40} and cats == {}


def test_settings_changes_swaps_auto_threshold_and_adds_category_limits():
    ch = v.settings_changes(DOC, categories=["kitchen_appliances", "medicines"], shops=["zoommer"],
                            limits={"month": 200, "order": 100, "auto": 30}, category_limits={"medicines": 20})
    conds = [r["if"] for r in ch["approval_rules"]]
    # a category limit asks the approver instead of blocking, like every other limit
    assert conds[0] == "category in [medicines] and total > 2000" and ch["approval_rules"][0]["then"] == "APPROVE"
    assert ch["approval_rules"][0]["approvers"] == ["role:approver"] and ch["on_limit_exceeded"] == "ESCALATE"
    assert "total <= 3000" in conds and "total > 3000" in conds and "total <= 4000" not in conds
    assert ch["budget"] == {"amount": 20000} and ch["per_item_max"] == 10000
    Policy.model_validate({**DOC, **ch, "budget": {**DOC["budget"], **ch["budget"]}, "policy_id": "p", "org_id": "o",
                           "applies_to": {"roles": ["spender"]}, "destinations": ["d"]})
    # round trip
    lim, cats = v.limits_from_policy({**DOC, **ch})
    assert lim == {"month": 200, "order": 100, "auto": 30} and cats == {"medicines": 20}
    # editing again replaces the category limit instead of stacking it
    again = v.settings_changes({**DOC, **ch}, categories=["kitchen_appliances", "medicines"], shops=["zoommer"],
                               limits=lim, category_limits={"medicines": 25})
    assert sum(1 for r in again["approval_rules"] if r["if"].startswith("category in [medicines] and")) == 1


def test_settings_changes_moves_newly_allowed_category_out_of_deny():
    ch = v.settings_changes(DOC, categories=["kitchen_appliances", "alcohol"], shops=["zoommer"],
                            limits={"month": 300, "order": 150, "auto": 40}, category_limits={})
    assert ch["categories"] == {"allow": ["kitchen_appliances", "alcohol"], "deny": ["gift_cards"]}


@pytest.mark.parametrize("limits,cats,shops", [
    ({"month": 100, "order": 200, "auto": 10}, ["x"], ["zoommer"]),     # order > month
    ({"month": 300, "order": 100, "auto": 150}, ["x"], ["zoommer"]),    # auto > order
    ({"month": 300, "order": 100, "auto": "abc"}, ["x"], ["zoommer"]),  # not a number
    ({"month": 300, "order": 100, "auto": 10}, [], ["zoommer"]),         # nothing allowed
    ({"month": 300, "order": 100}, ["x"], ["zoommer"]),                  # missing key
])
def test_settings_changes_rejects_inconsistent(limits, cats, shops):
    with pytest.raises(v.SettingsError):
        v.settings_changes(DOC, categories=cats, shops=shops, limits=limits, category_limits={})


def test_settings_changes_auto_must_stay_below_approval_threshold():
    doc = {**DOC, "approval_rules": [{"if": "total <= 4000", "then": "AUTO_WITH_VETO"},
                                     {"if": "total <= 6000", "then": "APPROVE", "approvers": ["role:approver"]}]}
    with pytest.raises(v.SettingsError):
        v.settings_changes(doc, categories=["x"], shops=["zoommer"], limits={"month": 300, "order": 100, "auto": 70}, category_limits={})


def test_settings_changes_enables_auto_when_policy_had_none():
    doc = {**DOC, "approval_rules": [{"if": "always", "then": "APPROVE", "approvers": ["role:approver"]}]}
    ch = v.settings_changes(doc, categories=["x"], shops=["zoommer"], limits={"month": 300, "order": 100, "auto": 20}, category_limits={})
    assert ch["approval_rules"][0] == {"if": "total <= 2000", "then": "AUTO_WITH_VETO", "veto_window_minutes": 120}


def test_exceeded_limit_is_a_flag_when_it_only_asks_for_approval():
    over = [{"code": "BUDGET_EXCEEDED", "kind": "limit", "text_ka": "ბიუჯეტი"}]
    assert {c["n"]: c["result"] for c in v.checks(over, "PENDING_APPROVAL")}[4] == "flag"
    assert {c["n"]: c["result"] for c in v.checks(over, "DENIED")}[4] == "fail"


def test_user_proposal_offers_alternatives_only_while_pending():
    r = {"request_id": "r1", "merchant_id": "extra", "state": "PENDING_APPROVAL", "amount_tetri": 6400, "authority_hash": "h",
         "cart": {"items": [{"product_id": "p1", "title_ka": "ჩაიდანი", "qty": 1}], "shipping_tetri": 500},
         "alternatives": [{"product_id": "p2", "title_ka": "სხვა ჩაიდანი", "price_tetri": 3000}]}
    out = v.user_proposal(r, {}, set())
    assert out["status"] == "AWAITING_PAYER_APPROVAL"
    assert out["alternatives"][0]["index"] == 0 and out["alternatives"][0]["quote"]["total"] == 3500
    assert v.user_proposal({**r, "state": "CAPTURED"}, {}, set())["alternatives"] == []
    assert v.user_proposal({**r, "state": "WITHDRAWN"}, {}, set())["status"] == "CANCELED"


def test_how_a_purchase_was_decided_survives_the_payment_state():
    base = {"decision": "HELD", "reason_codes": []}
    assert v.how_decided({**base, "capture_mode": "deferred"}) == "AUTO_WITH_VETO"
    assert v.how_decided({**base, "capture_mode": "immediate", "votes": [{"vote": "approve"}]}) == "APPROVED"
    assert v.how_decided({**base, "capture_mode": "immediate", "reason_codes": ["STANDING_ITEM"]}) == "AUTO"

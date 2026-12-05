from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from control.policy.conditions import ConditionError, parse
from control.policy.engine import EvalContext, evaluate
from control.policy.schema import Policy

TB = ZoneInfo("Asia/Tbilisi")
NOON = datetime(2026, 12, 6, 12, 0, tzinfo=TB)


def school_policy(**over):
    base = {
        "policy_id": "pol_teacher_default", "org_id": "org_school",
        "applies_to": {"role": "spender"},
        "budget": {"amount": 20000, "currency": "GEL", "period": "month"},
        "per_item_max": 8000, "on_limit_exceeded": "ESCALATE",
        "categories": {"allow": ["stationery", "books", "lab_supplies", "classroom_equipment"], "deny": ["gift_cards", "alcohol", "tobacco", "medicines"]},
        "merchants": {"allow": ["zoommer", "alta"]},
        "destinations": ["dest_school_office"],
        "approval_rules": [
            {"if": "total <= 4000", "then": "AUTO_WITH_VETO", "veto_window_minutes": 120},
            {"if": "total <= 30000", "then": "APPROVE", "approvers": ["role:approver"], "quorum": 1},
            {"if": "total > 30000", "then": "APPROVE", "approvers": ["m_director", "m_accountant"], "quorum": 2},
        ],
        "velocity": {"max_orders_per_day": 3},
        "quiet_hours": {"from": "23:00", "to": "08:00", "action": "QUEUE"},
        "max_quantity_per_item": 5,
    }
    base.update(over)
    return Policy.model_validate(base)


def cart(items, merchant="alta", dest="dest_school_office", shipping=0):
    its = [{"product_id": f"p{i}", "category": c, "qty": q, "unit_price_tetri": p, "line_total_tetri": p * q, "title_ka": "x"}
           for i, (c, p, q) in enumerate(items)]
    sub = sum(i["line_total_tetri"] for i in its)
    return {"cart_id": "cart_1", "merchant_id": merchant, "items": its, "subtotal_tetri": sub, "shipping_tetri": shipping,
            "total_tetri": sub + shipping, "destination_ref": dest, "expires_at": "2099-01-01T00:00:00+00:00"}


def ctx(policy=None, c=None, **over):
    base = dict(policy=policy or school_policy(), cart=c or cart([("stationery", 1070, 3)]), cart_signature_valid=True,
                merchant_in_registry=True, org_merchants={"zoommer", "alta"}, org_destinations={"dest_school_office"},
                budget_used=0, orders_today=0, findings=[], now_local=NOON)
    base.update(over)
    return EvalContext(**base)


def codes(d):
    return {r.code for r in d.reasons}


# ---------- conditions ----------
@pytest.mark.parametrize("src,ctxv,expected", [
    ("total <= 4000", {"total": 4000}, True),
    ("total <= 4000", {"total": 4001}, False),
    ("total > 100 and quantity < 3", {"total": 200, "quantity": 2}, True),
    ("category in [stationery, books]", {"categories": ["stationery", "books"]}, True),
    ("category in [stationery]", {"categories": ["stationery", "electronics"]}, False),
    ("merchant == alta", {"merchant": "alta"}, True),
    ("always", {}, True),
])
def test_conditions(src, ctxv, expected):
    assert parse(src).eval(ctxv) is expected


@pytest.mark.parametrize("src", ["__import__('os')", "total <= 4000 or 1", "total <= abc", "price < 5", "total <=", "category in stationery", "x" * 400])
def test_conditions_reject_malicious_or_malformed(src):
    with pytest.raises(ConditionError):
        parse(src)


# ---------- schema ----------
def test_schema_accepts_claude_md_example_and_role_alias():
    p = school_policy()
    assert p.applies_to.roles == ["spender"]


def test_schema_rejects_gap_in_rules():
    with pytest.raises(ValidationError, match="gap"):
        school_policy(approval_rules=[{"if": "total <= 4000", "then": "AUTO"}, {"if": "total > 5000", "then": "DENY"}])


def test_schema_rejects_approve_without_approvers_and_bad_condition():
    with pytest.raises(ValidationError):
        school_policy(approval_rules=[{"if": "always", "then": "APPROVE"}])
    with pytest.raises(ValidationError):
        school_policy(approval_rules=[{"if": "total <= eval(1)", "then": "AUTO"}])


# ---------- decisions ----------
def test_small_purchase_auto_with_veto():
    d = evaluate(ctx())  # 3 boxes of markers, 32.10 GEL
    assert d.action == "AUTO_WITH_VETO" and d.rule_index == 0 and not d.escalated


def test_mid_purchase_needs_one_approver():
    d = evaluate(ctx(c=cart([("stationery", 6000, 1)])))
    assert d.action == "APPROVE" and d.rule_index == 1


def test_projector_over_limits_escalates_to_quorum_two():
    d = evaluate(ctx(c=cart([("classroom_equipment", 45000, 1)], merchant="zoommer"), budget_used=3210))
    assert d.action == "APPROVE" and d.rule_index == 2
    assert {"PER_ITEM_MAX", "BUDGET_EXCEEDED"} <= codes(d)
    assert d.rule.quorum == 2


def test_limit_exceeded_with_deny_policy_denies():
    d = evaluate(ctx(policy=school_policy(on_limit_exceeded="DENY"), c=cart([("stationery", 9000, 1)])))
    assert d.action == "DENY" and "PER_ITEM_MAX" in codes(d)


def test_escalate_turns_auto_into_first_approve_rule():
    d = evaluate(ctx(c=cart([("stationery", 1000, 1)]), budget_used=19500))
    assert d.action == "APPROVE" and d.rule_index == 1 and d.escalated


@pytest.mark.parametrize("over,code", [
    ({"c": cart([("gift_cards", 1000, 1)])}, "CATEGORY_DENIED"),
    ({"c": cart([("electronics", 1000, 1)])}, "CATEGORY_NOT_ALLOWED"),
    ({"c": cart([("stationery", 1000, 1)], merchant="dressup")}, "MERCHANT_NOT_ALLOWED"),
    ({"merchant_in_registry": False}, "MERCHANT_NOT_REGISTERED"),
    ({"c": cart([("stationery", 1000, 1)], dest="dest_elsewhere")}, "DESTINATION_NOT_ALLOWED"),
    ({"cart_signature_valid": False}, "CART_SIGNATURE_INVALID"),
    ({"policy_active": False}, "POLICY_INACTIVE"),
    ({"intent_signature_valid": False}, "INTENT_SIGNATURE_INVALID"),
    ({"findings": [{"severity": "high", "rule_id": "payment_redirection", "source": "product:al-kettle-01"}]}, "FIREWALL_HIGH"),
])
def test_hard_checks_deny(over, code):
    d = evaluate(ctx(**over))
    assert d.action == "DENY" and code in codes(d)


def test_expired_policy_and_cart():
    assert "POLICY_EXPIRED" in codes(evaluate(ctx(policy=school_policy(expires_at="2026-01-01T00:00:00+04:00"))))
    c = cart([("stationery", 1000, 1)])
    c["expires_at"] = "2020-01-01T00:00:00+00:00"
    assert "CART_EXPIRED" in codes(evaluate(ctx(c=c)))


@pytest.mark.parametrize("over,code", [
    ({"orders_today": 3}, "VELOCITY"),
    ({"c": cart([("stationery", 100, 6)])}, "QUANTITY"),
    ({"findings": [{"severity": "medium", "rule_id": "urgency", "source": "session"}]}, "FIREWALL_MEDIUM"),
    ({"price_changed": True}, "PRICE_CHANGED"),
])
def test_soft_signals_escalate_small_purchase_to_approval(over, code):
    d = evaluate(ctx(**over))
    assert d.action == "APPROVE" and code in codes(d) and d.escalated


def test_low_findings_are_informational():
    d = evaluate(ctx(findings=[{"severity": "low", "rule_id": "x", "source": "s"}]))
    assert d.action == "AUTO_WITH_VETO"


def test_quiet_hours_queue_including_overnight_window():
    late = datetime(2026, 12, 6, 23, 30, tzinfo=TB)
    early = datetime(2026, 12, 7, 7, 59, tzinfo=TB)
    assert evaluate(ctx(now_local=late)).action == "QUEUE"
    assert evaluate(ctx(now_local=early)).action == "QUEUE"
    assert evaluate(ctx(now_local=datetime(2026, 12, 7, 8, 0, tzinfo=TB))).action == "AUTO_WITH_VETO"


def test_quiet_hours_can_be_switched_off_for_night_testing():
    late = datetime(2026, 12, 6, 23, 30, tzinfo=TB)
    assert evaluate(ctx(now_local=late, quiet_hours_enabled=False)).action == "AUTO_WITH_VETO"


def test_hard_deny_beats_quiet_hours():
    late = datetime(2026, 12, 6, 23, 30, tzinfo=TB)
    assert evaluate(ctx(now_local=late, c=cart([("gift_cards", 100, 1)]))).action == "DENY"


def test_pool_budget():
    d = evaluate(ctx(pool_budget=50000, pool_used=49000))
    assert "POOL_BUDGET_EXCEEDED" in codes(d) and d.action == "APPROVE"


def test_deny_rule():
    p = school_policy(approval_rules=[{"if": "total <= 4000", "then": "AUTO"}, {"if": "total > 4000", "then": "DENY"}])
    assert evaluate(ctx(policy=p, c=cart([("stationery", 5000, 1)]))).action == "DENY"


def test_escalate_without_approve_rule_denies():
    p = school_policy(approval_rules=[{"if": "always", "then": "AUTO"}])
    d = evaluate(ctx(policy=p, orders_today=10))
    assert d.action == "DENY" and "NO_APPROVAL_RULE" in codes(d)


def test_reasons_have_georgian_text():
    d = evaluate(ctx(c=cart([("gift_cards", 1000, 1)])))
    assert all(r.text_ka and r.text_en for r in d.reasons)

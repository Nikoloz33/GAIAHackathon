"""Deterministic decision pipeline. Pure function: same inputs -> same decision. No LLM, no I/O.

Order: hard checks (DENY) -> limits (on_limit_exceeded) -> soft signals (ESCALATE) -> quiet hours -> rule by total.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Any, Literal

from common import clock
from common.money import fmt_gel

from .schema import ApprovalRule, Policy

DecisionAction = Literal["AUTO", "AUTO_WITH_VETO", "APPROVE", "DENY", "QUEUE"]


@dataclass(frozen=True)
class Reason:
    code: str
    kind: Literal["hard", "limit", "soft", "info"]
    text_ka: str
    text_en: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class EvalContext:
    policy: Policy
    cart: dict[str, Any]  # merchant-signed cart payload
    cart_signature_valid: bool
    merchant_in_registry: bool
    org_merchants: set[str]
    org_destinations: set[str]
    budget_used: int  # spent + reserved in this policy's budget scope & period
    orders_today: int
    findings: list[dict[str, Any]]
    now_local: datetime
    policy_active: bool = True
    intent_signature_valid: bool = True
    pool_budget: int | None = None
    pool_used: int = 0
    price_changed: bool = False
    quiet_hours_enabled: bool = True  # QUIET_HOURS_ENABLED=false skips the policy's quiet hours (night testing)


@dataclass
class Decision:
    action: DecisionAction
    reasons: list[Reason]
    rule_index: int | None = None
    rule: ApprovalRule | None = None
    escalated: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {"action": self.action, "rule_index": self.rule_index, "escalated": self.escalated,
                "reasons": [r.__dict__ for r in self.reasons]}


def _in_quiet_hours(now: datetime, frm: str, to: str) -> bool:
    t = now.timetz().replace(tzinfo=None)
    a, b = time.fromisoformat(frm), time.fromisoformat(to)
    return (a <= t < b) if a <= b else (t >= a or t < b)


def evaluate(ctx: EvalContext) -> Decision:
    p, c = ctx.policy, ctx.cart
    items = c.get("items") or []
    total = int(c.get("total_tetri", 0))
    merchant = c.get("merchant_id")
    reasons: list[Reason] = []
    hard = lambda code, ka, en, **d: reasons.append(Reason(code, "hard", ka, en, d))  # noqa: E731

    # ---------- hard checks ----------
    if not ctx.policy_active:
        hard("POLICY_INACTIVE", "წესები არ არის აქტიური.", "Policy is not active.")
    if not ctx.intent_signature_valid:
        hard("INTENT_SIGNATURE_INVALID", "წესების ხელმოწერა არასწორია.", "Intent mandate signature is invalid.")
    if p.expires_at and clock.parse(p.expires_at) <= ctx.now_local:
        hard("POLICY_EXPIRED", "წესების ვადა ამოიწურა.", "Policy has expired.")
    if not ctx.cart_signature_valid:
        hard("CART_SIGNATURE_INVALID", "კალათის ხელმოწერა ვერ დადასტურდა.", "Cart signature could not be verified.")
    if c.get("expires_at") and clock.parse(c["expires_at"]) <= ctx.now_local:
        hard("CART_EXPIRED", "კალათის ვადა ამოიწურა.", "Cart has expired.")
    if c.get("currency", "GEL") != "GEL":
        hard("CURRENCY", "მხოლოდ ლარით გადახდაა დაშვებული.", "Only GEL is allowed.")
    if not ctx.merchant_in_registry:
        hard("MERCHANT_NOT_REGISTERED", "ეს მაღაზია არ არის დადასტურებულ სიაში.", "Merchant is not in the verified registry.", merchant=merchant)
    elif merchant not in ctx.org_merchants or (p.merchants.allow and merchant not in p.merchants.allow):
        hard("MERCHANT_NOT_ALLOWED", "ამ მაღაზიიდან ყიდვა წესებით არ არის დაშვებული.", "Purchases from this merchant are not allowed.", merchant=merchant)
    dest = c.get("destination_ref")
    if dest not in ctx.org_destinations or (p.destinations and dest not in p.destinations):
        hard("DESTINATION_NOT_ALLOWED", "მიწოდების მისამართი დაშვებული არ არის.", "Delivery destination is not allowed.", destination=dest)
    for it in items:
        cat = it.get("category")
        if cat in p.categories.deny:
            hard("CATEGORY_DENIED", f"კატეგორია „{cat}“ აკრძალულია.", f"Category '{cat}' is denied.", category=cat)
        elif p.categories.allow and cat not in p.categories.allow:
            hard("CATEGORY_NOT_ALLOWED", f"კატეგორია „{cat}“ დაშვებულ სიაში არ არის.", f"Category '{cat}' is not on the allow list.", category=cat)
    high = [f for f in ctx.findings if f.get("severity") == "high"]
    if high:
        hard("FIREWALL_HIGH", "აღმოჩენილია თაღლითობის ან მანიპულაციის მცდელობა.", "A scam/manipulation attempt was detected.",
             rules=sorted({f.get("rule_id") for f in high}), sources=sorted({f.get("source") for f in high}))
    if any(r.kind == "hard" for r in reasons):
        return Decision("DENY", reasons)

    # ---------- limits ----------
    limit_hit = False
    max_item = max((it.get("unit_price_tetri", 0) for it in items), default=0)
    if p.per_item_max is not None and max_item > p.per_item_max:
        limit_hit = True
        reasons.append(Reason("PER_ITEM_MAX", "limit", f"ერთი ნივთის ფასი აღემატება ლიმიტს ({fmt_gel(p.per_item_max)}).",
                              f"Item price exceeds the per-item limit ({fmt_gel(p.per_item_max)}).", {"limit": p.per_item_max, "price": max_item}))
    remaining = p.budget.amount - ctx.budget_used
    if total > remaining:
        limit_hit = True
        reasons.append(Reason("BUDGET_EXCEEDED", "limit", f"თანხა აღემატება დარჩენილ ბიუჯეტს ({fmt_gel(max(remaining, 0))}).",
                              f"Total exceeds the remaining budget ({fmt_gel(max(remaining, 0))}).", {"remaining": remaining, "total": total}))
    if ctx.pool_budget is not None and total > ctx.pool_budget - ctx.pool_used:
        limit_hit = True
        reasons.append(Reason("POOL_BUDGET_EXCEEDED", "limit", "ორგანიზაციის საერთო ბიუჯეტი არ არის საკმარისი.",
                              "The organisation's pooled budget is insufficient.", {"remaining": ctx.pool_budget - ctx.pool_used}))
    escalate = False
    if limit_hit:
        if p.on_limit_exceeded == "DENY":
            return Decision("DENY", reasons)
        escalate = True

    # ---------- soft signals ----------
    if p.velocity and ctx.orders_today >= p.velocity.max_orders_per_day:
        reasons.append(Reason("VELOCITY", "soft", "დღიური შეკვეთების ლიმიტი ამოიწურა.", "Daily order limit reached.",
                              {"orders_today": ctx.orders_today}))
        if p.velocity.action == "DENY":
            return Decision("DENY", reasons)
        escalate = True
    if any(it.get("qty", 1) > p.max_quantity_per_item for it in items):
        reasons.append(Reason("QUANTITY", "soft", "რაოდენობა ჩვეულებრივზე დიდია.", "Unusually large quantity.",
                              {"max": p.max_quantity_per_item}))
        escalate = True
    medium = [f for f in ctx.findings if f.get("severity") == "medium"]
    if medium:
        reasons.append(Reason("FIREWALL_MEDIUM", "soft", "საეჭვო ნიშნები — საჭიროა ადამიანის დადასტურება.",
                              "Suspicious signals - a human must confirm.", {"rules": sorted({f.get("rule_id") for f in medium})}))
        escalate = True
    if ctx.price_changed:
        reasons.append(Reason("PRICE_CHANGED", "soft", "ფასი შეიცვალა ძიების შემდეგ.", "Price changed since search."))
        escalate = True

    # ---------- quiet hours ----------
    queued = False
    if p.quiet_hours and ctx.quiet_hours_enabled and _in_quiet_hours(ctx.now_local, p.quiet_hours.from_, p.quiet_hours.to):
        reasons.append(Reason("QUIET_HOURS", "info", f"ღამის საათებია ({p.quiet_hours.from_}–{p.quiet_hours.to}).",
                              f"Quiet hours ({p.quiet_hours.from_}-{p.quiet_hours.to}).", {}))
        if p.quiet_hours.action == "DENY":
            return Decision("DENY", reasons)
        if p.quiet_hours.action == "ESCALATE":
            escalate = True
        else:
            queued = True

    # ---------- rule by total ----------
    rctx = {"total": total, "max_item_price": max_item, "quantity": sum(it.get("qty", 1) for it in items),
            "item_count": len(items), "categories": [it.get("category") for it in items], "merchant": merchant}
    match = p.matching_rule(rctx)
    if match is None:
        reasons.append(Reason("NO_RULE", "hard", "შესაბამისი წესი ვერ მოიძებნა.", "No approval rule matched."))
        return Decision("DENY", reasons)
    idx, rule = match
    if rule.then == "DENY":
        reasons.append(Reason("RULE_DENY", "hard", "ეს შენაძენი წესებით აკრძალულია.", "This purchase is denied by policy.", {"rule": idx}))
        return Decision("DENY", reasons, idx, rule)
    if escalate and rule.then in ("AUTO", "AUTO_WITH_VETO"):
        approve = next(((i, r) for i, r in enumerate(p.approval_rules) if r.then == "APPROVE"), None)
        if approve is None:
            reasons.append(Reason("NO_APPROVAL_RULE", "hard", "დადასტურების წესი არ არსებობს.", "No approval rule to escalate to."))
            return Decision("DENY", reasons)
        idx, rule = approve
    action: DecisionAction = "QUEUE" if queued else rule.then  # type: ignore[assignment]
    if rule.then == "APPROVE" and not any(r.code == "APPROVAL_REQUIRED" for r in reasons):
        reasons.append(Reason("APPROVAL_REQUIRED", "info", "ამ თანხისთვის საჭიროა დადასტურება.", "Approval is required for this amount.",
                              {"quorum": rule.quorum}))
    return Decision(action, reasons, idx, rule, escalated=escalate)

"""Pure mappings between Nika's backend (Control requests, policies) and the JSON shapes Pavle's pages expect.

No I/O here, so every mapping is unit-tested (tests/unit/test_gateway_views.py). The pages keep Pavle's design;
these functions decide what they show.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from common import clock

# ---------------------------------------------------------------- spender (User page)
USER_STATUS = {  # Control state -> Pavle proposal status (the page already knows how to talk about these)
    "PROPOSED": "PAYMENT_PENDING", "QUEUED": "QUEUED", "PENDING_APPROVAL": "AWAITING_PAYER_APPROVAL",
    "AUTHORIZED": "PAYMENT_PENDING", "EXECUTING": "PAYMENT_PENDING", "HELD": "PAYMENT_PENDING",
    "AWAITING_PAYER": "BANK_AUTH", "CAPTURED": "PAID", "FAILED": "DECLINED", "REJECTED": "DECLINED_BY_PAYER",
    "DENIED": "DENIED", "EXPIRED": "EXPIRED", "VOIDED": "CANCELED", "WITHDRAWN": "CANCELED", "PARTIALLY_REFUNDED": "REFUNDED", "REFUNDED": "REFUNDED",
}
STATUS_KA = {
    "AWAITING_PAYER_APPROVAL": "ელოდება დადასტურებას", "AWAITING_SHOPPER_ACCEPTANCE": "გელოდებათ თქვენ",
    "PAYMENT_PENDING": "გადახდა მუშავდება", "BANK_AUTH": "გადახდის გვერდზე", "PAID": "გადახდილია", "DECLINED": "ბანკმა უარყო",
    "DECLINED_BY_PAYER": "არ დადასტურდა", "DENIED": "დაიბლოკა", "EXPIRED": "ვადა გავიდა", "CANCELED": "გაუქმდა",
    "REFUNDED": "დაბრუნებულია", "QUEUED": "დილით დამუშავდება", "HELD": "გაუქმება შესაძლებელია", "WAITING_OTHERS": "სხვა დამმტკიცებელს ელოდება",
}


CHOICE_PREFIX = "ვირჩევ ამას:"  # the gateway's message when the spender taps a tile (not their own words)


def spender_words(words: list[str] | None) -> str:
    """What the approver should read: the spender's own last words, not the tile-tap message the gateway wrote."""
    words = [w for w in words or [] if w]
    own = [w for w in words if not w.startswith(CHOICE_PREFIX)]
    return (own or words or [""])[-1]


def epoch(iso: str | None) -> float:
    return clock.parse(iso).timestamp() if iso else 0.0


def delivery_date(days: int | None, today: date | None = None) -> str:
    return ((today or clock.now_local().date()) + timedelta(days=int(days or 1))).isoformat()


def sku(merchant_id: str, product_id: str) -> str:
    return f"{merchant_id}:{product_id}"


def split_sku(s: str) -> tuple[str, str]:
    m, _, p = (s or "").partition(":")
    if not m or not p:
        raise ValueError("bad sku")
    return m, p


def option_item(p: dict[str, Any], shop_name: str) -> dict[str, Any]:
    """A search result -> a product tile."""
    return {"sku": sku(p["merchant_id"], p["id"]), "title_ka": p.get("title_ka") or p.get("title_en") or p["id"],
            "image_url": p.get("image_url") or "/static/icon.svg", "shop": shop_name, "delivery_date": delivery_date(p.get("delivery_days")),
            "total_gel": round(int(p.get("price_tetri", 0)) / 100, 2), "price_tetri": int(p.get("price_tetri", 0)), "quantity": 1,
            "merchant_id": p["merchant_id"], "product_id": p["id"]}


def options_from_cards(cards: list[dict[str, Any]], shop_names: dict[str, str]) -> list[dict[str, Any]]:
    seen, out = set(), []
    for c in cards:
        if c.get("type") != "products":
            continue
        for p in c.get("items") or []:
            if not p.get("id") or not p.get("merchant_id"):
                continue
            k = sku(p["merchant_id"], p["id"])
            if k not in seen:
                seen.add(k)
                out.append(option_item(p, shop_names.get(p["merchant_id"], p["merchant_id"])))
    return sorted(out, key=lambda i: i["price_tetri"])[:8]


def _quote(merchant_id: str, items: list[dict], total: int, products: dict[str, dict]) -> dict[str, Any]:
    lines, days = [], 1
    for it in items:
        info = products.get(sku(merchant_id, it["product_id"]), {})
        days = max(days, int(info.get("delivery_days") or 1))
        lines.append({"sku": sku(merchant_id, it["product_id"]), "title_ka": it.get("title_ka") or info.get("title_ka", it["product_id"]),
                      "quantity": int(it.get("qty", 1)), "image_url": info.get("image_url") or "/static/icon.svg"})
    return {"lines": lines, "total": int(total), "delivery_date": delivery_date(days), "merchant_id": merchant_id}


def how_decided(r: dict[str, Any]) -> str | None:
    """Why a purchase went ahead, for the spender's wording. Control's `decision` follows the payment state once paying
    starts, so read it from the request itself: a veto window = bought automatically within the limit; votes = approved;
    the standing list = AUTO with no window."""
    if r.get("capture_mode") == "deferred":
        return "AUTO_WITH_VETO"
    if any(v.get("vote") == "approve" for v in r.get("votes") or []):
        return "APPROVED"
    if "STANDING_ITEM" in (r.get("reason_codes") or []):
        return "AUTO"
    return r.get("decision")


def user_proposal(r: dict[str, Any], products: dict[str, dict], handled: set[str]) -> dict[str, Any]:
    """Control request detail -> Pavle proposal view for the User page."""
    cart = r.get("cart") or {}
    primary = _quote(r["merchant_id"], cart.get("items", []), r["amount_tetri"], products)
    status = USER_STATUS.get(r["state"], r["state"])
    quote = primary
    sug = r.get("suggestion")
    if r["state"] == "REJECTED" and sug and r["request_id"] not in handled:
        status = "AWAITING_SHOPPER_ACCEPTANCE"
        quote = _quote(r["merchant_id"], [{"product_id": sug["product_id"], "title_ka": sug["title_ka"], "qty": sug["qty"]}],
                       int(sug["price_tetri"]) * int(sug["qty"]) + int(cart.get("shipping_tetri", 0)), products)
    alts = []
    if r["state"] == "PENDING_APPROVAL":  # while it waits for approval the spender may swap it for one the agent compared
        items = cart.get("items") or [{}]
        qty = int(items[0].get("qty", 1)) if len(items) == 1 else 1
        alts = [{"index": i, "eligible": True, "authority_hash": r.get("authority_hash") or "",
                 "quote": _quote(r["merchant_id"], [{"product_id": a["product_id"], "title_ka": a.get("title_ka"), "qty": qty}],
                                 int(a.get("price_tetri") or 0) * qty + int(cart.get("shipping_tetri", 0)), products)}
                for i, a in enumerate(r.get("alternatives") or []) if a.get("product_id")]
    return {"proposal_id": r["request_id"], "status": status, "status_ka": STATUS_KA.get(status, status),
            "decision": how_decided(r), "reasons_ka": r.get("reasons_ka") or [],
            "quote": quote, "primary_quote": primary, "alternatives": alts, "authority_hash": r.get("authority_hash") or "",
            "created_at": epoch(r.get("created_at")), "suggestion": sug if status == "AWAITING_SHOPPER_ACCEPTANCE" else None}


# ---------------------------------------------------------------- approver (Admin page)
CHECKS = [  # (n, label, reason codes that make this check fail/flag)
    (1, "ხელმოწერილი კალათა და დადასტურებული მაღაზია", {"CART_SIGNATURE_INVALID", "MERCHANT_NOT_REGISTERED", "MERCHANT_NOT_ALLOWED", "CART_EXPIRED", "CURRENCY"}),
    (2, "დაბლოკილი მიწოდების მისამართი", {"DESTINATION_NOT_ALLOWED"}),
    (3, "კატეგორია და წამლის წესები", {"CATEGORY_DENIED", "CATEGORY_NOT_ALLOWED", "PRESCRIPTION_REQUIRED", "MEDICINE_UNCLASSIFIED", "RULE_DENY"}),
    (4, "ლიმიტები და ბიუჯეტი", {"PER_ITEM_MAX", "BUDGET_EXCEEDED", "POOL_BUDGET_EXCEEDED"}),
    (5, "ფაირვოლი: თაღლითობა და ინექცია", {"FIREWALL_HIGH", "FIREWALL_MEDIUM"}),
    (6, "სიხშირე, რაოდენობა, ფასის ცვლილება", {"VELOCITY", "QUANTITY", "PRICE_CHANGED"}),
    (7, "წესების ხელმოწერა, ვადა, შეჩერება", {"PAUSED", "POLICY_INACTIVE", "INTENT_SIGNATURE_INVALID", "POLICY_EXPIRED", "NO_POLICY"}),
]


def checks(reasons: list[dict[str, Any]], decision: str | None) -> list[dict[str, Any]]:
    by_code = {r["code"]: r for r in reasons or []}
    out = []
    for n, label, codes in CHECKS:
        hit = [by_code[c] for c in codes if c in by_code]
        # a limit that was exceeded only fails the check when it blocked the purchase; otherwise it is why approval is asked
        blocking = ("hard", "limit") if decision in ("DENIED", "DENY") else ("hard",)
        result = "fail" if any(h["kind"] in blocking for h in hit) else ("flag" if hit else "pass")
        out.append({"n": n, "label": label + (": " + "; ".join(h["text_ka"] for h in hit) if hit else ""), "result": result})
    std = by_code.get("STANDING_ITEM")
    if decision in ("AUTO", "APPROVED") or std:
        out.append({"n": 9, "label": "უფლებამოსილება: " + (std["text_ka"] if std else "წესების ფარგლებში"), "result": "pass"})
    elif decision in ("DENIED", "DENY"):
        out.append({"n": 9, "label": "უფლებამოსილება: დადასტურებაც ვერ გადაფარავს", "result": "fail"})
    else:
        out.append({"n": 9, "label": "უფლებამოსილება: საჭიროა დადასტურება", "result": "info"})
    return out


def _tile(merchant_id: str, product_id: str, title: str, price_tetri: int, products: dict[str, dict], shop: str) -> dict[str, Any]:
    info = products.get(sku(merchant_id, product_id), {})
    return {"img": info.get("image_url") or "/static/icon.svg", "name": title, "shop": shop,
            "when": delivery_date(info.get("delivery_days")), "price": round(price_tetri / 100, 2)}


def admin_request(r: dict[str, Any], member_id: str, products: dict[str, dict], shop_names: dict[str, str], handled: set[str]) -> dict[str, Any]:
    cart = r.get("cart") or {}
    items = cart.get("items") or []
    shop = shop_names.get(r["merchant_id"], r["merchant_id"])
    first = items[0] if items else {"product_id": "?", "title_ka": "?", "qty": 1}
    title = first.get("title_ka", "") + (f" × {first['qty']}" if int(first.get("qty", 1)) > 1 else "") + (f" (+{len(items) - 1})" if len(items) > 1 else "")
    main = _tile(r["merchant_id"], first["product_id"], title, r["amount_tetri"], products, shop)
    voted = {v["member_id"] for v in r.get("votes") or []}
    eligible = [e["member_id"] if isinstance(e, dict) else e for e in r.get("eligible") or []]
    st = r["state"]
    if st == "PENDING_APPROVAL":
        status = "AWAITING_PAYER_APPROVAL" if member_id in eligible and member_id not in voted else "WAITING_OTHERS"
    elif st == "HELD" and r.get("capture_mode") == "deferred" and r.get("veto_deadline"):
        status = "HELD"
    elif st == "REJECTED" and r.get("suggestion") and r["request_id"] not in handled:
        status = "AWAITING_SHOPPER_ACCEPTANCE"
    else:
        status = USER_STATUS.get(st, st)
    alts = [{**_tile(r["merchant_id"], a["product_id"], a.get("title_ka") or a["product_id"], int(a.get("price_tetri") or 0) * int(first.get("qty", 1)),
                     products, shop), "index": i, "product_id": a["product_id"], "authority_hash": r.get("authority_hash")}
            for i, a in enumerate(r.get("alternatives") or [])]
    for a in alts:  # alternatives the agent compared carry their own photo when the product lookup has it
        info = products.get(sku(r["merchant_id"], a["product_id"]), {})
        a["img"] = info.get("image_url") or a["img"]
    words = spender_words(r.get("spender_words"))
    return {"id": r["request_id"], "status": status, "decision": "AUTO" if r.get("decision") == "AUTO" else r.get("decision"),
            "words": words[:140], "created_at": epoch(r.get("created_at")), "main": main, "alternatives": alts,
            "checks": checks(r.get("reasons") or [], r.get("decision")), "reasons": r.get("reasons_ka") or [],
            "risk": bool(r.get("findings")) or any(c.startswith("FIREWALL") for c in r.get("reason_codes") or []),
            "authority_hash": r.get("authority_hash"), "checkout_url": r.get("approval_url"),
            "spender": r.get("spender"), "can_veto": status == "HELD" and member_id in (r.get("vetoers") or []),
            "veto_deadline": r.get("veto_deadline")}


# ---------------------------------------------------------------- sponsor settings <-> policy document
CAT_LIMIT = re.compile(r"^category in \[(\w+)\] and total > (\d+)$")
AUTO_RULE = re.compile(r"^total <= (\d+)$")


def auto_threshold(rules: list[dict]) -> int:
    for r in rules:
        m = AUTO_RULE.match(r.get("if", "").strip())
        if m and r.get("then") in ("AUTO", "AUTO_WITH_VETO"):
            return int(m.group(1))
    return 0


def limits_from_policy(doc: dict[str, Any]) -> tuple[dict[str, int], dict[str, int]]:
    rules = doc.get("approval_rules") or []
    month = int(doc["budget"]["amount"]) // 100
    order = int(doc.get("per_item_max") or doc["budget"]["amount"]) // 100
    cats = {m.group(1): int(m.group(2)) // 100 for r in rules if r.get("then") in ("APPROVE", "DENY") and (m := CAT_LIMIT.match(r.get("if", "").strip()))}
    return {"month": month, "order": order, "auto": auto_threshold(rules) // 100}, cats


class SettingsError(ValueError):
    pass


def settings_changes(doc: dict[str, Any], *, categories: list[str], shops: list[str], limits: dict[str, Any],
                     category_limits: dict[str, Any]) -> dict[str, Any]:
    """The Admin sidebar's settings -> a Control settings edit (new signed policy version)."""
    try:
        month, order, auto = (int(limits[k]) for k in ("month", "order", "auto"))
        cat_lim = {k: int(v) for k, v in (category_limits or {}).items()}
    except (KeyError, TypeError, ValueError) as e:
        raise SettingsError("ლიმიტები უნდა იყოს მთელი თანხები") from e
    if not (1 <= order <= month) or not (0 <= auto <= order):
        raise SettingsError("ლიმიტები არათანმიმდევრულია: ავტომატური ≤ ერთი შეკვეთა ≤ თვის ბიუჯეტი")
    if not categories or not shops:
        raise SettingsError("აირჩიეთ მინიმუმ ერთი კატეგორია და ერთი მაღაზია")
    rules = [r for r in doc.get("approval_rules") or [] if not (r.get("then") in ("APPROVE", "DENY") and CAT_LIMIT.match(r.get("if", "").strip()))]
    old, new = auto_threshold(rules), auto * 100
    if old != new:
        later = [int(m.group(1)) for r in rules if (m := AUTO_RULE.match(r.get("if", "").strip())) and r.get("then") not in ("AUTO", "AUTO_WITH_VETO")]
        if any(new >= t for t in later):
            raise SettingsError("ავტომატური ლიმიტი დადასტურების ზღვარზე ნაკლები უნდა იყოს")
        swapped = []
        for r in rules:
            cond = r.get("if", "").strip()
            if cond == f"total <= {old}":
                r = {**r, "if": f"total <= {new}"}
            elif cond == f"total > {old}":
                r = {**r, "if": f"total > {new}"}
            swapped.append(r)
        rules = swapped
        if old == 0 and new and not any(AUTO_RULE.match(r.get("if", "").strip()) and r.get("then") in ("AUTO", "AUTO_WITH_VETO") for r in rules):
            rules = [{"if": f"total <= {new}", "then": "AUTO_WITH_VETO", "veto_window_minutes": 120}] + rules
    # Limits never block on their own: a category limit, the per-order limit and the monthly budget send the purchase to
    # the approver (on_limit_exceeded=ESCALATE). Only categories, prescriptions, shops and scam signals are hard blocks.
    rules = [{"if": f"category in [{k}] and total > {v * 100}", "then": "APPROVE", "approvers": ["role:approver"], "quorum": 1,
              "timeout_minutes": 120} for k, v in sorted(cat_lim.items()) if k in categories] + rules
    deny = [c for c in (doc.get("categories") or {}).get("deny", []) if c not in categories]
    return {"budget": {"amount": month * 100}, "per_item_max": order * 100, "on_limit_exceeded": "ESCALATE",
            "categories": {"allow": list(categories), "deny": deny},
            "merchants": {"allow": list(shops)}, "approval_rules": rules}

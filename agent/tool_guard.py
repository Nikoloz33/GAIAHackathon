"""Local contracts for model-callable tools. Discovery cannot grant additional authority."""
from common.firewall_privacy import findings


CONTROL = {
    "get_my_allowance": set(),
    "propose_payment": {"merchant_id", "cart_id", "justification", "alternatives"},
    "get_payment_status": {"request_id"},
    "report_suspicious": {"text", "context"},
}
MERCHANT = {
    "search_products": {"query", "category", "brand", "min_price_tetri", "max_price_tetri",
                        "in_stock", "sort", "limit", "offset"},
    "list_categories": set(),
    "get_product": {"product_id"},
    "create_checkout": {"items", "destination_ref"},
    "update_checkout": {"cart_id", "items"},
    "complete_checkout": {"cart_id", "payment_mandate_id"},
    "get_order": {"order_id"},
    "request_return": {"order_id", "reason", "items", "photos"},
}


def blocked_reason(server: str, tool: str, args: dict) -> str | None:
    """Why this call must not be dispatched, or None. Structural only: unknown tools, unexpected or nested arguments,
    and private data leaving for a shop. A suspicious chat message does NOT remove tools (Control escalates instead)."""
    contract = CONTROL if server == "control" else MERCHANT
    if tool not in contract:
        return "unknown tool"
    if args.keys() - contract[tool]:
        return "unexpected tool argument"
    for key, value in args.items():
        if key == "items" and isinstance(value, list):
            if any(not isinstance(item, dict) or item.keys() - {"product_id", "qty"}
                   or any(isinstance(v, (dict, list)) for v in item.values()) for item in value):
                return "invalid cart item"
        elif isinstance(value, dict) or (isinstance(value, list) and
                (key not in {"photos", "alternatives"} or any(not isinstance(v, str) for v in value))):
            return "invalid tool argument"
    if findings(args):
        return "private data in tool arguments"
    return None

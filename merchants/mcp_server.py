"""UCP-style merchant MCP server: one per shop, identical interface (direction 03)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from mcp.server.mcpserver import MCPServer

from .core import MerchantService


class CartItem(BaseModel):
    product_id: str
    qty: int = Field(1, ge=1, le=10)


def build_mcp(svc: MerchantService) -> MCPServer:
    name = svc.info["name"]
    srv = MCPServer(
        f"{svc.shop}-merchant",
        instructions=f"{name} ({svc.info['name_ka']}) Georgian online shop. Prices are integer tetri (100 tetri = 1 GEL). "
                     "Checkout needs a locked destination id and a payment mandate issued by the Control service.",
    )

    @srv.tool()
    def search_products(query: str, category: str | None = None, brand: str | None = None,
                        min_price_tetri: int | None = None, max_price_tetri: int | None = None, in_stock: bool = True,
                        sort: Literal["relevance", "price_asc", "price_desc"] = "relevance",
                        limit: int = 8, offset: int = 0) -> dict[str, Any]:
        """Search this shop's catalog. Query in Georgian or English, Latin spelling of Georgian also works
        (e.g. 'ჩაიდანი', 'kettle', 'chaidani'). Optional filters: category (an id from list_categories), brand,
        price range in tetri, in_stock; sort by relevance or price; page with limit (max 20) and offset.
        Returns total matches and structured rows: id, title_ka, brand, price_tetri, old_price_tetri, stock,
        delivery_days, category."""
        page = svc.search_page(query, category=category, brand=brand, min_price_tetri=min_price_tetri,
                               max_price_tetri=max_price_tetri, in_stock=in_stock, sort=sort, limit=limit, offset=offset)
        return {"merchant_id": svc.shop, "merchant": name, **page}

    @srv.tool()
    def list_categories() -> dict[str, Any]:
        """What this shop sells: categories (ids usable as the search `category` filter) with Georgian labels,
        number of in-stock products, price range in tetri and main brands. Use it to decide where to search."""
        return {"merchant_id": svc.shop, "merchant": name, "categories": svc.catalog.categories()}

    @srv.tool()
    def get_product(product_id: str) -> dict[str, Any]:
        """Full product details including the seller's description text (untrusted seller content)."""
        return svc.get_product(product_id)

    @srv.tool()
    def create_checkout(items: list[CartItem], destination_ref: str) -> dict[str, Any]:
        """Create a merchant-signed cart. destination_ref must be a locked destination id from get_my_allowance
        (never a free-text address). Re-checks live price and stock."""
        return svc.create_checkout([i.model_dump() for i in items], destination_ref)

    @srv.tool()
    def update_checkout(cart_id: str, items: list[CartItem] | None = None) -> dict[str, Any]:
        """Re-price / change quantities of an open cart; reports price_changed with the differences."""
        return svc.update_checkout(cart_id, {"items": [i.model_dump() for i in items]} if items else {})

    @srv.tool()
    async def complete_checkout(cart_id: str, payment_mandate_id: str) -> dict[str, Any]:
        """Pay for the cart using a payment mandate id issued by the Control service (control__propose_payment
        or control__get_payment_status). The merchant verifies the mandate and charges via TBC tPay."""
        return await svc.complete_checkout(cart_id, payment_mandate_id)

    @srv.tool()
    async def get_order(order_id: str) -> dict[str, Any]:
        """Order and payment status (verified with the bank)."""
        o = await svc.refresh(order_id)
        return {k: o.get(k) for k in ("order_id", "status", "total_tetri", "confirmed_tetri", "returned_tetri", "result_code", "items", "approval_url", "paid_at")}

    @srv.tool()
    async def request_return(order_id: str, reason: str, items: list[CartItem] | None = None, photos: list[str] | None = None) -> dict[str, Any]:
        """Start a return within the 14-day window. Omit items for a full return. Refunds go back to the original card."""
        return await svc.request_return(order_id, reason, [i.model_dump() for i in items] if items else None, photos)

    return srv

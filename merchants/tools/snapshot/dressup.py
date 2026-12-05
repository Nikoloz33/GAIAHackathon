"""Dressup (PrestaShop). Category listing as JSON (what the site's own filters request), in Georgian and English."""
from __future__ import annotations

from typing import Any

from .client import PoliteClient
from .normalize import clean_text, guess_brand, product, tetri

BASE = "https://dressup.ge"
JSON_HEADERS = {"Accept": "application/json, text/javascript, */*; q=0.01", "X-Requested-With": "XMLHttpRequest"}


def _listing(c: PoliteClient, cat: dict[str, Any], cap: int, lang: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    page = 1
    canonical = c.final_url(f"{BASE}/{lang}/{cat['id']}-{cat['slug']}")  # ka slugs differ; page 1 has no ?page
    while len(out) < cap:
        params = {"page": page, "from-xhr": ""} if page > 1 else {"from-xhr": ""}
        data = c.get_json(canonical, params=params, headers=JSON_HEADERS)
        rows = data.get("products") or []
        out += rows
        pag = data.get("pagination") or {}
        if not rows or page >= int(pag.get("pages_count") or 1):
            break
        page += 1
    return out[:cap]


def _image(p: dict[str, Any]) -> str | None:
    cover = p.get("cover") or {}
    if isinstance(cover, dict):
        for size in ("large", "medium"):
            if isinstance(cover.get(size), dict) and cover[size].get("url"):
                return cover[size]["url"]
        by = cover.get("bySize") or {}
        for size in ("large_default", "home_default", "medium_default", "small_default"):
            if isinstance(by.get(size), dict) and by[size].get("url"):
                return by[size]["url"]
    return None


def collect(c: PoliteClient, scope: dict[str, Any], snap: str, log=print) -> list[dict[str, Any]]:
    products: dict[str, dict[str, Any]] = {}
    for cat in scope["categories"]:
        cap = int(cat.get("cap", scope["cap"]))
        en = _listing(c, cat, cap, "en")
        ka = {str(p.get("id_product")): p for p in _listing(c, cat, cap, "ka")}
        log(f"  dressup {cat['id']} {cat['slug']}: {len(en)} products")
        for p in en:
            idp = str(p.get("id_product"))
            pid = f"du-{idp}"
            price = tetri(p.get("price_amount"))
            if pid in products or not price:
                continue
            k = ka.get(idp) or {}
            qty = p.get("quantity")
            try:
                stock, src = int(qty), "quantity"
            except (TypeError, ValueError):
                stock, src = (5 if p.get("available_for_order", "1") in ("1", 1, True) else 0), "flag"
            brand = p.get("manufacturer_name") or guess_brand(p.get("name") or "")
            products[pid] = product(
                pid=pid, title_ka=k.get("name") or p.get("name") or "", title_en=p.get("name"),
                category=cat["taxonomy"], price_tetri=price, old_price_tetri=tetri(p.get("regular_price_amount")),
                stock=stock, stock_source=src, delivery_days=int(scope["delivery_days"]), image_url=_image(p),
                description_ka=clean_text(k.get("description_short") or p.get("description_short")),
                attributes={"reference": p.get("reference")} if p.get("reference") else {},
                source_url=p.get("link") or p.get("url"), snapshot_at=snap, brand=brand,
                shop_category=k.get("category_name") or p.get("category_name"),
                tags=[cat["slug"].replace("-", " "), p.get("category_name"), k.get("category_name")],
            )
    return list(products.values())

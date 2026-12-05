"""Extra.ge (Angular SSR marketplace). Data comes from the transfer state the server embeds in its own pages
(<script id="ng-state">): page 1 of each category listing (robots.txt disallows the paging parameter) and
product pages for brand + description."""
from __future__ import annotations

import json
import re
from typing import Any

from .client import PoliteClient
from .normalize import clean_text, guess_brand, product, tetri

BASE = "https://extra.ge"
_STATE = re.compile(r'<script id="ng-state" type="application/json">(.*?)</script>', re.S)


def _state(html: str) -> dict[str, Any]:
    m = _STATE.search(html)
    return json.loads(m.group(1)) if m else {}


def _category_page(c: PoliteClient, slug: str, cat_id: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    st = _state(c.get(f"{BASE}/catalog/{slug}/{cat_id}"))
    listing = next((v for k, v in st.items() if k.startswith("catalog-products-categories")), {}) or {}
    info = (st.get(f"ssr:category:{cat_id}") or {}).get("data") or {}
    return listing.get("products") or [], info


def _detail(c: PoliteClient, p: dict[str, Any]) -> dict[str, Any]:
    url = f"{BASE}/product/{p['productSlug']}/{p['productSecondaryId']}/{p.get('offerSecondaryId') or p['id']}"
    st = _state(c.get(url))
    return st.get(f"product-{p['productSecondaryId']}") or {}


def collect(c: PoliteClient, scope: dict[str, Any], snap: str, log=print) -> list[dict[str, Any]]:
    products: dict[str, dict[str, Any]] = {}
    details_cap = int(scope.get("details_cap", 15))
    queue: list[tuple[dict[str, Any], str, int, str]] = [(cat, cat["slug"], cat["id"], cat["slug"]) for cat in scope["categories"]]
    seen_cats: set[int] = set()
    while queue:
        cat, slug, cat_id, label = queue.pop(0)
        if cat_id in seen_cats:
            continue
        seen_cats.add(cat_id)
        try:
            rows, info = _category_page(c, slug, cat_id)
        except Exception as e:
            log(f"  extra {cat_id} {slug}: {type(e).__name__}: {str(e)[:120]}")
            continue
        caption = info.get("caption") or label
        log(f"  extra {cat_id} {caption}: {len(rows)} products")
        if scope.get("subcategories") and cat.get("id") == cat_id:  # one level down from the scoped category
            for sub in (info.get("subCategories") or [])[: int(scope.get("max_subcategories", 6))]:
                queue.append((cat, sub.get("originalSlug") or sub["slug"].split("/")[-1], sub["id"], sub.get("caption") or ""))
        for i, p in enumerate(rows[: int(cat.get("cap", scope["cap"]))]):
            oid = p.get("offerSecondaryId") or p.get("id")
            pid = f"ex-{oid}"
            price = tetri(p.get("offerDiscountPrice") or p.get("discountPrice")) or tetri(p.get("offerPrice") or p.get("originalPrice"))
            if pid in products or not price or p.get("ageContentRestriction"):
                continue
            d: dict[str, Any] = {}
            if i < details_cap:
                try:
                    d = _detail(c, p)
                except Exception as e:
                    log(f"    detail {oid}: {type(e).__name__}")
            title = d.get("title") or p.get("productTitle") or ""
            products[pid] = product(
                pid=pid, title_ka=title, title_en=None, category=cat["taxonomy"], price_tetri=price,
                old_price_tetri=tetri(p.get("offerPrice") or p.get("originalPrice")),
                stock=int(p.get("quantity") or 0), stock_source="quantity", delivery_days=int(scope["delivery_days"]),
                image_url=p.get("productMainImageUrl") or p.get("productMainImage"),
                description_ka=clean_text(d.get("description")), attributes={},
                source_url=f"{BASE}/product/{p['productSlug']}/{p['productSecondaryId']}/{oid}", snapshot_at=snap,
                brand=d.get("brand") or guess_brand(title), shop_category=caption,
                seller=p.get("sellerCommercialTitle"),
                tags=[caption, info.get("caption"), d.get("backEndCategoryName"), d.get("categoryName")],
            )
    return list(products.values())

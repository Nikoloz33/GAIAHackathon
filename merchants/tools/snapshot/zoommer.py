"""Zoommer (Next.js). Listing: the site's own product API; specs (brand, attributes): public spec endpoint."""
from __future__ import annotations

from typing import Any

from .client import PoliteClient
from .normalize import guess_brand, product, tetri

BASE = "https://zoommer.ge"
LIST = f"{BASE}/api/proxy/v1/Products/v3"
SPECS = f"{BASE}/api/proxy/v1/Products/specificationDetailsV2"
PAGE_SIZE = 50


def _listing(c: PoliteClient, cat_id: int, cap: int, lang: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    page = 1
    while len(out) < cap:
        data = c.get_json(LIST, params={"CategoryId": cat_id, "Page": page, "PageSize": PAGE_SIZE},
                          headers={"Accept-Language": lang})
        rows = data.get("products") or []
        out += rows
        if len(rows) < PAGE_SIZE or len(out) >= int(data.get("productsCount") or 0):
            break
        page += 1
    return out[:cap]


def _url(p: dict[str, Any]) -> str | None:
    for k in ("route", "url", "urlName", "productRoute"):
        v = p.get(k)
        if isinstance(v, str) and v:
            return v if v.startswith("http") else f"{BASE}/{v.lstrip('/')}"
    return None


def collect(c: PoliteClient, scope: dict[str, Any], snap: str, log=print) -> list[dict[str, Any]]:
    products: dict[str, dict[str, Any]] = {}
    specs_cap = int(scope.get("specs_cap", 60))
    for cat in scope["categories"]:
        cap = int(cat.get("cap", scope["cap"]))
        ka = _listing(c, cat["id"], cap, "ka")
        en = {p["id"]: p for p in _listing(c, cat["id"], cap, "en")}
        log(f"  zoommer {cat['id']} {cat['name']}: {len(ka)} products")
        for i, p in enumerate(ka):
            pid = f"zm-{p['id']}"
            price = tetri(p.get("price"))
            if pid in products or not price:
                continue
            attrs: dict[str, Any] = {}
            brand = None
            if i < specs_cap:
                try:
                    sp = c.get_json(SPECS, params={"productId": p["id"]}, headers={"Accept-Language": "ka"})
                except Exception as e:  # one product's specs are not worth the run
                    log(f"    specs {p['id']}: {type(e).__name__}")
                    sp = {}
                for g in sp.get("specificationGroups") or []:
                    for s in g.get("specifications") or []:
                        if s.get("name") and s.get("meaning") and len(attrs) < 14:
                            attrs[s["name"]] = s["meaning"]
                brand = attrs.get("ბრენდი")
            title_en = (en.get(p["id"]) or {}).get("name")
            desc = "\n".join(f"{k}: {v}" for k, v in attrs.items())
            products[pid] = product(
                pid=pid, title_ka=p.get("name") or "", title_en=title_en if title_en != p.get("name") else None,
                category=cat["taxonomy"], price_tetri=price, old_price_tetri=tetri(p.get("previousPrice")),
                # anonymous listings report isInStock=false for everything; buyability is disableBuyButton
                stock=0 if p.get("disableBuyButton") else 10, stock_source="buy_button", delivery_days=int(scope["delivery_days"]),
                image_url=p.get("imageUrl"), description_ka=desc, attributes=attrs, source_url=_url(p), snapshot_at=snap,
                brand=brand or guess_brand(p.get("name") or ""),
                shop_category=" / ".join(x for x in (p.get("parentCategoryName"), p.get("categoryName")) if x),
                tags=[cat["name"], p.get("parentCategoryName"), p.get("categoryName"), title_en,
                      (en.get(p["id"]) or {}).get("parentCategoryName"), (en.get(p["id"]) or {}).get("categoryName")],
            )
    return list(products.values())

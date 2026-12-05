"""Turn shop-specific records into our catalog schema (merchants/catalog.py reads it)."""
from __future__ import annotations

import html
import re
from typing import Any

from common.money import from_decimal

_TAGS = re.compile(r"<[^>]+>")
_WS = re.compile(r"[ \t\r\f\v]+")


def clean_text(s: str | None, limit: int = 1500) -> str:
    """Plain text from seller HTML. Kept verbatim otherwise: the control firewall scans it before the LLM."""
    if not s:
        return ""
    s = html.unescape(_TAGS.sub(" ", s))
    s = "\n".join(_WS.sub(" ", line).strip() for line in s.splitlines())
    s = re.sub(r"\n{3,}", "\n\n", s).strip()
    return s[:limit]


def tetri(gel: Any) -> int | None:
    if gel in (None, "", 0, "0"):
        return None
    try:
        return from_decimal(str(gel).replace("₾", "").replace(",", "").strip())
    except Exception:
        return None


def product(*, pid: str, title_ka: str, title_en: str | None, category: str, price_tetri: int,
            old_price_tetri: int | None, stock: int, stock_source: str, delivery_days: int, image_url: str | None,
            description_ka: str, attributes: dict[str, Any], source_url: str | None, snapshot_at: str,
            brand: str | None = None, shop_category: str | None = None, seller: str | None = None,
            tags: list[str] | None = None) -> dict[str, Any]:
    return {
        "id": pid,
        "title_ka": (title_ka or title_en or "").strip(),
        "title_en": (title_en or None) and title_en.strip(),
        "brand": (brand or None) and brand.strip(),
        "category": category,
        "shop_category": shop_category,
        "price_tetri": price_tetri,
        "old_price_tetri": old_price_tetri if old_price_tetri and old_price_tetri > price_tetri else None,
        "currency": "GEL",
        "stock": max(0, int(stock)),
        "stock_source": stock_source,
        "delivery_days": delivery_days,
        "seller": seller,
        "tags": " ".join(dict.fromkeys(t for t in (tags or []) if t)),
        "image_url": image_url,
        "description_ka": description_ka,
        "attributes": attributes,
        "source_url": source_url,
        "snapshot_at": snapshot_at,
    }


def guess_brand(title: str) -> str | None:
    """First Latin word of a title is usually the brand ("Tefal KO2408 ჩაიდანი" -> Tefal)."""
    m = re.search(r"\b([A-Z][A-Za-z0-9&.+'-]{1,20})\b", title or "")
    return m.group(1) if m else None

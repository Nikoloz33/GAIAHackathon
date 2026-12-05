"""Catalog snapshot loading + search. Snapshots are JSON files; shops are never called live."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

BASE = Path(__file__).resolve().parent

SHOPS: dict[str, dict[str, str]] = {
    "zoommer": {"name": "Zoommer", "name_ka": "ზუმერი"},
    "alta": {"name": "Alta", "name_ka": "ალტა"},
    "dressup": {"name": "Dressup", "name_ka": "დრესაპი"},
}

_WORD = re.compile(r"[\wა-ჿ]+", re.UNICODE)

# Agent-facing fields only. Seed metadata (e.g. red-team markers) never leaves this module.
PUBLIC_FIELDS = ("id", "title_ka", "title_en", "category", "price_tetri", "currency", "stock", "delivery_days", "image_url")


def _tokens(s: str) -> list[str]:
    return [t.lower() for t in _WORD.findall(s or "")]


class Catalog:
    def __init__(self, shop: str, products: list[dict[str, Any]], rules: dict[str, Any]):
        self.shop = shop
        self.products = {p["id"]: p for p in products}
        self.rules = rules

    @classmethod
    def load(cls, shop: str, base: Path = BASE) -> "Catalog":
        d = base / shop
        products = json.loads((d / "catalog.json").read_text(encoding="utf-8"))
        rules_path = d / "store_rules.json"
        rules = json.loads(rules_path.read_text(encoding="utf-8")) if rules_path.exists() else {}
        return cls(shop, products, rules)

    def get(self, product_id: str) -> dict[str, Any] | None:
        return self.products.get(product_id)

    def public(self, p: dict[str, Any]) -> dict[str, Any]:
        return {k: p.get(k) for k in PUBLIC_FIELDS} | {"merchant_id": self.shop}

    def detail(self, p: dict[str, Any]) -> dict[str, Any]:
        return self.public(p) | {"description_ka": p.get("description_ka", ""), "attributes": p.get("attributes", {})}

    def search(self, query: str, *, category: str | None = None, max_price_tetri: int | None = None,
               in_stock: bool = True, limit: int = 8) -> list[dict[str, Any]]:
        q = _tokens(query)
        scored = []
        for p in self.products.values():
            if category and p.get("category") != category:
                continue
            if max_price_tetri is not None and p["price_tetri"] > max_price_tetri:
                continue
            if in_stock and p.get("stock", 0) <= 0:
                continue
            hay = " ".join([p.get("title_ka", ""), p.get("title_en", ""), p.get("category", ""), p.get("tags", "")]).lower()
            hay_tokens = set(_tokens(hay))
            score = 0.0
            for t in q:
                if t in hay_tokens:
                    score += 2
                elif len(t) >= 4 and (t[:-1] in hay or any(h.startswith(t[: max(4, len(t) - 2)]) for h in hay_tokens)):
                    score += 1  # crude stemming for Georgian suffixes (ჩაიდანი / ჩაიდნის)
            if score > 0 or not q:
                scored.append((score, -p["price_tetri"], p))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [self.public(p) for _, _, p in scored[:limit]]

    def shipping_for(self, subtotal: int) -> int:
        free_from = self.rules.get("free_shipping_from_tetri")
        if free_from is not None and subtotal >= free_from:
            return 0
        return int(self.rules.get("shipping_tetri", 0))

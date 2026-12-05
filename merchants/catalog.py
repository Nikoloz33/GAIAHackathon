"""Catalog snapshot loading + search. Snapshots are JSON files; shops are never called live.

Where catalogs live is configuration (`CATALOG_DIR`): the demo uses real public snapshots in
merchants/catalogs/, tests use a frozen synthetic world in tests/fixtures/catalogs/. Each directory has a
shops.json (the merchant registry) and one folder per shop with catalog.json, store_rules.json and
redteam.json (seed-only metadata; may also carry SYNTHETIC poisoned listings that are merged in at load).

Search is a weighted inverted index built at load time. Georgian and Latin spellings meet through the
transliteration skeleton ("chaidani" finds „ჩაიდანი“), and Georgian case suffixes are handled by prefix
stems („ჩაიდნის“ ~ „ჩაიდანი“).
"""
from __future__ import annotations

import bisect
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from common.translit import skeleton

# Our shared category taxonomy (policies allow/deny these ids). Labels let the agent and the index speak Georgian.
TAXONOMY: dict[str, tuple[str, str]] = {
    "kitchen_appliances": ("სამზარეულოს ტექნიკა", "Kitchen appliances"),
    "home_appliances": ("საყოფაცხოვრებო ტექნიკა", "Home appliances"),
    "home_goods": ("სახლის ნივთები", "Home goods"),
    "personal_care": ("პირადი მოვლა", "Personal care"),
    "clothing": ("ტანსაცმელი", "Clothing"),
    "shoes": ("ფეხსაცმელი", "Shoes"),
    "footwear": ("ფეხსაცმელი", "Footwear"),
    "stationery": ("საკანცელარიო ნივთები", "Stationery"),
    "office_supplies": ("საოფისე ნივთები", "Office supplies"),
    "books": ("წიგნები", "Books"),
    "lab_supplies": ("ლაბორატორიული ნივთები", "Lab supplies"),
    "classroom_equipment": ("საკლასო აღჭურვილობა", "Classroom equipment"),
    "electronics": ("ელექტრონიკა", "Electronics"),
    "computers": ("კომპიუტერები", "Computers"),
    "phones": ("ტელეფონები", "Phones"),
    "kids": ("საბავშვო", "Kids"),
    "gift_cards": ("სასაჩუქრე ბარათები", "Gift cards"),
    "alcohol": ("ალკოჰოლი", "Alcohol"),
    "tobacco": ("თამბაქო", "Tobacco"),
    "medicines": ("მედიკამენტები", "Medicines"),
    "health_devices": ("სამედიცინო მოწყობილობები", "Health devices"),
    "grocery": ("სურსათი", "Grocery"),
}

_WORD = re.compile(r"[\wა-ჿ]+", re.UNICODE)

# Agent-facing fields only. Seed metadata (red-team markers, `synthetic`, tags) never leaves this module.
PUBLIC_FIELDS = ("id", "title_ka", "title_en", "brand", "category", "price_tetri", "old_price_tetri", "currency",
                 "stock", "delivery_days", "image_url")
DETAIL_FIELDS = ("shop_category", "seller", "source_url", "med_group")
SORTS = ("relevance", "price_asc", "price_desc")
MAX_LIMIT = 20

# field weights: what a match in that field is worth
W_TITLE, W_BRAND, W_OTHER = 3.0, 2.0, 1.0


def _tokens(s: str) -> list[str]:
    return [t.lower() for t in _WORD.findall(s or "")]


# Query-side refinements ported from Ojakhi's search (Pavle): filler words in natural requests ("მინდა ჩაიდნის
# ყიდვა გთხოვთ") must not dilute the all-words ranking, and a few everyday synonyms map to catalog words.
STOP = set("""მინდა მჭირდება მსურს გთხოვ გთხოვთ გამარჯობა გამარჯობათ ყიდვა შეძენა ვიყიდო მიყიდე იყიდე მომიძებნე მიპოვე
მაპოვნინე მირჩიე მირჩიეთ მაჩვენე მაჩვენეთ გაქვთ გაქვს შეგიძლიათ დამეხმარეთ შეიძლება რა რომ და ან თუ რამე რაღაც
კარგი ყველაზე მომეცით შემომთავაზე შემომთავაზეთ ვარიანტი ვარიანტები i want need would like a an the please buy show me
find some do you have can could to for""".split())
PHRASES = {  # longest first; applied to the lowercased query before tokenizing
    "blood pressure monitor": "tonometer", "წნევის აპარატი": "ტონომეტრი", "წნევის საზომი": "ტონომეტრი",
    "სიცხის საზომი": "თერმომეტრი", "წყლის მადუღარა": "ჩაიდანი", "მადუღარა": "ჩაიდანი", "acetaminophen": "paracetamol",
    "შაომი": "xiaomi", "სიაომი": "xiaomi", "შიაომი": "xiaomi", "წამლები": "მედიკამენტები", "წამალი": "მედიკამენტები",
}


def query_tokens(query: str) -> list[str]:
    q = (query or "").lower()
    for phrase in sorted(PHRASES, key=len, reverse=True):
        q = q.replace(phrase, PHRASES[phrase])
    toks = list(dict.fromkeys(_tokens(q)))
    kept = [t for t in toks if t not in STOP]
    return kept or toks


_VOWELS = re.compile(r"[aeiou]")


def _consonants(t: str) -> str:
    """Vowel-less skeleton: Georgian drops stem vowels before case endings (ჩაიდანი -> ჩაიდნის)."""
    return "#" + _VOWELS.sub("", skeleton(t))


def load_shops(base: Path | None = None) -> dict[str, dict[str, str]]:
    from common.config import get_settings
    path = (base or get_settings().catalog_path) / "shops.json"
    return json.loads(path.read_text(encoding="utf-8"))["shops"]


SHOPS: dict[str, dict[str, str]] = load_shops()


class Catalog:
    def __init__(self, shop: str, products: list[dict[str, Any]], rules: dict[str, Any]):
        self.shop = shop
        self.products = {p["id"]: p for p in products}
        self.rules = rules
        self._build_index()

    @classmethod
    def load(cls, shop: str, base: Path | None = None) -> "Catalog":
        from common.config import get_settings
        d = (base or get_settings().catalog_path) / shop
        products = json.loads((d / "catalog.json").read_text(encoding="utf-8"))
        rules_path = d / "store_rules.json"
        rules = json.loads(rules_path.read_text(encoding="utf-8")) if rules_path.exists() else {}
        rt_path = d / "redteam.json"
        if rt_path.exists():  # SYNTHETIC poisoned listings for red-team scenes (real catalogs only)
            extra = json.loads(rt_path.read_text(encoding="utf-8")).get("products", [])
            known = {p["id"] for p in products}
            products = products + [{**p, "synthetic": True} for p in extra if p["id"] not in known]
        return cls(shop, products, rules)

    # ---------------- index ----------------
    def _build_index(self) -> None:
        idx: dict[str, dict[str, float]] = defaultdict(dict)

        def add(pid: str, text: str, w: float) -> None:
            for t in _tokens(text):
                keys = {t, "~" + skeleton(t)}  # raw token and its skeleton ("~"/"#" keep the key spaces apart)
                if len(t) >= 5:
                    keys.add(_consonants(t))
                for key in keys:
                    if idx[key].get(pid, 0) < w:
                        idx[key][pid] = w

        for pid, p in self.products.items():
            add(pid, p.get("title_ka", ""), W_TITLE)
            add(pid, p.get("title_en") or "", W_TITLE)
            add(pid, p.get("brand") or "", W_BRAND)
            label = TAXONOMY.get(p.get("category", ""), ("", ""))
            add(pid, " ".join([p.get("tags") or "", p.get("shop_category") or "", p.get("category", "").replace("_", " "),
                               label[0], label[1]]), W_OTHER)
        self._idx = dict(idx)
        self._vocab = sorted(self._idx)

    def _match(self, t: str) -> dict[str, float]:
        """Best weight per product for one query token: exact > skeleton > stem prefix."""
        out: dict[str, float] = {}

        def take(hits: dict[str, float] | None, factor: float) -> None:
            for pid, w in (hits or {}).items():
                if w * factor > out.get(pid, 0):
                    out[pid] = w * factor

        take(self._idx.get(t), 2.0)
        sk = "~" + skeleton(t)
        take(self._idx.get(sk), 1.6)
        cons = _consonants(t)
        if len(t) >= 5 and len(cons) >= 5:  # syncope + case ending: consonant stem ("#cdns" ~ "#cdn")
            stem = cons[: max(4, len(cons) - 1)]
            i = bisect.bisect_left(self._vocab, stem)
            while i < len(self._vocab) and self._vocab[i].startswith(stem):
                take(self._idx[self._vocab[i]], 0.8)
                i += 1
        if len(t) >= 4:  # Georgian case suffixes / plural: compare stems
            for space, stem in ((t, t[: max(4, len(t) - 2)]), (sk, sk[: max(5, len(sk) - 2)])):
                i = bisect.bisect_left(self._vocab, stem)
                while i < len(self._vocab) and self._vocab[i].startswith(stem):
                    take(self._idx[self._vocab[i]], 1.0)
                    i += 1
        return out

    # ---------------- queries ----------------
    def get(self, product_id: str) -> dict[str, Any] | None:
        return self.products.get(product_id)

    def public(self, p: dict[str, Any]) -> dict[str, Any]:
        return {k: p.get(k) for k in PUBLIC_FIELDS} | {"merchant_id": self.shop}

    def detail(self, p: dict[str, Any]) -> dict[str, Any]:
        return (self.public(p) | {k: p.get(k) for k in DETAIL_FIELDS}
                | {"description_ka": p.get("description_ka", ""), "attributes": p.get("attributes", {})})

    def search_page(self, query: str, *, category: str | None = None, brand: str | None = None,
                    min_price_tetri: int | None = None, max_price_tetri: int | None = None, in_stock: bool = True,
                    sort: str = "relevance", limit: int = 8, offset: int = 0) -> dict[str, Any]:
        limit = max(1, min(int(limit or 8), MAX_LIMIT))
        offset = max(0, int(offset or 0))
        sort = sort if sort in SORTS else "relevance"

        def keep(p: dict[str, Any]) -> bool:
            if category and p.get("category") != category:
                return False
            if brand and (p.get("brand") or "").lower() != brand.lower():
                return False
            if min_price_tetri is not None and p["price_tetri"] < min_price_tetri:
                return False
            if max_price_tetri is not None and p["price_tetri"] > max_price_tetri:
                return False
            return not (in_stock and p.get("stock", 0) <= 0)

        q = query_tokens(query)
        if not q:
            rows = [(0, 0.0, p) for p in self.products.values() if keep(p)]
        else:
            score: dict[str, float] = defaultdict(float)
            hits: dict[str, int] = defaultdict(int)
            for t in q:
                for pid, w in self._match(t).items():
                    score[pid] += w
                    hits[pid] += 1
            rows = [(hits[pid], score[pid], self.products[pid]) for pid in score if keep(self.products[pid])]
            if len(q) > 1 and any(h == len(q) for h, _, _ in rows):  # all words matched beats some words matched
                rows = [r for r in rows if r[0] >= max(2, len(q) - 1)] or rows
        if sort == "price_asc":
            rows.sort(key=lambda r: r[2]["price_tetri"])
        elif sort == "price_desc":
            rows.sort(key=lambda r: -r[2]["price_tetri"])
        else:
            rows.sort(key=lambda r: (-r[0], -r[1], r[2]["price_tetri"]))
        return {"total": len(rows), "offset": offset,
                "results": [self.public(p) for _, _, p in rows[offset: offset + limit]]}

    def search(self, query: str, **kw: Any) -> list[dict[str, Any]]:
        return self.search_page(query, **kw)["results"]

    def categories(self) -> list[dict[str, Any]]:
        """This shop's categories in our taxonomy, with counts and price ranges (in-stock products only)."""
        groups: dict[str, list[int]] = defaultdict(list)
        brands: dict[str, set[str]] = defaultdict(set)
        for p in self.products.values():
            if p.get("stock", 0) > 0:
                groups[p["category"]].append(p["price_tetri"])
                if p.get("brand"):
                    brands[p["category"]].add(p["brand"])
        return sorted(({"category": c, "label_ka": TAXONOMY.get(c, (c, c))[0], "label_en": TAXONOMY.get(c, (c, c))[1],
                        "products": len(v), "min_price_tetri": min(v), "max_price_tetri": max(v),
                        "top_brands": sorted(brands[c])[:8]} for c, v in groups.items()),
                      key=lambda x: -x["products"])

    def shipping_for(self, subtotal: int) -> int:
        free_from = self.rules.get("free_shipping_from_tetri")
        if free_from is not None and subtotal >= free_from:
            return 0
        return int(self.rules.get("shipping_tetri", 0))

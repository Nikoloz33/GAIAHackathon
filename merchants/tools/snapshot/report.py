"""Snapshot report: counts per category and the demo-coverage checks the scenes rely on."""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from merchants.catalog import Catalog


def coverage(base: Path) -> list[tuple[str, bool, str]]:
    cats = {s: Catalog.load(s, base) for s in ("zoommer", "extra", "dressup") if (base / s / "catalog.json").exists()}
    checks = []

    def hits(shop, q, **kw):
        return cats[shop].search(q, limit=20, **kw) if shop in cats else []

    kettle_shops = [s for s in cats if hits(s, "ჩაიდანი", category="kitchen_appliances", min_price_tetri=4000, max_price_tetri=15000)]
    checks.append(("Scene A: kettle 40-150 GEL at 2+ shops", len(kettle_shops) >= 2, ", ".join(kettle_shops)))
    cheap = [r for q in ("მარკერი", "კალამი", "ფანქარი", "რვეული") for r in hits("extra", q, category="stationery", max_price_tetri=3000)]
    checks.append(("Scene C: stationery <= 30 GEL at extra", bool(cheap), f"{len(cheap)} items, e.g. {cheap[0]['title_ka'][:50] if cheap else '-'}"))
    proj = [r for s in ("zoommer", "extra") for r in hits(s, "პროექტორი", category="classroom_equipment")]
    big = [r for r in proj if r["price_tetri"] > 30000]
    small = [r for r in proj if r["price_tetri"] <= 30000]
    checks.append(("Scene C: projector > 300 GEL and a cheaper one", bool(big and small), f"{len(big)} over, {len(small)} under"))
    clothes = hits("dressup", "", category="clothing")
    checks.append(("Fallback: clothing at dressup", bool(clothes), f"{len(clothes)}+ items"))
    return checks


def report(base: Path) -> bool:
    ok = True
    for shop in ("zoommer", "extra", "dressup"):
        if not (base / shop / "catalog.json").exists():
            print(f"{shop}: no catalog")
            continue
        c = Catalog.load(shop, base)
        real = [p for p in c.products.values() if not p.get("synthetic")]
        print(f"\n{shop}: {len(real)} products (+{len(c.products) - len(real)} synthetic red-team)")
        for cat, n in Counter(p["category"] for p in real).most_common():
            prices = sorted(p["price_tetri"] for p in real if p["category"] == cat)
            print(f"  {cat:<22} {n:>5}   {prices[0] / 100:>8.2f} - {prices[-1] / 100:>9.2f} GEL")
    print("\nDemo coverage:")
    for name, passed, detail in coverage(base):
        ok &= passed
        print(f"  {'PASS' if passed else 'FAIL'}  {name}  ({detail})")
    return ok

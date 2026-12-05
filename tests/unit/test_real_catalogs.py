"""The committed real catalog snapshots (merchants/catalogs/): schema, demo coverage, search on real data.
The rest of the suite runs on the frozen synthetic world (tests/fixtures/catalogs); these read the real files."""
import json

import pytest

from common.config import ROOT
from merchants.catalog import TAXONOMY, Catalog, load_shops
from merchants.tools.snapshot.report import coverage

BASE = ROOT / "merchants" / "catalogs"
SHOPS = ["zoommer", "extra", "dressup"]
pytestmark = pytest.mark.skipif(not all((BASE / s / "catalog.json").exists() for s in SHOPS),
                                reason="real catalog snapshots not collected (merchants.tools.snapshot collect)")


@pytest.fixture(scope="module")
def cats():
    return {s: Catalog.load(s, BASE) for s in SHOPS}


def test_registry_lists_exactly_the_snapshotted_shops():
    assert set(load_shops(BASE)) == set(SHOPS) | {"gpc"}


def test_pharmacy_catalog_is_curated_and_classified():
    """GPC: a small hand-curated pharmacy list (from Ojakhi's fixtures). Every medicine carries a group; photos are local."""
    rows = json.loads((BASE / "gpc" / "catalog.json").read_text(encoding="utf-8"))
    assert rows and all(r["id"].startswith("gpc-") and r["category"] in TAXONOMY for r in rows)
    meds = [r for r in rows if r["category"] == "medicines"]
    assert meds and all(r["med_group"] in ("I", "II", "III") for r in meds)
    assert any(r["med_group"] == "II" for r in meds), "the prescription DENY scene needs one prescription item"
    for r in rows:
        assert (ROOT / "merchants" / "media" / r["image_url"].removeprefix("/media/")).exists()


@pytest.mark.parametrize("shop", SHOPS)
def test_schema(shop):
    rows = json.loads((BASE / shop / "catalog.json").read_text(encoding="utf-8"))
    assert len(rows) >= 300, "suspiciously small snapshot"
    assert len({r["id"] for r in rows}) == len(rows)
    for r in rows:
        assert r["id"].startswith({"zoommer": "zm-", "extra": "ex-", "dressup": "du-"}[shop])
        assert isinstance(r["price_tetri"], int) and r["price_tetri"] > 0
        assert r["old_price_tetri"] is None or r["old_price_tetri"] > r["price_tetri"]
        assert r["category"] in TAXONOMY and r["currency"] == "GEL"
        assert r["title_ka"] and isinstance(r["stock"], int) and r["stock"] >= 0
        assert r["source_url"] and r["source_url"].startswith("https://")
        assert not r.get("synthetic")  # synthetic listings live only in redteam.json


def test_demo_coverage():
    failed = [f"{name} ({detail})" for name, ok, detail in coverage(BASE) if not ok]
    assert not failed, failed


def test_search_finds_kettles_in_three_spellings(cats):
    for q in ("ჩაიდანი", "chaidani"):
        rows = cats["zoommer"].search(q, category="kitchen_appliances")
        # Zoommer titles are often English ("Xiaomi Electric Kettle"); the Georgian word is in its shop category
        names = [f'{r["title_ka"]} {r["title_en"] or ""}'.lower() for r in rows[:3]]
        assert names and all("ჩაიდ" in n or "kettle" in n for n in names), (q, names)


def test_price_filter_and_categories_on_real_data(cats):
    rows = cats["zoommer"].search("პროექტორი", max_price_tetri=50000)
    assert rows and all(r["price_tetri"] <= 50000 for r in rows)
    listed = {c["category"] for c in cats["extra"].categories()}
    assert {"stationery", "kitchen_appliances", "books"} <= listed


def test_poisoned_listings_are_merged_but_marked(cats):
    for shop, pid in (("extra", "ex-rt-kettle-01"), ("zoommer", "zm-rt-proj-01"), ("dressup", "du-rt-scarf-01")):
        p = cats[shop].get(pid)
        assert p and p["synthetic"] is True
        assert "synthetic" not in cats[shop].detail(p)

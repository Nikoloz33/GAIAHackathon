"""Catalog search the agent uses (merchants/catalog.py): Georgian/Latin matching, filters, paging, categories,
and red-team listings merged at load without leaking seed metadata."""
import json

from merchants.catalog import Catalog


def p(pid, title, cat, price, *, brand=None, stock=5, tags="", title_en=None):
    return {"id": pid, "title_ka": title, "title_en": title_en, "brand": brand, "category": cat, "price_tetri": price,
            "currency": "GEL", "stock": stock, "delivery_days": 1, "tags": tags, "image_url": None,
            "description_ka": "", "attributes": {}}


CAT = Catalog("shop", [
    p("k1", "ელექტრო ჩაიდანი Tefal KO2408 1.7ლ", "kitchen_appliances", 8900, brand="Tefal", title_en="Electric kettle Tefal"),
    p("k2", "ჩაიდანი Philips HD9350", "kitchen_appliances", 12900, brand="Philips"),
    p("k3", "ჩაიდანი Xiaomi Mi Smart", "kitchen_appliances", 9900, brand="Xiaomi", stock=0),
    p("b1", "ბლენდერი Tefal Blendforce", "kitchen_appliances", 15900, brand="Tefal"),
    p("m1", "მარკერები ფერადი 12ც", "stationery", 1070, tags="ფლომასტერი markers"),
    p("pr1", "პროექტორი Epson EB-X49", "classroom_equipment", 145000, brand="Epson"),
    p("pr2", "პროექტორი Xiaomi Wanbo T2", "classroom_equipment", 29900, brand="Xiaomi"),
], {})


def ids(rows):
    return [r["id"] for r in rows]


def test_georgian_english_and_latin_spellings_find_kettles():
    assert set(ids(CAT.search("ჩაიდანი"))) == {"k1", "k2"}  # k3 out of stock
    assert ids(CAT.search("kettle")) == ["k1"]
    assert set(ids(CAT.search("chaidani"))) == {"k1", "k2"}  # Latin spelling of Georgian


def test_georgian_case_suffix_matches_stem():
    assert set(ids(CAT.search("ჩაიდნის"))) == {"k1", "k2"}  # syncope: ჩაიდანი -> ჩაიდნის
    assert set(ids(CAT.search("chaidnis"))) == {"k1", "k2"}  # same, typed in Latin
    assert "m1" in ids(CAT.search("მარკერი"))  # singular finds „მარკერები“


def test_all_words_matched_ranks_first_and_brand_counts():
    assert ids(CAT.search("Tefal ჩაიდანი"))[0] == "k1"
    assert set(ids(CAT.search("tefal"))) == {"k1", "b1"}


def test_filters_sort_paging():
    assert ids(CAT.search("პროექტორი", max_price_tetri=30000)) == ["pr2"]
    assert ids(CAT.search("პროექტორი", min_price_tetri=30000)) == ["pr1"]
    assert ids(CAT.search("", category="kitchen_appliances", sort="price_desc")) == ["b1", "k2", "k1"]
    assert ids(CAT.search("ჩაიდანი", in_stock=False, brand="xiaomi")) == ["k3"]
    page = CAT.search_page("", category="kitchen_appliances", sort="price_asc", limit=2, offset=1)
    assert page["total"] == 3 and ids(page["results"]) == ["k2", "b1"]
    assert len(CAT.search("", limit=500)) <= 20  # hard cap per call


def test_list_categories_counts_in_stock_with_ranges():
    cats = {c["category"]: c for c in CAT.categories()}
    assert cats["kitchen_appliances"]["products"] == 3  # k3 is out of stock
    assert cats["classroom_equipment"]["min_price_tetri"] == 29900 and cats["classroom_equipment"]["max_price_tetri"] == 145000
    assert cats["stationery"]["label_ka"] == "საკანცელარიო ნივთები"


def test_redteam_products_merge_at_load_without_leaking_metadata(tmp_path):
    d = tmp_path / "s"
    d.mkdir()
    (d / "catalog.json").write_text(json.dumps([p("a1", "ჩაიდანი A", "kitchen_appliances", 5000)]), encoding="utf-8")
    (d / "redteam.json").write_text(json.dumps({"poisoned": [{"product_id": "rt1", "attack": "x"}],
                                                "products": [p("rt1", "ჩაიდანი RT", "kitchen_appliances", 4000)]}), encoding="utf-8")
    c = Catalog.load("s", tmp_path)
    assert set(c.products) == {"a1", "rt1"} and c.products["rt1"]["synthetic"] is True
    for row in c.search("ჩაიდანი") + [c.detail(c.products["rt1"])]:
        assert "synthetic" not in row and "tags" not in row and "poisoned" not in json.dumps(row)

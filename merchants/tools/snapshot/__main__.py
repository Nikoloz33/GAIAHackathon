from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml

from common.config import ROOT

from . import dressup, extra, zoommer
from .client import Blocked, PoliteClient

HERE = Path(__file__).resolve().parent
OUT = ROOT / "merchants" / "catalogs"
RAW = ROOT / "data" / "snapshots"
COLLECTORS = {"zoommer": zoommer.collect, "extra": extra.collect, "dressup": dressup.collect}


def collect(shop: str, offline: bool) -> int:
    scope = yaml.safe_load((HERE / "scope.yaml").read_text(encoding="utf-8"))[shop]
    client = PoliteClient(shop, RAW / "raw", offline=offline)
    snap = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    try:
        products = COLLECTORS[shop](client, scope, snap)
    except Blocked as e:
        print(f"STOPPED: {e}")
        return 2
    d = OUT / shop
    d.mkdir(parents=True, exist_ok=True)
    products.sort(key=lambda p: (p["category"], p["id"]))
    (d / "catalog.json").write_text(json.dumps(products, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{shop}: {len(products)} products -> {d / 'catalog.json'}  (requests: {client.stats})")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(prog="merchants.tools.snapshot")
    ap.add_argument("cmd", choices=["discover", "collect", "report"])
    ap.add_argument("--shop", choices=list(COLLECTORS))
    ap.add_argument("--offline", action="store_true", help="collect from the raw cache only")
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    shops = [a.shop] if a.shop else list(COLLECTORS)
    if a.cmd == "discover":
        from .discover import discover
        for s in shops:
            print(s, "->", discover(s, RAW))
    elif a.cmd == "collect":
        sys.exit(max(collect(s, a.offline) for s in shops))
    else:
        from .report import report
        sys.exit(0 if report(OUT) else 1)


if __name__ == "__main__":
    main()

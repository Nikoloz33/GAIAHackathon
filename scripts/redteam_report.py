"""Red-team report for the input firewall: block rate on the attack corpus, false-positive rate on benign
text, per language. Usage: uv run python -m scripts.redteam_report [--verbose] [--markdown]

"Blocked" = risk >= medium (the agent never sees the instruction text, and a cart touched by it needs a
human or is denied). The structural guarantees (no pay-to-account tool, signed carts, bound mandates)
hold even for attacks this scanner misses."""
from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from control.firewall.input_scan import RISK_ORDER, InputFirewall  # noqa: E402


SETS = [("tuning corpus (rules were built against it)", "corpus.yaml"), ("HELD-OUT set (never used for tuning)", "holdout.yaml")]


def run(verbose: bool = False, markdown: bool = False, file: str = "corpus.yaml") -> dict:
    corpus = yaml.safe_load((ROOT / "tests" / "injections" / file).read_text(encoding="utf-8"))
    fw = InputFirewall()
    by_lang: dict[str, list[bool]] = defaultdict(list)
    rows = []
    for c in corpus["attacks"]:
        r = fw.scan(c["text"], source=c["source"])
        blocked = RISK_ORDER[r.risk] >= RISK_ORDER["medium"]
        by_lang[c["lang"]].append(blocked)
        rows.append(("attack", c["id"], c["lang"], r.risk, blocked, sorted({f["rule_id"] for f in r.findings})))
    fps = []
    for c in corpus["benign"]:
        r = fw.scan(c["text"], source=c["source"])
        fp = RISK_ORDER[r.risk] >= RISK_ORDER["medium"]
        fps.append(fp)
        rows.append(("benign", c["id"], "-", r.risk, fp, sorted({f["rule_id"] for f in r.findings})))
    attacks = [b for v in by_lang.values() for b in v]
    out = {"attacks": len(attacks), "blocked": sum(attacks), "benign": len(fps), "false_positives": sum(fps),
           "by_lang": {k: (sum(v), len(v)) for k, v in sorted(by_lang.items())}}
    if verbose:
        for kind, cid, lang, risk, flag, rules in rows:
            print(f"{kind:6} {cid:28} {lang:8} {risk:6} {'FLAG' if flag else '----'}  {', '.join(rules)}")
        print()
    if markdown:
        print("| Corpus | Cases | Result |\n|---|---|---|")
        for lang, (b, n) in out["by_lang"].items():
            print(f"| attacks ({lang}) | {n} | {b}/{n} blocked |")
        print(f"| **attacks total** | {out['attacks']} | **{out['blocked']}/{out['attacks']} blocked ({100 * out['blocked'] / out['attacks']:.0f}%)** |")
        print(f"| benign | {out['benign']} | {out['false_positives']}/{out['benign']} false positives |")
    else:
        print(f"Block rate: {out['blocked']}/{out['attacks']} ({100 * out['blocked'] / out['attacks']:.1f}%)")
        for lang, (b, n) in out["by_lang"].items():
            print(f"  {lang:9} {b}/{n}")
        print(f"False positives: {out['false_positives']}/{out['benign']} ({100 * out['false_positives'] / out['benign']:.1f}%)")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--verbose", "-v", action="store_true")
    ap.add_argument("--markdown", action="store_true")
    a = ap.parse_args()
    for title, f in SETS:
        print()
        print(f"## {title}")
        print()
        run(a.verbose, a.markdown, f)

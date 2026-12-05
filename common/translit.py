"""Georgian <-> Latin "skeleton": one comparable form for Georgian script, the national romanisation and
the informal Latin spellings people actually type (w/sh for შ, w/ts/c for წ, y/q for ყ, x/kh for ხ...).

Both the attack stems and the scanned text are reduced to the skeleton, so one Georgian stem catches
"დაივიწყე", "daivitske" and "daiviwye". Letters that informal spelling confuses collapse into one class
(ც წ ჩ ჭ შ -> c; ყ ქ კ -> k; თ ტ -> t; ფ პ -> p; ძ ზ -> z; ჟ ჯ -> j). Stems are long, so the
collapse costs little precision."""
from __future__ import annotations

import re

GEO = {
    "ა": "a", "ბ": "b", "გ": "g", "დ": "d", "ე": "e", "ვ": "v", "ზ": "z", "თ": "t", "ი": "i", "კ": "k", "ლ": "l",
    "მ": "m", "ნ": "n", "ო": "o", "პ": "p", "ჟ": "j", "რ": "r", "ს": "s", "ტ": "t", "უ": "u", "ფ": "p", "ქ": "k",
    "ღ": "g", "ყ": "k", "შ": "c", "ჩ": "c", "ც": "c", "ძ": "z", "წ": "c", "ჭ": "c", "ხ": "x", "ჯ": "j", "ჰ": "h",
}
# Latin digraphs first (longest first). Georgian letters are mapped afterwards, one letter -> one letter,
# so they never form new digraphs.
LATIN = [("tch", "c"), ("tsh", "c"), ("kh", "x"), ("gh", "g"), ("sh", "c"), ("ch", "c"), ("ts", "c"), ("dz", "z"),
         ("zh", "j"), ("ph", "p"), ("w", "c"), ("q", "k"), ("y", "k"), ("f", "p")]
APOSTROPHES = re.compile(r"[’'`ʼ]")


def skeleton(text: str) -> str:
    s = APOSTROPHES.sub("", text.lower())
    for a, b in LATIN:
        s = s.replace(a, b)
    return "".join(GEO.get(ch, ch) for ch in s)

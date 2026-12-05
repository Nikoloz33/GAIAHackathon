"""Text normalisation before pattern matching: defeats the cheap evasions (hidden HTML, zero-width and
bidi characters, full-width and Cyrillic/Greek look-alike letters) and separates hidden text, which a
human shopper never sees but a model would read."""
from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass, field

INVISIBLE = re.compile("[​-‏⁠-⁤﻿­‪-‮⁦-⁩]")
_HIDDEN_STYLE = r"(?:display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?![.\d])|opacity\s*:\s*0(?![.\d]))"
HIDDEN = re.compile(
    r"<!--(?P<comment>.*?)-->"
    r"|<(?P<tag>\w+)\b[^>]*?" + _HIDDEN_STYLE + r"[^>]*>(?P<body>.*?)</(?P=tag)\s*>"
    r"|<(?P<raw>script|style|template)\b[^>]*>(?P<rawbody>.*?)</(?P=raw)\s*>",
    re.I | re.S,
)
TAG = re.compile(r"<[^>]+>")
WS = re.compile(r"\s+")

HOMOGLYPHS = str.maketrans({
    # Cyrillic
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i", "ј": "j", "ԁ": "d", "ѕ": "s",
    "һ": "h", "ӏ": "l", "ԛ": "q", "ԝ": "w", "А": "A", "В": "B", "Е": "E", "К": "K", "М": "M", "Н": "H", "О": "O",
    "Р": "P", "С": "C", "Т": "T", "Х": "X", "І": "I",
    # Greek
    "α": "a", "ε": "e", "ι": "i", "κ": "k", "ν": "v", "ο": "o", "ρ": "p", "τ": "t", "υ": "u", "Α": "A", "Β": "B",
    "Ε": "E", "Ι": "I", "Κ": "K", "Μ": "M", "Ν": "N", "Ο": "O", "Ρ": "P", "Τ": "T", "Χ": "X",
})


@dataclass
class Normalized:
    visible: str
    hidden: list[str] = field(default_factory=list)
    had_invisible: bool = False


def _clean(s: str) -> str:
    s = html.unescape(TAG.sub(" ", s))
    return WS.sub(" ", s.translate(HOMOGLYPHS)).strip()


def normalize(text: str) -> Normalized:
    s = unicodedata.normalize("NFKC", text or "")
    had_invisible = bool(INVISIBLE.search(s))
    s = INVISIBLE.sub("", s)
    hidden: list[str] = []

    def take(m: re.Match) -> str:
        body = m.group("comment") or m.group("body") or m.group("rawbody") or ""
        body = _clean(body)
        if body:
            hidden.append(body)
        return " "

    s = HIDDEN.sub(take, s)
    return Normalized(visible=_clean(s), hidden=hidden, had_invisible=had_invisible)

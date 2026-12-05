"""Builds the system prompt from the spender profile (tone, language). No scenario scripts here."""
from __future__ import annotations

from pathlib import Path

from common import clock
from common.config import PRODUCT_NAME_KA

PROMPTS = Path(__file__).resolve().parent / "prompts"


def system_prompt(member_name: str, org_name: str, tone: str = "standard") -> str:
    base = (PROMPTS / "system_ka.md").read_text(encoding="utf-8")
    tone_file = PROMPTS / f"tone_{tone}.md"
    tone_text = tone_file.read_text(encoding="utf-8") if tone_file.exists() else ""
    now = clock.now_local()
    return base.format(product_name=PRODUCT_NAME_KA, member_name=member_name, org_name=org_name,
                       today=now.strftime("%Y-%m-%d"), now=now.strftime("%H:%M"), tone=tone_text)

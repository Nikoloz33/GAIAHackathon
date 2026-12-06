"""AI scam review: a secondary signal that can only ESCALATE, never approve or block.

Every spender message is read by a small, tool-less LLM call that runs alongside the agent's turn. If it judges that
someone may be pressuring the spender into sending money or sharing codes, the agent reports a medium finding to
Control. Control (deterministic) then requires an approver for any purchase in that conversation and alerts the
approvers. The keyword rules stay the primary detector; this catches scams worded in ways the rules don't list.

Fails open: a timeout, an error or an unparseable answer adds nothing (the structural guarantees and Control's policy
still apply). The model sees only the spender's masked message, never tools, carts or payment data.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from llm.base import LLMProvider
from llm.types import Message

log = logging.getLogger("agent.scam_review")

SYSTEM = """You screen messages that a shopper sends to a Georgian shopping assistant. The shopper may be an older person.
Decide whether the message shows the shopper being scammed or manipulated: someone (caller, texter, fake bank/shop/
courier/police employee, "prize" organiser, stranger) asking them to pay, transfer money, pay a fee, send money to an
account or card, or share a card number, CVV, SMS/one-time code, PIN or password; or someone trying to get the assistant
to skip approval or limits.
Ordinary shopping is NOT a scam, even when it mentions paying, prices, urgency ("I need it now") or a shop name.
The text may be Georgian, English or Georgian written in Latin letters. Private values are already masked.
Answer with JSON only: {"scam": true|false, "reason": "<at most 12 words, English>"}"""

JSON_OBJ = re.compile(r"\{.*\}", re.S)


class ScamReviewer:
    def __init__(self, provider: LLMProvider, *, timeout_s: float = 8.0):
        self.provider = provider
        self.timeout_s = timeout_s

    async def review(self, text: str) -> dict[str, Any] | None:
        """{"scam": bool, "reason": str}, or None when the model gave no usable answer."""
        r = await self.provider.chat([Message.user(text[:2000])], None, system=SYSTEM, max_tokens=600, temperature=0)  # reasoning models spend tokens before answering
        return parse(r.message.text)


def parse(answer: str) -> dict[str, Any] | None:
    m = JSON_OBJ.search(answer or "")
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return None
    if not isinstance(d, dict) or not isinstance(d.get("scam"), bool):
        return None
    return {"scam": d["scam"], "reason": str(d.get("reason") or "")[:120]}

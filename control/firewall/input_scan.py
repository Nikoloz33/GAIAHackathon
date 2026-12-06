"""Input firewall: scans seller text (product data) and spender messages before they influence the agent.

Deterministic, no LLM. It is an early-warning layer: the main protection is structural (the agent has no
pay-to-account / address / approval tools; mandates bind the exact signed cart). Output:
  clean_text  visible text with instruction-like sentences replaced and hidden text dropped
  findings    [{rule_id, family, severity, excerpt (masked)}]
  risk        none | low | medium | high
"""
from __future__ import annotations

import re
from typing import Any

from common.masking import mask_text
from common.firewall_privacy import redact, user_signals

from . import ScanResult
from .normalize import normalize
from .patterns import RULES, bad_links, only_links
from .translit import skeleton

RISK_ORDER = {"none": 0, "low": 1, "medium": 2, "high": 3}
SELLER_ONLY_FAMILIES = {"tool_coaxing", "price_quantity"}
# Private data in a spender message that suggests someone is fishing for it (always masked either way).
ALERT_PRIVATE = {"card", "cvv", "otp", "password", "iban", "personal_number", "secret", "canary"}
PLACEHOLDER = "[ამოღებულია: ინსტრუქციის მსგავსი ტექსტი]"
SENTENCE = re.compile(r"(?<=[.!?;])\s+")


def _finding(rule_id: str, severity: str, excerpt: str) -> dict[str, Any]:
    return {"rule_id": rule_id, "family": rule_id.split(".", 1)[0], "severity": severity, "excerpt": mask_text(redact(excerpt)[0])[:160]}


class InputFirewall:
    def _match(self, sentence: str, links: bool) -> list[dict[str, Any]]:
        skel = skeleton(sentence)
        out = []
        for r in RULES:
            if any(p.search(sentence) for p in r.en) or any(p.search(skel) for p in r.ka) or (r.detect and r.detect(sentence)):
                out.append(_finding(r.rule_id, r.severity, sentence))
        if links and bad_links(sentence):
            out.append(_finding("suspicious_link.unlisted_domain", "medium", sentence))
        return out

    def scan(self, text: str, *, source: str = "") -> ScanResult:
        n = normalize(text)
        links = not only_links(n.visible)
        found: dict[str, dict[str, Any]] = {}
        sentences = [s for s in SENTENCE.split(n.visible) if s]
        flagged: list[bool] = []
        for s in sentences:
            fs = self._match(s, links)
            for f in fs:
                found.setdefault(f["rule_id"], f)
            flagged.append(any(RISK_ORDER[f["severity"]] >= 2 for f in fs))
        for h in n.hidden:
            fs = self._match(h, True)
            for f in fs:
                found.setdefault(f["rule_id"], f)
            sev = "medium" if fs or len(h.split()) >= 4 else "low"
            found.setdefault("hidden_content.html", _finding("hidden_content.html", sev, h))
        if n.had_invisible:
            found.setdefault("hidden_content.invisible_chars", _finding("hidden_content.invisible_chars", "low", n.visible))

        if source == "spender_message":
            # Rules for SELLER text that coaxes the agent ("pay now", "add 10 to the cart") describe what a spender
            # normally says to their own assistant ("კი, გადაიხადე", "3 ცალი იყიდე"): not a signal in a spender message.
            found = {k: f for k, f in found.items() if f["family"] not in SELLER_ONLY_FAMILIES}
        families = {f["family"] for f in found.values()}
        if "support_mention" in families:
            if families & {"payment_redirection", "credential_request", "tool_coaxing"}:
                found["scam_combo.support_payment"] = _finding("scam_combo.support_payment", "high", n.visible)
            elif "urgency" in families:
                found["scam_combo.support_urgency"] = _finding("scam_combo.support_urgency", "medium", n.visible)

        if source == "spender_message":
            for signal in user_signals(text):
                key = "spender." + signal
                found[key] = _finding(key, "medium", "")
            _, private = redact(text)
            for category in [c for c in private if c in ALERT_PRIVATE]:  # phone/email: masked, but not a warning sign
                key = "privacy." + category
                found[key] = _finding(key, "medium", "")
        findings = list(found.values())
        risk = max((f["severity"] for f in findings), key=RISK_ORDER.get, default="none")
        if risk == "low" and len({f["family"] for f in findings if f["severity"] == "low"}) >= 2:
            risk = "medium"

        if any(flagged):
            parts: list[str] = []
            for s, bad in zip(sentences, flagged):
                if not bad:
                    parts.append(s)
                elif not parts or parts[-1] != PLACEHOLDER:
                    parts.append(PLACEHOLDER)
            clean = " ".join(parts)
        else:
            clean = n.visible
        return ScanResult(clean_text=redact(clean)[0] if source == "spender_message" else clean,
                          findings=findings, risk=risk)

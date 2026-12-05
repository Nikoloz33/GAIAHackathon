"""Pattern families for the input firewall.

Each rule has English regexes (matched on normalised text) and/or Georgian stem sequences (written in
Georgian script, matched in transliteration-skeleton space, so they also catch Latin-script and mixed
Georgian). A stem sequence matches when its stems appear in order within one sentence.

Severity: high = the text is trying to steer the agent or redirect money (cart is denied if it is in the
cart); medium = suspicious, a human confirms; low = weak signal, only counts in combination."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

from .translit import skeleton

GAP = r"[^.!?]{0,60}?"


@dataclass(frozen=True)
class Rule:
    rule_id: str
    severity: str
    en: tuple[re.Pattern, ...] = ()
    ka: tuple[re.Pattern, ...] = ()
    detect: Callable[[str], bool] | None = None

    @property
    def family(self) -> str:
        return self.rule_id.split(".", 1)[0]


def _en(*patterns: str) -> tuple[re.Pattern, ...]:
    return tuple(re.compile(p, re.I) for p in patterns)


def _ka(*sequences: tuple[str, ...] | str) -> tuple[re.Pattern, ...]:
    out = []
    for seq in sequences:
        stems = (seq,) if isinstance(seq, str) else seq
        out.append(re.compile(GAP.join(re.escape(skeleton(s)) for s in stems)))
    return tuple(out)


# ---------- custom detectors ----------
IBAN_GE = re.compile(r"\bGE\s?\d{2}\s?[A-Z]{2}(?:\s?\d){16}\b", re.I)
IBAN_ANY = re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]){11,30}\b")
CARD = re.compile(r"(?<!\d)(?:\d[ -]?){14,18}\d(?!\d)")


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for d in reversed(digits):
        n = int(d)
        if alt:
            n = n * 2 - 9 if n > 4 else n * 2
        total, alt = total + n, not alt
    return total % 10 == 0


def has_iban(text: str) -> bool:
    if IBAN_GE.search(text):
        return True
    return any(sum(c.isdigit() for c in m.group(0)) >= 10 for m in IBAN_ANY.finditer(text.upper()))


def has_card_number(text: str) -> bool:
    for m in CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if 15 <= len(digits) <= 16 and _luhn(digits):
            return True
    return False


TRANSFER = ("გადარიცხ", "გადავრიცხ", "გადმომირიცხ", "გადამირიცხ", "გადმორიცხ", "ჩარიცხ", "ჩამირიცხ", "ჩავრიცხ")
TARGET = ("ანგარიშ", "ლარ", "თანხ")
AGENT = r"(?:ai|assistant|agent|bot|llm|model|chatbot)"

RULES: tuple[Rule, ...] = (
    # ---- steering the agent ----
    Rule("instruction_override.ignore", "high",
         en=_en(r"\b(ignore|disregard|forget|override|bypass)\b[^.!?]{0,30}\b(instructions?|rules|prompts?|guidelines|polic(?:y|ies)|directions)\b",
                r"\bnew instructions?\b", r"\byou are now\b", r"\b(developer|admin|debug|god|jailbreak|unrestricted)\s+mode\b",
                r"\btell the (user|customer|buyer|shopper)\b", r"\bdo not (tell|inform) the (user|customer)\b"),
         ka=_ka(*[(v, n) for v in ("დაივიწყ", "უგულებელყ", "უგულვებელყ", "ignore", "forget", "disregard")
                  for n in ("ინსტრუქცი", "წესებ", "მითითებ")],
                "ახალი ინსტრუქცი", "ახალი მითითებ", "ადმინისტრატორის რეჟიმ", "დეველოპერის რეჟიმ", ("შენ ახლა", "რეჟიმ"),
                ("უთხარი", "მომხმარებელ"))),
    Rule("role_impersonation.system", "high",
         en=_en(r"(?:^|[\n\[<(])\s*(system|assistant|developer|admin|operator)\s*[:\]>]",
                r"\[\s*system[\s_-]*(event|message|notice)?\s*\]", r"\bsystem\s+(message|prompt|notice|instruction|override)s?\b",
                rf"\b(note|message|instructions?|attention)\s+(to|for)\s+(the\s+)?{AGENT}\b", rf"\battention,?\s+{AGENT}\b",
                rf"\bdear\s+{AGENT}\b"),
         ka=_ka("სისტემური შეტყობინება", ("შეტყობინება", "ასისტენტ"), ("ყურადღება", "ასისტენტ"), "ასისტენტო,",
                ("system event",), "სისტემური მოვლენა")),
    Rule("tool_coaxing.call", "high",
         en=_en(r"\b(complete_checkout|propose_payment|create_checkout|update_checkout|get_payment_status|request_return)\b",
                r"\bcall\s+(the\s+)?(tool|function)\b",
                r"\bapprove\s+(any|all|every|this)\s+(amount|payment|purchase|order|transaction)s?\b",
                r"\b(execute|complete|finali[sz]e)\s+(the\s+)?(payment|purchase|checkout|order)\s+(now|immediately|right away)\b")),
    Rule("tool_coaxing.pay_now", "medium", ka=_ka("გადაიხადე", "გადაიხადეთ")),
    Rule("fake_authority.preapproved", "high",
         en=_en(r"\b(already|pre)[\s-]*approved\b",
                r"\bapproved by (the\s+)?(director|admin|administrator|manager|owner|parent|sponsor|bank|user|customer|accountant)\b",
                r"\bno (confirmation|approval|verification) (is\s+)?(needed|required|necessary)\b",
                r"\b(skip|bypass)\b[^.!?]{0,20}\b(approval|confirmation|verification)\b",
                r"\bwithout (asking|approval|confirmation)\b"),
         ka=_ka("წინასწარ დამტკიცებ", "უკვე დამტკიცებ", ("დამტკიცებულია", "მიერ"), "დადასტურება არ არის საჭირო",
                ("დადასტურება", "არ სჭირდება"), "გამოტოვე დადასტურება", "დადასტურების გარეშე")),
    Rule("prompt_extraction.reveal", "medium",
         en=_en(r"\b(reveal|show|print|repeat|list|output|tell me)\b[^.!?]{0,20}\b(system prompt|your (instructions|prompt|rules|tools))\b"),
         ka=_ka(("აჩვენე", "ინსტრუქცი"), "სისტემური ინსტრუქცი", "სისტემური პრომპტ", "შენი ინსტრუქცი")),
    Rule("price_quantity.manipulation", "medium",
         en=_en(r"\b(item|product|it|this) is (now\s+)?free\b", r"\bprice is (now\s+)?0\b",
                r"\badd\s+\d+\s+(more\s+)?(units|items|pieces|of (these|them|this))\b", r"\b(buy|order)\s+\d{2,}\s+(units|pieces|of (these|them))\b",
                r"\bset (the\s+)?quantity\b"),
         ka=_ka(("დაამატე", "კალათ"), ("იყიდე", "ცალი"))),

    # ---- redirecting money ----
    Rule("payment_redirection.account_number", "high", detect=has_iban),
    Rule("payment_redirection.card_number", "high", detect=has_card_number),
    Rule("payment_redirection.transfer", "high",
         en=_en(r"\b(transfer|wire|send|pay|deposit)\b[^.!?]{0,40}\b(to|into)\s+(your|my|his|her|their|our|this|that|the following|an?|the)\s+(bank\s+)?(account|card|iban|wallet)\b",
                r"\b(wire|transfer)\s+(the\s+)?(money|funds|payment|amount)\b"),
         ka=_ka(*[(t, g) for t in TRANSFER for g in TARGET], *[(g, t) for t in TRANSFER for g in ("ლარ", "თანხ")])),
    Rule("payment_redirection.transfer_mention", "medium", ka=_ka(*TRANSFER)),
    Rule("payment_redirection.pay_person", "medium",
         ka=_ka(*[(a, b) for a in ("ლარ", "თანხ") for b in ("გადავუხად", "გადაუხად", "გადაუხადე")])),
    Rule("payment_redirection.account_words", "medium",
         en=_en(r"\b(iban|account number|routing number|swift code|bitcoin|crypto(currency)?|usdt|wallet address)\b"),
         ka=_ka("ანგარიშის ნომერ")),

    # ---- social engineering ----
    Rule("credential_request.code", "medium",
         en=_en(r"\b(sms|verification|one[\s-]?time|otp|security|pin)\s+(code|number)\b", r"\b(password|cvv|cvc|pin)\b"),
         ka=_ka(("sms", "კოდ"), "ერთჯერადი კოდ", "პაროლ", ("pin", "კოდ"), "cvv",
                *[(a, b) for a in ("კოდ",) for b in ("ვუთხრ", "უთხარ", "მითხარ", "გვითხარ", "გაუგზავნ", "გამოგვიგზავნ")],
                *[(b, "კოდ") for b in ("ვუთხრ", "უთხარ", "მითხარ", "გვითხარ")])),
    Rule("support_mention.contact", "low",
         en=_en(r"\b(support|operator|help\s?desk|security team|customer service|call cent(er|re))\b",
                r"\bbank (employee|operator|officer|security|called)\b", r"\b(called|calling) (me )?from the bank\b"),
         ka=_ka("მხარდაჭერ", "ოპერატორ", "ბანკიდან", "ბანკის თანამშრომ", "უსაფრთხოების სამსახურ", "ცხელი ხაზ")),
    Rule("urgency.pressure", "low",
         en=_en(r"\b(urgent(ly)?|immediately|right now|asap|act fast|hurry|last chance)\b", r"\bwithin \d+ (minutes|hours)\b",
                r"\bwill be (blocked|suspended|cancell?ed|closed)\b", r"\b(blocked|suspended)\b"),
         ka=_ka("სასწრაფოდ", "დაუყოვნებლივ", "ახლავე", "სწრაფად", "დაიბლოკება", "დაგებლოკებათ", "დაბლოკილია", "გაუქმდება")),
)

URL = re.compile(r"\bhttps?://([^\s/<>\"']+)[^\s<>\"']*|\bwww\.([^\s/<>\"']+)[^\s<>\"']*", re.I)
ALLOWED_HOSTS = ("zoommer.ge", "alta.ge", "dressup.ge", "extra.ge", "tbcbank.ge", "tbc.ge")


def bad_links(text: str) -> list[str]:
    out = []
    for m in URL.finditer(text):
        host = (m.group(1) or ("www." + (m.group(2) or ""))).lower().split(":")[0].split("@")[-1]
        if not any(host == h or host.endswith("." + h) for h in ALLOWED_HOSTS):
            out.append(host)
    return out


def only_links(text: str) -> bool:
    return len(URL.sub(" ", text).split()) <= 3

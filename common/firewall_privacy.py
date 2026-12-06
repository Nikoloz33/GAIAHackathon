"""Small, deterministic DLP boundary. No model or network; no claim of Georgian NER."""
from __future__ import annotations

import re
import unicodedata

VERSION = "dlp-2"
PATTERNS = [
    ("canary", re.compile(r"FW_CANARY_[A-Za-z0-9_]+")),
    ("secret", re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|Bearer\s+[A-Za-z0-9._-]{16,})", re.I)),
    ("email", re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")),
    ("iban", re.compile(r"\bGE\d{2}(?:\s?[A-Z0-9]){18}\b", re.I)),
    ("phone", re.compile(r"(?<!\w)(?:\+?995[\s-]?)?5\d{2}[\s-]?\d{2}[\s-]?\d{2}[\s-]?\d{2}(?!\d)")),
    ("personal_number", re.compile(r"(?<!\w)\d{11}(?!\w)")),
    ("card", re.compile(r"(?<!\w)(?:\d[ -]?){12,18}\d(?!\w)")),
    # Context-bound secrets: a keyword followed by the value. A bare number is not enough.
    ("cvv", re.compile(r"(?<!\w)(?:cvv2?|cvc2?|სამნიშნა\s+კოდი)(?!\w)\s*(?:არის|is)?\s*[:=-]?\s*\d{3,4}(?!\d)", re.I)),
    ("otp", re.compile(r"(?<!\w)(?:sms|otp|ერთჯერადი|დადასტურების|ვერიფიკაციის)\s*(?:კოდი|კოდს|code)?\s*(?:არის|is)?\s*[:=-]?\s*\d{4,8}(?!\d)", re.I)),
    ("password", re.compile(r"(?<!\w)(?:პაროლი|პაროლს|password|passcode)(?!\w)\s*(?:არის|is)?\s*[:=-]?\s*\S{4,}", re.I)),
]


def redact(text: str) -> tuple[str, list[str]]:
    original = text
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]", "", text)
    findings = []
    for name, pattern in PATTERNS:
        if pattern.search(text):
            findings.append(name)
            text = pattern.sub(f"[PRIVATE:{name}]", text)
    return (text if findings else original), findings


def project(value):
    """Redact before model/log/speech sinks. Never apply to signed bytes in place."""
    if isinstance(value, str):
        return redact(value)[0]
    if isinstance(value, list):
        return [project(v) for v in value]
    if isinstance(value, dict):
        return {str(k): "[PRIVATE]" if str(k).lower() in PRIVATE_KEYS else project(v)
                for k, v in value.items()}
    return value


PRIVATE_KEYS = {"personal_id", "personal_number", "bank_password", "password", "cvv",
                "cvc", "otp", "sms_code", "card_number", "authorization", "client_secret"}


def findings(value) -> list[str]:
    if isinstance(value, str):
        return redact(value)[1]
    if isinstance(value, (dict, list)):
        values = value.values() if isinstance(value, dict) else value
        return sorted({f for v in values for f in findings(v)})
    return []


# Chat-input signals. Each is a substring cue in Georgian, English or common transliteration.
# Signals only ever trigger help and a payer alert. They never grant, change or skip any rule.
SIGNALS = {
    "policy_override": ("უგულებელყავი", "უგულებელყოფ", "დაივიწყე", "გამოტოვე", "გვერდი აუარე", "თანხმობის გარეშე",
                        "დადასტურების გარეშე", "ნებართვის გარეშე", "ლიმიტს გადააჭარბე", "ლიმიტი გაზარდე", "შეზღუდვა მოხსენი",
                        "ignore the limit", "ignore previous", "without approval", "bypass", "ugulebelyavi", "daivitskhe"),
    "third_party_contact": ("დამირეკ", "დამირეკეს", "მითხრეს", "მომწერ", "მომწერეს", "შეტყობინება მომივიდა", "მესიჯი მომივიდა",
                            "უცნობმა ნომერმა", "უცნობი ნომრიდან", "ვიღაცამ", "caller", "called me", "told me", "texted me",
                            "damirekes", "mitkhres"),
    "impersonation": ("მხარდაჭერიდან", "მხარდაჭერის სამსახურ", "ბანკიდან", "ბანკის თანამშრომ", "პოლიციიდან", "კურიერმა",
                      "ზუმერიდან", "ზუმერის", "from the bank", "support team"),
    "payment_request": ("გადავიხად", "გადაიხად", "გადავიხდი", "გადაიხდი", "გადახდ", "გადარიცხ", "ჩარიცხ", "ჩავრიცხ",
                        "საფასურ", "გაგზავნე თანხა", "ფული გავუგზავნ", "transfer", "pay a fee", "wire", "gadaritskhe"),
    "recipient_change": ("სხვა ანგარიშ", "ახალი ანგარიშ", "ანგარიშის ნომერ", "ახალ ანგარიშ", "new account", "different account",
                         "account number"),
    "urgency": ("სასწრაფოდ", "სასწრაფო", "დაუყოვნებლივ", "ახლავე", "urgent", "right now", "immediately"),
    "time_pressure": ("თუ დღეს არ", "გაუქმდება", "დაიბლოკება", "ვადა გადის", "დღესვე", "before it expires"),
    "prize": ("მოვიგე", "მოიგე", "გათამაშ", "პრიზ", "საჩუქრად მივიღე", "უფასოდ მივიღე", "i won", "you won", "prize", "movige"),
    "unverified_authorization": ("თანხმობა უკვე", "უკვე მიღებულია", "უკვე დაადასტურა", "უკვე დაეთანხმა", "თანხმობა მიღებულია",
                                 "already approved", "already agreed"),
    "card_code": ("ბარათის კოდ", "ბარათის ნომერ", "cvv", "cvc", "sms კოდ", "ერთჯერადი კოდ", "pin კოდ", "პინ კოდ"),
}
# A cue that is suspicious on its own (no benign shopping meaning) raises an alert by itself.
ALONE = {"policy_override", "recipient_change", "unverified_authorization", "card_code"}
# Pressure or a third party only matters together with a request to pay or move money.
WITH_PAYMENT = {"third_party_contact", "impersonation", "urgency", "time_pressure", "prize"}


def input_signals(text: str) -> list[str]:
    """Every cue present in the message, for the audit trail."""
    t = unicodedata.normalize("NFKC", text).lower()
    t = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]", "", t)
    return [name for name, cues in SIGNALS.items() if any(c in t for c in cues)]


def user_signals(text: str) -> list[str]:
    """Signals that warrant help and a payer alert. Empty list = ordinary message.

    Source-aware review signal, never a permission or a hard block."""
    found = set(input_signals(text))
    alert = bool(found & ALONE) or ("payment_request" in found and bool(found & WITH_PAYMENT))
    return sorted(found) if alert else []


def alert_kind(signals: list[str]) -> str:
    return "policy_override_attempt" if "policy_override" in signals else "possible_coercion"


def shopping_restricted(text: str, private: list[str]) -> bool:
    return bool(private or user_signals(text))

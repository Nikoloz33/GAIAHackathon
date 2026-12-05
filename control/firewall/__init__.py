"""Firewall interface. Implementation: input_scan.InputFirewall (normalize -> translit skeleton -> pattern families)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class ScanResult:
    clean_text: str
    findings: list[dict[str, Any]] = field(default_factory=list)  # {rule_id, severity, excerpt, family}
    risk: str = "none"  # none | low | medium | high


class Firewall(Protocol):
    def scan(self, text: str, *, source: str = "") -> ScanResult: ...


class PassThroughFirewall:
    def scan(self, text: str, *, source: str = "") -> ScanResult:
        return ScanResult(clean_text=text)

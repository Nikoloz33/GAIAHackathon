"""Policy schema (CLAUDE.md §7.4 + `on_limit_exceeded`, `max_quantity_per_item`, rule timeouts/escalation).

Amounts are integer tetri. A policy is validated when saved; activation is a separate, owner-only step.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from .conditions import ConditionError, parse

Action = Literal["AUTO", "AUTO_WITH_VETO", "APPROVE", "DENY"]
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class AppliesTo(BaseModel):
    roles: list[str] = Field(default_factory=lambda: ["spender"])
    member_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _role_alias(cls, v):
        if isinstance(v, dict) and "role" in v and "roles" not in v:  # §7.4 example uses "role"
            v = {**v, "roles": [v.pop("role")]}
        return v


class Budget(BaseModel):
    amount: int = Field(ge=0)
    currency: Literal["GEL"] = "GEL"
    period: Literal["day", "week", "month"] = "month"
    scope: Literal["member", "pool"] = "member"


class Lists(BaseModel):
    allow: list[str] = Field(default_factory=list)
    deny: list[str] = Field(default_factory=list)


class MerchantList(BaseModel):
    allow: list[str] = Field(default_factory=list)


class ApprovalRule(BaseModel):
    if_: str = Field(alias="if")
    then: Action
    approvers: list[str] = Field(default_factory=list)  # "role:approver" or member ids
    quorum: int = Field(1, ge=1, le=10)
    veto_window_minutes: int = Field(120, ge=0, le=60 * 24 * 7)
    vetoers: list[str] = Field(default_factory=lambda: ["role:approver", "role:owner"])
    timeout_minutes: int = Field(60, ge=1, le=60 * 24 * 7)
    escalate_to: list[str] = Field(default_factory=list)

    model_config = {"populate_by_name": True}

    @field_validator("if_")
    @classmethod
    def _cond(cls, v: str) -> str:
        try:
            parse(v)
        except ConditionError as e:
            raise ValueError(f"invalid condition {v!r}: {e}") from e
        return v

    @model_validator(mode="after")
    def _approvers(self):
        if self.then == "APPROVE" and not self.approvers:
            raise ValueError("APPROVE rule needs approvers")
        return self


class Velocity(BaseModel):
    max_orders_per_day: int = Field(10, ge=1)
    action: Literal["ESCALATE", "DENY"] = "ESCALATE"


class QuietHours(BaseModel):
    from_: str = Field(alias="from")
    to: str
    action: Literal["QUEUE", "DENY", "ESCALATE"] = "QUEUE"

    model_config = {"populate_by_name": True}

    @field_validator("from_", "to")
    @classmethod
    def _hhmm(cls, v: str) -> str:
        if not _HHMM.match(v):
            raise ValueError("time must be HH:MM")
        return v


class StandingItem(BaseModel):
    """Exact item the sponsor pre-approved (ported from Ojakhi's standing list): AUTO, no veto window, only when
    shop, product, quantity, unit price, interval and expiry all match. Anything else follows the approval rules."""
    item_id: str
    merchant_id: str
    product_id: str
    label: str | None = None
    max_qty: int = Field(1, ge=1, le=100)
    max_unit_price: int = Field(ge=0)
    min_interval_days: int = Field(0, ge=0, le=365)
    expires: str | None = None  # YYYY-MM-DD (inclusive)

    @field_validator("expires")
    @classmethod
    def _date(cls, v: str | None) -> str | None:
        if v is not None:
            date.fromisoformat(v)
        return v


class SpenderProfile(BaseModel):
    language: str = "ka"
    tone: Literal["simple", "concise", "standard"] = "standard"
    voice: bool = False


class Policy(BaseModel):
    policy_id: str
    org_id: str | None = None
    version: int = 1
    name: str | None = None
    applies_to: AppliesTo = Field(default_factory=AppliesTo)
    budget: Budget
    per_item_max: int | None = Field(None, ge=0)
    on_limit_exceeded: Literal["DENY", "ESCALATE"] = "DENY"
    max_quantity_per_item: int = Field(5, ge=1, le=100)
    categories: Lists = Field(default_factory=Lists)
    merchants: MerchantList = Field(default_factory=MerchantList)
    destinations: list[str] = Field(default_factory=list)
    approval_rules: list[ApprovalRule]
    velocity: Velocity | None = None
    quiet_hours: QuietHours | None = None
    spender_profile: SpenderProfile = Field(default_factory=SpenderProfile)
    standing_items: list[StandingItem] = Field(default_factory=list)
    requires_invoice: bool = False
    expires_at: str | None = None

    @model_validator(mode="after")
    def _coverage(self):
        if not self.approval_rules:
            raise ValueError("at least one approval rule is required")
        # Every possible total must match some rule (no gaps -> no undefined behaviour).
        points = {0, 1, 10**9}
        for r in self.approval_rules:
            for t in parse(r.if_).thresholds:
                points |= {max(0, t - 1), t, t + 1}
        for total in sorted(points):
            ctx = {"total": total, "max_item_price": total, "quantity": 1, "item_count": 1}
            if not any(parse(r.if_).eval(ctx) for r in self.approval_rules if _total_only(r.if_)):
                raise ValueError(f"approval rules leave a gap: no rule matches total={total} tetri")
        if self.categories.allow and set(self.categories.allow) & set(self.categories.deny):
            raise ValueError("a category cannot be both allowed and denied")
        ids = [s.item_id for s in self.standing_items]
        if len(ids) != len(set(ids)):
            raise ValueError("standing item ids must be unique")
        return self

    def matching_rule(self, ctx: dict) -> tuple[int, ApprovalRule] | None:
        for i, r in enumerate(self.approval_rules):
            if parse(r.if_).eval(ctx):
                return i, r
        return None


def _total_only(src: str) -> bool:
    """Coverage check only considers rules that depend on numeric fields (category rules are refinements)."""
    return all(c.field in ("total", "max_item_price", "quantity", "item_count") for c in parse(src).clauses)

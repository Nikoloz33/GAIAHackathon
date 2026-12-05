"""Approval / quorum logic. Pure functions over plain dicts.

Rules (plan §8):
1. Eligible approvers are resolved and FROZEN at request creation. The requester is always excluded.
2. One vote per eligible member; repeating the same vote is a no-op; changing it is a conflict.
3. Approved when distinct approvals >= quorum. ANY rejection by an eligible approver rejects.
4. Timeout: escalate once to `escalate_to` (added to the set, deadline extended) else EXPIRED.
"""
from __future__ import annotations

from typing import Any, Iterable, Literal

Outcome = Literal["pending", "approved", "rejected", "noop"]


class ApprovalError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def resolve(specs: Iterable[str], members: list[dict[str, Any]], exclude: str | None = None) -> list[str]:
    """specs: 'role:<role>' or member ids -> sorted member ids (requester excluded)."""
    by_id = {m["member_id"]: m for m in members}
    out: set[str] = set()
    for s in specs:
        if s.startswith("role:"):
            role = s[5:]
            out |= {m["member_id"] for m in members if role in m.get("roles", [])}
        elif s in by_id:
            out.add(s)
    out.discard(exclude)  # type: ignore[arg-type]
    return sorted(out)


def tally(votes: list[dict[str, Any]], eligible: list[str], quorum: int) -> Outcome:
    valid = [v for v in votes if v["member_id"] in eligible]
    if any(v["vote"] == "reject" for v in valid):
        return "rejected"
    if len({v["member_id"] for v in valid if v["vote"] == "approve"}) >= quorum:
        return "approved"
    return "pending"


def cast(votes: list[dict[str, Any]], eligible: list[str], quorum: int, member_id: str, vote: str,
         requester: str | None = None, comment: str | None = None, at: str | None = None) -> tuple[list[dict[str, Any]], Outcome]:
    if vote not in ("approve", "reject"):
        raise ApprovalError("bad_vote", "vote must be approve or reject")
    if member_id == requester:
        raise ApprovalError("self_approval", "the requester cannot approve their own request")
    if member_id not in eligible:
        raise ApprovalError("not_eligible", "this member is not an eligible approver for this request")
    prev = next((v for v in votes if v["member_id"] == member_id), None)
    if prev:
        if prev["vote"] == vote:
            return votes, "noop"
        raise ApprovalError("conflict", "vote already cast; it cannot be changed")
    new = votes + [{"member_id": member_id, "vote": vote, "comment": comment, "at": at}]
    return new, tally(new, eligible, quorum)


def check_policy_quorum(rules: list[dict[str, Any]], members: list[dict[str, Any]], spender_ids: list[str]) -> list[str]:
    """Problems that would make a request impossible to approve (checked when a policy is saved)."""
    problems = []
    for i, r in enumerate(rules):
        if r.get("then") != "APPROVE":
            continue
        for sid in spender_ids or [None]:
            n = len(resolve(r.get("approvers", []), members, exclude=sid))
            if n < r.get("quorum", 1):
                problems.append(f"rule {i}: quorum {r.get('quorum', 1)} but only {n} eligible approver(s) for {sid or 'spenders'}")
    return problems

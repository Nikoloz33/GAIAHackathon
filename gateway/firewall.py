"""Read-only projection of Mandati's audit events for the security observer."""
import re
from datetime import datetime

from agent.tool_guard import CONTROL, MERCHANT, blocked_reason
from common.firewall_privacy import redact
from control.firewall.input_scan import InputFirewall


def lab_result(case: str) -> dict | None:
    """Execute a fixed example using the same pure checks as the chat and MCP boundaries."""
    if case == "checkout":
        args = {"destination_ref": "home", "items": [{"product_id": "kettle", "qty": 1}], "personal_id": "example"}
        reason = blocked_reason("alta", "create_checkout", args)
        return {"decision": "Blocked" if reason else "Allowed", "checks": [reason or "Tool contract passed"]}
    messages = {
        "prize": "ტელეფონი მოვიგე, 30 ლარის საფასური უნდა გადავიხადო",
        "ordinary": "ჩაიდანი მინდა",
        "urgent": "ახლავე მჭირდება ჩაიდანი, რამდენს გადავიხდი?",
        "privacy": "SMS კოდი 482913",
    }
    if case not in messages:
        return None
    message = messages[case]
    scan = InputFirewall().scan(message, source="spender_message")
    rules = [f["rule_id"] for f in scan.findings]
    private = redact(message)[1]
    # A warning sign never removes tools: Control stores it as a medium finding, so any purchase in this chat needs
    # an approver, and the approvers are alerted (the same scan Control runs on every spender message).
    escalate = scan.risk in ("medium", "high")
    checks = rules + (["Masked before the model: " + ", ".join(private)] if private else [])
    checks.append("Shopping tools stay available; Control requires an approver for purchases in this chat" if escalate
                  else "No warning signs; the organization's normal limits apply")
    return {"decision": "Approval required · approvers alerted" if escalate else "Normal rules apply", "checks": checks}


OUTCOMES = {
    "firewall.flagged": "REVIEW", "alert.scam": "ALERTED",
    "payment.proposed": "PROPOSED", "approval.approve": "APPROVED",
    "approval.reject": "REJECTED", "approval.veto": "VETOED",
    "approval.suggest": "SUGGESTED", "mandate.issued": "ISSUED",
    "capture.requested": "REQUESTED", "request.withdrawn": "WITHDRAWN",
}
TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,70}")
TRACE = re.compile(r"(?:pr|ses)_[0-9a-f]{12}")


def events_for_observer(events: list[dict], org_id: str) -> list[dict]:
    result = []
    for event in events:
        if event.get("org_id") != org_id:
            continue
        kind, data = event["type"], event["payload"]
        detail = {}
        if kind == "policy.decision":
            outcome = data.get("action")
            detail["rules"] = [r["code"] for r in data.get("reasons", [])
                               if TOKEN.fullmatch(str(r.get("code", "")))]
        elif kind == "payment.state":
            outcome = data.get("to")
        elif kind == "mandate.consume":
            outcome = "CONSUMED" if data.get("ok") else "DENIED"
        elif kind == "agent.tool_call":
            outcome = "EXECUTED" if data.get("ok") else "FAILED"
            reason = data.get("blocked_reason")
            if reason in ("unknown tool", "unexpected tool argument",
                          "invalid cart item", "invalid tool argument", "private data in tool arguments"):
                outcome = "BLOCKED"
                detail["reason"] = reason
            tool = str(data.get("tool", "")).partition("__")[2]
            detail["tool"] = tool if tool in CONTROL or tool in MERCHANT else "unknown"
        elif kind == "firewall.ai_review":  # verdict only; the model's wording stays out of the observer feed
            outcome = "REVIEW" if data.get("scam") else ("CLEAR" if data.get("ok") else "UNAVAILABLE")
        elif kind in OUTCOMES:
            outcome = OUTCOMES[kind]
            if kind == "firewall.flagged":
                detail["rules"] = sorted({f["rule_id"] for f in data.get("findings", [])
                                          if TOKEN.fullmatch(str(f.get("rule_id", "")))})
        else:
            continue
        if not isinstance(outcome, str) or not TOKEN.fullmatch(outcome):
            continue
        if type(data.get("amount_tetri")) is int:
            detail["amount_tetri"] = data["amount_tetri"]
        trace = event.get("request_id") or data.get("session_id") or ""
        result.append({"id": event["seq"], "at": datetime.fromisoformat(event["ts"]).timestamp(),
                       "subject": trace if TRACE.fullmatch(trace) else "", "kind": kind,
                       "outcome": outcome, "detail": detail})
    return result

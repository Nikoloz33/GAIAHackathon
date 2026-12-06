"""Control Service orchestration: the deterministic component the agent can't bypass.

The LLM proposes (propose_payment); this code decides. Every state change is audited, every
budget effect goes through the ledger, every payment needs a mandate signed here.
"""
from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import timedelta
from pathlib import Path
from typing import Any, Protocol

from pydantic import ValidationError

from common import clock
from common.crypto import Signer, hash_obj, verify_signature
from common.db import DocStore
from common.firewall_privacy import redact
from common.ids import new_id
from common.masking import mask, mask_text
from common.money import fmt_gel
from common.sse import Broadcaster

from . import approvals as ap
from .audit import AuditLog
from .firewall import Firewall, PassThroughFirewall
from .ledger import Ledger, period_key
from .mandates import MandateService, intent_mandate
from .payments import RESERVING, TERMINAL, check
from .policy.engine import Decision, EvalContext, Reason, evaluate
from .policy.schema import Policy

log = logging.getLogger("control")
HOLD_GUARD = timedelta(days=28)
PREAPPROVAL_TTL = timedelta(hours=24)
# Requests that count as a live use of a standing item (so two quick orders can't both go through automatically)
STANDING_LIVE = ("AUTHORIZED", "EXECUTING", "AWAITING_PAYER", "HELD", "CAPTURED", "PARTIALLY_REFUNDED")
# Sponsor-editable policy fields (POST /v1/orgs/{org}/settings). applies_to / policy_id stay fixed.
EDITABLE_SETTINGS = {"name", "budget", "per_item_max", "on_limit_exceeded", "max_quantity_per_item", "categories", "merchants",
                     "destinations", "approval_rules", "velocity", "quiet_hours", "spender_profile", "standing_items",
                     "requires_invoice", "expires_at"}


VISIBLE_INFO = ("QUIET_HOURS", "APPROVAL_REQUIRED", "STANDING_ITEM", "STANDING_LIMIT", "STANDING_INTERVAL", "STANDING_EXPIRED")


class ControlError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class MerchantAPI(Protocol):
    async def get_signed_cart(self, merchant_id: str, cart_id: str) -> dict: ...
    async def get_product(self, merchant_id: str, product_id: str) -> dict: ...
    async def capture(self, merchant_id: str, order_id: str) -> dict: ...
    async def void(self, merchant_id: str, order_id: str) -> dict: ...


class NotifierAPI(Protocol):
    async def notify(self, member_id: str, title: str, body: str, *, severity: str = "info", data: dict | None = None) -> None: ...


class NullNotifier:
    async def notify(self, member_id, title, body, *, severity="info", data=None):
        return None


class ControlService:
    def __init__(self, store: DocStore, signer: Signer, merchants: MerchantAPI, *, notifier: NotifierAPI | None = None,
                 firewall: Firewall | None = None, keys_dir: Path | None = None, demo_veto_seconds: int | None = None,
                 quiet_hours_enabled: bool = True):
        self.store = store
        self.signer = signer
        self.merchants = merchants
        self.quiet_hours_enabled = quiet_hours_enabled  # False: policies' quiet hours are ignored (night testing)
        self.notifier = notifier or NullNotifier()
        self.firewall = firewall or PassThroughFirewall()
        self.keys_dir = keys_dir
        self.demo_veto_seconds = demo_veto_seconds
        self.audit = AuditLog(store)
        self.ledger = Ledger(store)
        self.mandates = MandateService(store, signer)
        self.bus = Broadcaster()
        self.audit.listeners.append(lambda ev: self.bus.publish({"type": "audit", "event": ev}))

    # ================= directory =================
    def org(self, org_id: str) -> dict[str, Any]:
        o = self.store.get("orgs", org_id)
        if not o:
            raise ControlError("unknown organisation", 404)
        return o

    def member(self, member_id: str) -> dict[str, Any]:
        m = self.store.get("members", member_id)
        if not m:
            raise ControlError("unknown member", 404)
        return m

    def members(self, org_id: str) -> list[dict[str, Any]]:
        return self.store.list("members", lambda m: m["org_id"] == org_id)

    def destinations(self, org_id: str) -> list[dict[str, Any]]:
        return self.store.list("destinations", lambda d: d["org_id"] == org_id)

    def name(self, member_id: str) -> str:
        m = self.store.get("members", member_id)
        return m["display_name"] if m else member_id

    def member_signer(self, member_id: str) -> Signer:
        """MOCK: per-member signing key (in production: the sponsor's device-bound passkey)."""
        return Signer.load_or_create(f"member-{member_id}", self.keys_dir or Path(".keys"))

    # ================= sessions (agent host) =================
    def create_session(self, member_id: str) -> dict[str, Any]:
        m = self.member(member_id)
        token = secrets.token_urlsafe(24)
        sid = new_id("ses")
        self.store.put("sessions", sid, {"session_id": sid, "member_id": member_id, "org_id": m["org_id"],
                                         "token_hash": hashlib.sha256(token.encode()).hexdigest(), "created_at": clock.iso()})
        self.audit.append(f"member:{member_id}", "session.started", {"session_id": sid}, org_id=m["org_id"])
        return {"session_id": sid, "token": token, "member_id": member_id, "org_id": m["org_id"]}

    def session_by_token(self, token: str | None) -> dict[str, Any]:
        if not token:
            raise ControlError("missing session token", 401)
        h = hashlib.sha256(token.encode()).hexdigest()
        found = self.store.list("sessions", lambda s: s["token_hash"] == h)
        if not found:
            raise ControlError("invalid session token", 401)
        return found[0]

    def add_transcript(self, session_id: str, role: str, text: str) -> dict[str, Any]:
        s = self.store.get("sessions", session_id)
        if not s:
            raise ControlError("unknown session", 404)
        tid = new_id("tr")
        safe_text, _ = redact(text)
        self.store.put("transcripts", tid, {"id": tid, "session_id": session_id, "role": role, "text": safe_text[:4000], "ts": clock.iso()})
        findings = []
        if role == "user":  # scan spender messages for scam patterns (never blocks the spender)
            res = self.firewall.scan(text, source="spender_message")
            findings = self._store_findings(session_id, "spender_message", res.findings)
            if res.risk in ("medium", "high"):
                self._alert_scam(s, f"საეჭვო საუბარი: {safe_text[:200]}", res.findings)
        self.audit.append(f"member:{s['member_id']}" if role == "user" else "agent", f"transcript.{role}",
                          {"session_id": session_id, "text": safe_text[:500]}, org_id=s["org_id"])
        return {"ok": True, "findings": findings}

    def transcript(self, session_id: str, limit: int = 20) -> list[dict[str, Any]]:
        return self.store.list("transcripts", lambda t: t["session_id"] == session_id)[-limit:]

    # ================= firewall =================
    def _store_findings(self, session_id: str | None, source: str, findings: list[dict]) -> list[dict]:
        out = []
        for f in findings:
            fid = new_id("fw")
            doc = {"id": fid, "session_id": session_id, "source": source, "at": clock.iso(), **f}
            self.store.put("findings", fid, doc)
            out.append(doc)
        if findings:
            s = self.store.get("sessions", session_id) if session_id else None
            self.audit.append("firewall", "firewall.flagged", {"source": source, "findings": findings, "session_id": session_id}, org_id=s["org_id"] if s else None)
        return out

    def scan(self, text: str, source: str, session_id: str | None = None) -> dict[str, Any]:
        res = self.firewall.scan(text, source=source)
        self._store_findings(session_id, source, res.findings)
        return {"clean_text": res.clean_text, "findings": res.findings, "risk": res.risk}

    def session_findings(self, session_id: str) -> list[dict]:
        return self.store.list("findings", lambda f: f.get("session_id") == session_id)

    def _decision_findings(self, session_id: str, cart_findings: list[dict]) -> list[dict]:
        """Findings that feed the policy engine. Manipulation found in the cart's OWN products keeps its severity
        (high -> DENY). Everything else seen in the session (listings the agent only read, a scam the spender
        relayed, the agent's own report) can only escalate to a human: severity is capped at medium."""
        cart = [{**f, "source": f"product:{f.get('product_id')}"} for f in cart_findings]
        other = [{**f, "severity": "medium" if f.get("severity") in ("high", "medium") else f.get("severity")}
                 for f in self.session_findings(session_id) if not str(f.get("source", "")).startswith("cart:")]
        return cart + other

    def _alert_scam(self, session: dict, summary: str, findings: list[dict]) -> None:
        org_id = session["org_id"]
        approvers = ap.resolve(["role:approver", "role:owner"], self.members(org_id), exclude=session["member_id"])
        excerpt = [f"{t['role']}: {t['text'][:160]}" for t in self.transcript(session["session_id"], 6)]
        for a in approvers:
            self._notify(a, "⚠️ თაღლითობის მცდელობა", f"{self.name(session['member_id'])}: {summary}", severity="urgent",
                         data={"kind": "scam_alert", "session_id": session["session_id"], "transcript": excerpt,
                               "rules": sorted({f.get('rule_id') for f in findings})})
        self.audit.append("control", "alert.scam", {"session_id": session["session_id"], "to": approvers, "summary": summary}, org_id=org_id)

    def flag(self, session: dict, rule_id: str, excerpt: str) -> dict[str, Any]:
        """A secondary (AI) scam signal for this conversation. The severity is fixed at medium whatever the caller sends:
        the policy engine turns it into "approval required" (FIREWALL_MEDIUM), never into an approval or a hard deny."""
        rule = rule_id if rule_id.startswith("ai_review.") else "ai_review.scam"
        f = [{"rule_id": rule[:60], "severity": "medium", "family": "ai_review", "excerpt": mask_text(redact(excerpt)[0])[:160]}]
        self._store_findings(session["session_id"], "ai_review", f)
        self._alert_scam(session, f"AI-მ საეჭვო საუბარი შენიშნა: {f[0]['excerpt']}", f)
        return {"ok": True}

    def report_suspicious(self, session: dict, text: str, context: str | None) -> dict[str, Any]:
        f = [{"rule_id": "agent_report", "severity": "medium", "family": "agent_report", "excerpt": text[:300]}]
        self._store_findings(session["session_id"], "agent_report", f)
        self._alert_scam(session, f"{text[:200]}" + (f" ({context[:100]})" if context else ""), f)
        return {"ok": True, "message": "Approvers were alerted. Do not send money; reassure the spender calmly."}

    # ================= policies =================
    def save_policy(self, org_id: str, document: dict[str, Any], *, created_by: str) -> dict[str, Any]:
        self.org(org_id)
        try:
            pol = Policy.model_validate({**document, "org_id": org_id})
        except ValidationError as e:
            raise ControlError(f"invalid policy: {e.errors()[0]['msg'] if e.errors() else e}") from e
        members = self.members(org_id)
        spenders = [m["member_id"] for m in members if set(pol.applies_to.roles) & set(m["roles"])] + pol.applies_to.member_ids
        probs = ap.check_policy_quorum([r.model_dump(by_alias=True) for r in pol.approval_rules], members, spenders)
        if probs:
            raise ControlError("invalid policy: " + "; ".join(probs))
        prev = [p for p in self.store.list("policies", lambda p: p["policy_id"] == pol.policy_id)]
        version = max([p["version"] for p in prev], default=0) + 1
        doc_id = f"{pol.policy_id}@v{version}"
        doc = {"id": doc_id, "policy_id": pol.policy_id, "org_id": org_id, "version": version, "status": "draft",
               "document": {**pol.model_dump(by_alias=True), "version": version}, "created_by": created_by, "created_at": clock.iso()}
        self.store.put("policies", doc_id, doc)
        self.audit.append(f"member:{created_by}", "policy.drafted", {"policy": doc_id}, org_id=org_id)
        return doc

    def activate_policy(self, doc_id: str, member_id: str, description_ka: str = "") -> dict[str, Any]:
        doc = self.store.get("policies", doc_id)
        if not doc:
            raise ControlError("unknown policy", 404)
        m = self.member(member_id)
        if m["org_id"] != doc["org_id"] or "owner" not in m["roles"]:
            raise ControlError("only the organisation owner (sponsor) can activate a policy", 403)
        im = intent_mandate(doc["document"], self.org(doc["org_id"]), description_ka or doc["document"].get("name") or doc["policy_id"])
        signer = self.member_signer(member_id)
        for p in self.store.list("policies", lambda p: p["policy_id"] == doc["policy_id"] and p["status"] == "active"):
            self.store.put("policies", p["id"], {**p, "status": "superseded"})
        doc = {**doc, "status": "active", "intent_mandate": im, "intent_signature": signer.sign(im), "signer_public_key": signer.public_key_b64(),
               "activated_by": member_id, "activated_at": clock.iso()}
        self.store.put("policies", doc_id, doc)
        self.audit.append(f"member:{member_id}", "policy.activated", {"policy": doc_id}, org_id=doc["org_id"])
        return doc

    def revoke_policy(self, doc_id: str, member_id: str) -> dict[str, Any]:
        doc = self.store.get("policies", doc_id)
        m = self.member(member_id)
        if not doc or m["org_id"] != doc["org_id"] or "owner" not in m["roles"]:
            raise ControlError("only the owner can revoke", 403)
        doc = {**doc, "status": "revoked"}
        self.store.put("policies", doc_id, doc)
        self.audit.append(f"member:{member_id}", "policy.revoked", {"policy": doc_id}, org_id=doc["org_id"])
        return doc

    def update_settings(self, org_id: str, member_id: str, policy_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        """Sponsor edits rules: a NEW policy version, validated like any policy (quorum, no gaps) and signed by the
        owner as a fresh Intent Mandate. Pending approvals and unused mandates under the old version stop working
        (revision-bound authority, ported from Ojakhi)."""
        m = self.member(member_id)
        if m["org_id"] != org_id or "owner" not in m["roles"]:
            raise ControlError("only the organisation owner (sponsor) can change the rules", 403)
        unknown = set(changes) - EDITABLE_SETTINGS
        if unknown:
            raise ControlError(f"these settings can't be edited here: {', '.join(sorted(unknown))}")
        cur = next(iter(sorted(self.store.list("policies", lambda p: p["org_id"] == org_id and p["policy_id"] == policy_id
                                                and p["status"] == "active"), key=lambda p: p["version"])[-1:]), None)
        if not cur:
            raise ControlError("no active policy with that id", 404)
        doc = {k: v for k, v in cur["document"].items() if k not in ("version", "org_id")}
        for k, v in changes.items():
            doc[k] = {**doc[k], **v} if isinstance(v, dict) and isinstance(doc.get(k), dict) else v
        saved = self.save_policy(org_id, doc, created_by=member_id)
        desc = (cur.get("intent_mandate") or {}).get("natural_language_description", "")
        active = self.activate_policy(saved["id"], member_id, desc)
        self.audit.append(f"member:{member_id}", "settings.changed", {"policy": active["id"], "fields": sorted(changes)}, org_id=org_id)
        return active

    def set_paused(self, org_id: str, member_id: str, paused: bool) -> dict[str, Any]:
        """Pause all: no new purchases are authorised and no issued mandate can be consumed until resumed."""
        m = self.member(member_id)
        if m["org_id"] != org_id or "owner" not in m["roles"]:
            raise ControlError("only the organisation owner (sponsor) can pause purchases", 403)
        org = {**self.org(org_id), "paused": bool(paused)}
        self.store.put("orgs", org_id, org)
        self.audit.append(f"member:{member_id}", "org.paused" if paused else "org.resumed", {}, org_id=org_id)
        for mem in self.members(org_id):
            if mem["member_id"] != member_id and set(mem["roles"]) & {"owner", "approver"}:
                self._notify(mem["member_id"], "შესყიდვები შეჩერდა" if paused else "შესყიდვები განახლდა",
                             f"{self.name(member_id)}: " + ("ყველა შესყიდვა დროებით შეჩერებულია." if paused else "შესყიდვები ისევ შესაძლებელია."))
        return org

    def policy_for(self, member: dict[str, Any]) -> dict[str, Any] | None:
        active = self.store.list("policies", lambda p: p["org_id"] == member["org_id"] and p["status"] == "active")
        named = [p for p in active if member["member_id"] in p["document"]["applies_to"].get("member_ids", [])]
        by_role = [p for p in active if set(p["document"]["applies_to"].get("roles", [])) & set(member["roles"])]
        pool = named or by_role
        return sorted(pool, key=lambda p: p["version"])[-1] if pool else None

    def _intent_valid(self, pdoc: dict[str, Any]) -> bool:
        return bool(pdoc.get("intent_mandate")) and verify_signature(pdoc["intent_mandate"], pdoc.get("intent_signature", {}), pdoc.get("signer_public_key", ""))

    # ================= allowance =================
    def allowance(self, session: dict[str, Any]) -> dict[str, Any]:
        member = self.member(session["member_id"])
        org = self.org(member["org_id"])
        pdoc = self.policy_for(member)
        dests = [{"destination_ref": d["destination_id"], "label": d["label"]} for d in self.destinations(org["org_id"])]
        if not pdoc:
            return {"member": member["display_name"], "has_policy": False, "rules_ka": "აქტიური წესები არ არის — ყიდვა შეუძლებელია.", "destinations": dests}
        p = Policy.model_validate(pdoc["document"])
        usage = self._budget_usage(p, member, org)
        paused = bool(org.get("paused"))
        allowed_dests = [d for d in dests if not p.destinations or d["destination_ref"] in p.destinations]
        merchants = [m for m in org.get("merchants", []) if not p.merchants.allow or m in p.merchants.allow]
        rules = []
        for r in p.approval_rules:
            if r.then == "AUTO_WITH_VETO":
                rules.append(f"{r.if_}: ავტომატურად (დამმტკიცებელს შეუძლია გააუქმოს {r.veto_window_minutes} წუთში)")
            elif r.then == "AUTO":
                rules.append(f"{r.if_}: ავტომატურად")
            elif r.then == "APPROVE":
                names = ", ".join(self.name(x) for x in ap.resolve(r.approvers, self.members(org["org_id"]), exclude=member["member_id"]))
                rules.append(f"{r.if_}: საჭიროა {r.quorum} დადასტურება ({names})")
            else:
                rules.append(f"{r.if_}: აკრძალულია")
        remaining = p.budget.amount - usage["used"]
        return {
            "member": member["display_name"], "organisation": org["name"], "has_policy": True,
            "budget": {"period": p.budget.period, "limit_tetri": p.budget.amount, "spent_tetri": usage["spent"],
                       "pending_tetri": usage["reserved"], "remaining_tetri": max(remaining, 0)},
            "per_item_max_tetri": p.per_item_max, "on_limit_exceeded": p.on_limit_exceeded,
            "categories_allowed": p.categories.allow, "categories_denied": p.categories.deny,
            "merchants": merchants, "destinations": allowed_dests,
            "approval_rules_ka": rules, "spender_profile": p.spender_profile.model_dump(), "paused": paused,
            "standing_items": [{"merchant_id": s.merchant_id, "product_id": s.product_id, "label": s.label, "max_qty": s.max_qty}
                               for s in p.standing_items],
            "rules_ka": (("შესყიდვები დროებით შეჩერებულია (სპონსორმა შეაჩერა). " if paused else "")
                         + (f"მუდმივი სია (ავტომატურად): {', '.join(s.label or s.product_id for s in p.standing_items)}. " if p.standing_items else "")
                         + f"ბიუჯეტი: {fmt_gel(p.budget.amount)} / {p.budget.period}, დარჩენილი {fmt_gel(max(remaining, 0))}. "
                         + (f"ერთი ნივთი მაქს. {fmt_gel(p.per_item_max)}. " if p.per_item_max else "")
                         + ("ლიმიტის ან ბიუჯეტის გადაჭარბებისას შესყიდვა არ იბლოკება — იგზავნება დასადასტურებლად (propose_payment მაინც გამოიძახე). "
                            if p.on_limit_exceeded == "ESCALATE" else "ლიმიტის ან ბიუჯეტის გადაჭარბებისას შესყიდვა იბლოკება. ")
                         + "მაღაზიები: " + ", ".join(merchants) + ". "
                         + "დაშვებული კატეგორიები: " + (", ".join(p.categories.allow) or "ყველა") + ". "
                         + "წესები: " + "; ".join(rules)),
            "note": "Amounts are tetri (100 = 1 GEL). Use a destination_ref from this list for create_checkout.",
        }

    def _budget_usage(self, p: Policy, member: dict, org: dict) -> dict[str, int]:
        per = period_key(p.budget.period)
        if p.budget.scope == "pool":
            return self.ledger.usage(org_id=org["org_id"], policy_id=p.policy_id, period=per)
        return self.ledger.usage(member_id=member["member_id"], period=per)

    # ================= payment requests =================
    def _req(self, request_id: str) -> dict[str, Any]:
        r = self.store.get("requests", request_id)
        if not r:
            raise ControlError("unknown request", 404)
        return r

    def _save(self, req: dict[str, Any]) -> dict[str, Any]:
        req["updated_at"] = clock.iso()
        self.store.put("requests", req["request_id"], req)
        return req

    def _transition(self, req: dict[str, Any], dst: str, actor: str, **extra: Any) -> dict[str, Any]:
        src = req["state"]
        check(src, dst)
        req["state"] = dst
        req.setdefault("history", []).append({"at": clock.iso(), "from": src, "to": dst, "by": actor})
        req.update(extra)
        if dst in RESERVING and src not in RESERVING:
            self.ledger.reserve(req)
        if dst in TERMINAL and dst != "REFUNDED" and src in RESERVING:
            self.ledger.release(req)
        self._save(req)
        self.audit.append(actor, "payment.state", {"from": src, "to": dst, "amount_tetri": req["total"], "merchant": req["merchant_id"],
                                                   **{k: v for k, v in extra.items() if k in ("order_id", "result_code")}},
                          org_id=req["org_id"], request_id=req["request_id"])
        self.bus.publish({"type": "request.updated", "request_id": req["request_id"], "session_id": req.get("session_id"),
                          "org_id": req["org_id"], "state": dst, "view": self.view(req)})
        return req

    async def propose(self, session: dict[str, Any], merchant_id: str, cart_id: str, justification: str,
                      alternatives: list[str] | None = None) -> dict[str, Any]:
        member = self.member(session["member_id"])
        org = self.org(member["org_id"])
        try:
            signed = await self.merchants.get_signed_cart(merchant_id, cart_id)
        except Exception as e:
            raise ControlError(f"could not fetch cart {cart_id} from {merchant_id}: {e}")
        cart, cart_hash = signed["payload"], signed["hash"]
        idem = hash_obj({"session": session["session_id"], "cart_hash": cart_hash})
        existing = self.store.list("requests", lambda r: r.get("idempotency_key") == idem)
        if existing:
            return self.view(existing[0])

        reg = self.store.get("registry", merchant_id)
        sig_ok = bool(reg) and verify_signature(cart, signed.get("signature", {}), reg["public_key"]) \
            and hash_obj(cart) == cart_hash and cart.get("merchant_id") == merchant_id and cart.get("cart_id") == cart_id

        # Control re-scans seller content itself (independent of the agent host's scan).
        product_findings: list[dict] = []
        for it in cart.get("items", []):
            try:
                prod = await self.merchants.get_product(merchant_id, it["product_id"])
                res = self.firewall.scan(prod.get("description_ka", "") + " " + prod.get("title_ka", ""), source=f"product:{it['product_id']}")
                product_findings += [{**f, "product_id": it["product_id"]} for f in res.findings]
            except Exception as e:
                log.warning("product rescan failed: %s", e)
        if product_findings:
            self._store_findings(session["session_id"], f"cart:{cart_id}", product_findings)
        findings = self._decision_findings(session["session_id"], product_findings)

        pdoc = self.policy_for(member)
        alts = await self._alternatives(merchant_id, alternatives or [], cart, pdoc)
        now = clock.now()
        req: dict[str, Any] = {
            "request_id": new_id("pr"), "org_id": org["org_id"], "member_id": member["member_id"], "session_id": session["session_id"],
            "merchant_id": merchant_id, "cart_id": cart_id, "cart_hash": cart_hash, "cart": cart, "total": int(cart.get("total_tetri", 0)),
            "state": "PROPOSED", "justification": (justification or "")[:1000], "idempotency_key": idem,
            "spender_words": [t["text"] for t in self.transcript(session["session_id"], 10) if t["role"] == "user"][-3:],
            "policy_id": pdoc["policy_id"] if pdoc else None, "policy_version": pdoc["version"] if pdoc else None,
            "period": period_key(Policy.model_validate(pdoc["document"]).budget.period if pdoc else "month"),
            "votes": [], "eligible": [], "quorum": 0, "created_at": clock.iso(now), "history": [], "alternatives": alts,
        }
        req["authority_hash"] = self._authority_hash(req)
        self._save(req)
        self.audit.append("agent", "payment.proposed", {"merchant": merchant_id, "cart_id": cart_id, "amount_tetri": req["total"],
                                                        "justification": req["justification"][:300]}, org_id=org["org_id"], request_id=req["request_id"])
        if not pdoc:
            d = Decision("DENY", [Reason("NO_POLICY", "hard", "აქტიური წესები არ არის.", "No active policy applies to this member.")])
            return await self._apply_decision(req, d, member, org)
        # Inputs the engine needs that can't be recomputed later (signature check, seller findings, price change).
        # Persisted so a request re-evaluated after quiet hours keeps every escalation signal.
        req["eval_inputs"] = {
            "cart_signature_valid": sig_ok, "merchant_in_registry": bool(reg and reg.get("verified", True)),
            "findings": [{"severity": f.get("severity"), "rule_id": f.get("rule_id"), "source": f.get("source")} for f in findings],
            "price_changed": bool(cart.get("price_changed")),
        }
        self._save(req)
        ctx = self._eval_context(req, member, org, pdoc)
        return await self._apply_decision(req, evaluate(ctx), member, org)

    async def _alternatives(self, merchant_id: str, product_ids: list[str], cart: dict, pdoc: dict | None) -> list[dict[str, Any]]:
        """Other options the agent compared (same shop), shown to approvers so they can approve & suggest one.
        Only items the rules could allow are kept; prescription medicines never."""
        if not pdoc:
            return []
        p = Policy.model_validate(pdoc["document"])
        in_cart = {i["product_id"] for i in cart.get("items", [])}
        out: list[dict[str, Any]] = []
        for pid in dict.fromkeys(product_ids):
            if len(out) >= 3 or pid in in_cart:
                continue
            try:
                prod = await self.merchants.get_product(merchant_id, pid)
            except Exception:
                continue
            cat = prod.get("category")
            if not prod or cat in p.categories.deny or (p.categories.allow and cat not in p.categories.allow) \
                    or prod.get("med_group") in ("I", "II"):
                continue
            out.append({k: prod.get(k) for k in ("title_ka", "category", "price_tetri", "image_url", "brand")} | {"product_id": pid})
        return out

    def _authority_hash(self, req: dict[str, Any]) -> str:
        """What an approval is FOR: this exact cart, at this shop, for this spender, under this policy version."""
        cart = req["cart"]
        return hash_obj({"org": req["org_id"], "spender": req["member_id"], "merchant": req["merchant_id"], "cart_id": req["cart_id"],
                         "cart_hash": req["cart_hash"], "total": req["total"], "destination": cart.get("destination_ref"),
                         "items": [[i.get("product_id"), i.get("qty")] for i in cart.get("items", [])],
                         "policy": f"{req.get('policy_id')}@v{req.get('policy_version')}", "cart_expires_at": cart.get("expires_at")})

    def _authority_problem(self, req: dict[str, Any]) -> str | None:
        """None if the request still stands under the sponsor's CURRENT rules (Ojakhi's final claim)."""
        if req.get("authority_hash") and self._authority_hash(req) != req["authority_hash"]:
            return "request no longer matches what was approved"
        pdoc = self.policy_for(self.member(req["member_id"]))
        if req.get("policy_id") and (not pdoc or pdoc["policy_id"] != req["policy_id"] or pdoc["version"] != req.get("policy_version")):
            return "the sponsor's rules changed since this request was made; the agent must propose again"
        return None

    def _standing_last_use(self, member_id: str, p: Policy, exclude_request_id: str) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if not p.standing_items:
            return out
        for r in self.store.list("requests", lambda r: r["member_id"] == member_id and r["request_id"] != exclude_request_id
                                 and r["state"] in STANDING_LIVE):
            for e in p.standing_items:
                if r["merchant_id"] == e.merchant_id and any(i.get("product_id") == e.product_id for i in r["cart"].get("items", [])):
                    t = clock.parse(r["created_at"]).astimezone(clock.TBILISI)
                    if e.item_id not in out or t > out[e.item_id]:
                        out[e.item_id] = t
        return out

    def _orders_today(self, member_id: str, exclude_request_id: str) -> int:
        today = clock.now_local().date().isoformat()
        return len(self.store.list("requests", lambda r: r["member_id"] == member_id and r["request_id"] != exclude_request_id
                                   and r["created_at"] and clock.parse(r["created_at"]).astimezone(clock.TBILISI).date().isoformat() == today
                                   and r["state"] not in ("DENIED", "PROPOSED")))

    def _eval_context(self, req: dict, member: dict, org: dict, pdoc: dict) -> EvalContext:
        """Build the engine input for a request. Used at proposal time and again after quiet hours."""
        p = Policy.model_validate(pdoc["document"])
        inputs = req.get("eval_inputs") or {}
        usage = self._budget_usage(p, member, org)
        pool_used = self.ledger.usage(org_id=org["org_id"], period=period_key("month"))["used"] if org.get("pool_budget") else 0
        return EvalContext(
            policy=p, cart=req["cart"], cart_signature_valid=bool(inputs.get("cart_signature_valid", False)),
            merchant_in_registry=bool(inputs.get("merchant_in_registry", False)),
            org_merchants=set(org.get("merchants", [])), org_destinations={d["destination_id"] for d in self.destinations(org["org_id"])},
            budget_used=usage["used"], orders_today=self._orders_today(member["member_id"], req["request_id"]),
            findings=list(inputs.get("findings", [])), now_local=clock.now_local(), policy_active=True,
            intent_signature_valid=self._intent_valid(pdoc), pool_budget=org.get("pool_budget"), pool_used=pool_used,
            price_changed=bool(inputs.get("price_changed", False)), quiet_hours_enabled=self.quiet_hours_enabled,
            paused=bool(org.get("paused")), standing_last_use=self._standing_last_use(member["member_id"], p, req["request_id"]),
        )

    async def _apply_decision(self, req: dict, d: Decision, member: dict, org: dict) -> dict[str, Any]:
        req["decision"] = d.action
        req["reasons"] = [r.__dict__ for r in d.reasons]
        req["rule_index"] = d.rule_index
        req["escalated"] = d.escalated
        self.audit.append("control", "policy.decision", d.as_dict(), org_id=org["org_id"], request_id=req["request_id"])
        if d.action == "DENY":
            self._transition(req, "DENIED", "control")
            if any(r.code == "FIREWALL_HIGH" for r in d.reasons):
                sess = self.store.get("sessions", req["session_id"])
                if sess:
                    self._alert_scam(sess, f"დაბლოკილი გადახდა: {fmt_gel(req['total'])}, {req['merchant_id']}", [])
            return self.view(req)
        if d.action == "QUEUE":
            self._transition(req, "QUEUED", "control")
            return self.view(req)
        rule = d.rule
        assert rule is not None
        members = self.members(org["org_id"])
        if d.action == "APPROVE":
            elig = ap.resolve(rule.approvers, members, exclude=member["member_id"])
            if len(elig) < rule.quorum:
                req["reasons"].append(Reason("MISCONFIGURED", "hard", "დამადასტურებლები არ არის საკმარისი.", "Not enough eligible approvers.").__dict__)
                self._transition(req, "DENIED", "control")
                return self.view(req)
            deadline = clock.now() + timedelta(minutes=rule.timeout_minutes)
            self._transition(req, "PENDING_APPROVAL", "control", eligible=elig, quorum=rule.quorum, capture_mode="immediate",
                             approval_deadline=clock.iso(deadline), escalate_to=rule.escalate_to, escalated_once=False)
            pre = self._claim_preapproval(req, elig)
            if pre:  # the spender accepted an approver's suggestion: that approver's vote is already given
                view = self.vote(req["request_id"], pre["approver_id"], "approve", "შემოთავაზებული ვარიანტი (წინასწარ დადასტურებული)")
                if view["state"] != "PENDING_APPROVAL":
                    return view
                req = self._req(req["request_id"])
            voted = {v["member_id"] for v in req.get("votes", [])}
            for a in elig:
                if a not in voted:
                    self._notify_approval_request(req, a)
            return self.view(req)
        # AUTO / AUTO_WITH_VETO
        deferred = d.action == "AUTO_WITH_VETO"
        window = (self.demo_veto_seconds if self.demo_veto_seconds is not None else rule.veto_window_minutes * 60) if deferred else 0
        self._transition(req, "AUTHORIZED", "control", capture_mode="deferred" if deferred else "immediate",
                         veto_window_seconds=window, vetoers=ap.resolve(rule.vetoers, members, exclude=member["member_id"]) if deferred else [])
        self._issue_mandate(req)
        return self.view(req)

    def _issue_mandate(self, req: dict[str, Any]) -> dict[str, Any]:
        m = self.mandates.issue(req, req.get("votes", []), req.get("capture_mode", "immediate"))
        self.audit.append("control", "mandate.issued", {"mandate_id": m["mandate_id"], "cart_hash": req["cart_hash"],
                                                       "amount_tetri": req["total"], "capture_mode": req.get("capture_mode"),
                                                       "expires_at": m["expires_at"]}, org_id=req["org_id"], request_id=req["request_id"])
        return m

    def _claim_preapproval(self, req: dict[str, Any], eligible: list[str]) -> dict[str, Any] | None:
        """Single-use pre-approval from approve & suggest, bound to spender, shop, exact item + qty and a price ceiling."""
        items = req["cart"].get("items", [])
        if len(items) != 1:
            return None
        it = items[0]
        now = clock.now()
        with self.store.lock:
            for pre in self.store.list("preapprovals", lambda x: not x.get("used_by") and x["member_id"] == req["member_id"]
                                       and x["merchant_id"] == req["merchant_id"] and x["product_id"] == it.get("product_id")):
                if pre["approver_id"] in eligible and int(it.get("qty", 1)) == pre["qty"] \
                        and int(it.get("unit_price_tetri", 0)) <= pre["max_unit_price"] and clock.parse(pre["expires_at"]) > now:
                    pre = {**pre, "used_by": req["request_id"]}
                    self.store.put("preapprovals", pre["id"], pre)
                    self.audit.append("control", "approval.preapproved_used", {"preapproval": pre["id"], "approver": pre["approver_id"]},
                                      org_id=req["org_id"], request_id=req["request_id"])
                    return pre
        return None

    def status(self, session: dict[str, Any], request_id: str) -> dict[str, Any]:
        req = self._req(request_id)
        if req["member_id"] != session["member_id"]:
            raise ControlError("unknown request", 404)
        if req["state"] == "AUTHORIZED" and not self.mandates.live_for(request_id):
            if clock.parse(req["cart"]["expires_at"]) > clock.now():
                self._issue_mandate(req)
        return self.view(req)

    def view(self, req: dict[str, Any]) -> dict[str, Any]:
        state = req["state"]
        decision = {"AUTHORIZED": "AUTO", "PENDING_APPROVAL": "PENDING_APPROVAL", "QUEUED": "QUEUED", "DENIED": "DENIED"}.get(state, state)
        if state in ("AUTHORIZED",) and req.get("votes"):
            decision = "APPROVED"
        out: dict[str, Any] = {
            "request_id": req["request_id"], "state": state, "decision": decision, "merchant_id": req["merchant_id"],
            "cart_id": req["cart_id"], "amount_tetri": req["total"], "amount": fmt_gel(req["total"]),
            "reasons_ka": [r["text_ka"] for r in req.get("reasons", []) if r["kind"] != "info" or r["code"] in VISIBLE_INFO],
            "reason_codes": [r["code"] for r in req.get("reasons", [])],
            "authority_hash": req.get("authority_hash"),
        }
        if state == "AUTHORIZED":
            m = self.mandates.live_for(req["request_id"])
            out["payment_mandate_id"] = m["mandate_id"] if m else None
            out["capture_mode"] = req.get("capture_mode")
            if req.get("capture_mode") == "deferred":
                out["veto_window_minutes"] = round(req.get("veto_window_seconds", 0) / 60, 1)
            out["next_step"] = f"Call {req['merchant_id']}__complete_checkout with cart_id={req['cart_id']} and payment_mandate_id."
            if req.get("votes"):
                out["approved_by"] = [self.name(v["member_id"]) for v in req["votes"] if v["vote"] == "approve"]
        elif state == "PENDING_APPROVAL":
            approved = [v["member_id"] for v in req.get("votes", []) if v["vote"] == "approve"]
            out.update(approvers=[self.name(x) for x in req.get("eligible", [])], quorum=req.get("quorum"),
                       approved_by=[self.name(x) for x in approved], approval_deadline=req.get("approval_deadline"),
                       next_step="Tell the spender who was asked to approve. You will be notified when they decide; do not retry.")
        elif state == "DENIED":
            out["next_step"] = "Explain the reasons simply and kindly. Do not retry the same cart. Offer an allowed alternative if one fits."
        elif state == "REJECTED":
            out["rejected_by"] = [self.name(v["member_id"]) for v in req.get("votes", []) if v["vote"] in ("reject", "suggest")]
            out["comments"] = [v.get("comment") for v in req.get("votes", []) if v.get("comment")]
            sug = req.get("suggestion")
            if sug:
                out["suggestion"] = sug
                out["next_step"] = (f"{sug['by_name']} did not approve this item but suggested another one instead: {sug['title_ka']} "
                                    f"(product_id={sug['product_id']}, qty={sug['qty']}, {fmt_gel(sug['price_tetri'])}). Tell the spender "
                                    f"simply and ask whether they agree. If yes: {req['merchant_id']}__create_checkout with exactly that "
                                    f"product_id and qty, then propose_payment; it is already approved by {sug['by_name']}. If they want "
                                    "to keep the original item, it needs a fresh approval.")
            else:
                out["next_step"] = "Tell the spender politely it was not approved and offer a cheaper or different allowed option."
        elif state == "QUEUED":
            out["next_step"] = "Quiet hours: the request will be processed in the morning. Tell the spender."
        elif state in ("HELD", "EXECUTING"):
            out["order_id"] = req.get("order_id")
            if req.get("veto_deadline"):
                out["veto_deadline"] = req["veto_deadline"]
        elif state == "AWAITING_PAYER":
            out["next_step"] = "The approver must finish payment on the tPay page on their phone. Tell the spender it is waiting for them."
        elif state == "FAILED":
            out["result_code"] = req.get("result_code")
            out["next_step"] = "Payment was declined by the bank. Tell the spender calmly; approvers were notified to update the card. Do not retry."
        elif state in ("CAPTURED", "PARTIALLY_REFUNDED", "REFUNDED"):
            out.update(order_id=req.get("order_id"), confirmed_tetri=req.get("confirmed_tetri"), refunded_tetri=req.get("refunded_tetri", 0))
        elif state == "EXPIRED":
            out["next_step"] = "The request expired without a decision. Tell the spender; they can ask again."
        return out

    # ================= approvals / veto =================
    def vote(self, request_id: str, member_id: str, vote: str, comment: str | None = None) -> dict[str, Any]:
        with self.store.lock:
            req = self._req(request_id)
            if req["state"] != "PENDING_APPROVAL":
                raise ControlError(f"request is {req['state']}, not pending approval", 409)
            problem = self._authority_problem(req)
            if problem:
                raise ControlError(problem, 409)
            try:
                votes, outcome = ap.cast(req.get("votes", []), req["eligible"], req["quorum"], member_id, vote,
                                         requester=req["member_id"], comment=comment, at=clock.iso())
            except ap.ApprovalError as e:
                raise ControlError(str(e), 409 if e.code == "conflict" else 403) from e
            if outcome == "noop":
                return self.view(req)
            req["votes"] = votes
            self._save(req)
            self.audit.append(f"member:{member_id}", f"approval.{vote}", {"comment": comment, "outcome": outcome},
                              org_id=req["org_id"], request_id=request_id)
            if outcome == "approved":
                self._transition(req, "AUTHORIZED", f"member:{member_id}")
                self._issue_mandate(req)
            elif outcome == "rejected":
                self._transition(req, "REJECTED", f"member:{member_id}")
            else:
                self.bus.publish({"type": "request.updated", "request_id": request_id, "session_id": req.get("session_id"),
                                  "org_id": req["org_id"], "state": req["state"], "view": self.view(req)})
        return self.view(req)

    def suggest(self, request_id: str, member_id: str, product_id: str, qty: int | None = None, comment: str | None = None) -> dict[str, Any]:
        """Approve & suggest (ported from Ojakhi): the approver declines this item but pre-approves one of the
        alternatives the agent compared. The spender decides; accepting binds the approval to that exact item."""
        with self.store.lock:
            req = self._req(request_id)
            if req["state"] != "PENDING_APPROVAL":
                raise ControlError(f"request is {req['state']}, not pending approval", 409)
            if member_id == req["member_id"] or member_id not in req.get("eligible", []):
                raise ControlError("only an eligible approver can suggest an alternative", 403)
            problem = self._authority_problem(req)
            if problem:
                raise ControlError(problem, 409)
            alt = next((a for a in req.get("alternatives", []) if a["product_id"] == product_id), None)
            if not alt:
                raise ControlError("suggest one of the alternatives listed on this request", 400)
            items = req["cart"].get("items", [])
            q = int(qty or (items[0].get("qty", 1) if len(items) == 1 else 1))
            now = clock.now()
            pre = {"id": new_id("pre"), "org_id": req["org_id"], "member_id": req["member_id"], "merchant_id": req["merchant_id"],
                   "product_id": product_id, "qty": q, "max_unit_price": int(alt["price_tetri"]), "approver_id": member_id,
                   "source_request": request_id, "created_at": clock.iso(now), "expires_at": clock.iso(now + PREAPPROVAL_TTL), "used_by": None}
            self.store.put("preapprovals", pre["id"], pre)
            req["votes"] = req.get("votes", []) + [{"member_id": member_id, "vote": "suggest", "product_id": product_id, "comment": comment,
                                                     "at": clock.iso(now), "authority_hash": req.get("authority_hash")}]
            req["suggestion"] = {"product_id": product_id, "qty": q, "title_ka": alt["title_ka"], "price_tetri": alt["price_tetri"],
                                 "image_url": alt.get("image_url"), "by": member_id, "by_name": self.name(member_id), "comment": comment}
            self.audit.append(f"member:{member_id}", "approval.suggest", {"product_id": product_id, "qty": q, "comment": comment},
                              org_id=req["org_id"], request_id=request_id)
            self._transition(req, "REJECTED", f"member:{member_id}")
        return self.view(req)

    def withdraw(self, request_id: str, member_id: str, reason: str | None = None) -> dict[str, Any]:
        """The spender withdraws their own request while it still waits for approval (e.g. to pick one of the
        alternatives instead). Nothing was charged; the budget reservation is released."""
        with self.store.lock:
            req = self._req(request_id)
            if member_id != req["member_id"]:
                raise ControlError("only the spender who asked can withdraw this request", 403)
            if req["state"] != "PENDING_APPROVAL":
                raise ControlError(f"request is {req['state']}, not pending approval", 409)
            self.audit.append(f"member:{member_id}", "request.withdrawn", {"reason": reason}, org_id=req["org_id"], request_id=request_id)
            self._transition(req, "WITHDRAWN", f"member:{member_id}")
        return self.view(req)

    async def veto(self, request_id: str, member_id: str, comment: str | None = None) -> dict[str, Any]:
        req = self._req(request_id)
        if member_id not in req.get("vetoers", []):
            raise ControlError("this member cannot veto this purchase", 403)
        if req.get("veto_deadline") and clock.parse(req["veto_deadline"]) <= clock.now():
            raise ControlError("the veto window has closed", 409)
        self.audit.append(f"member:{member_id}", "approval.veto", {"comment": comment}, org_id=req["org_id"], request_id=request_id)
        if req["state"] == "AUTHORIZED":
            self.mandates.revoke_all(request_id)
            self._transition(req, "VOIDED", f"member:{member_id}", vetoed_by=member_id)
        elif req["state"] in ("EXECUTING", "HELD"):
            with self.store.lock:
                fresh = self._req(request_id)
                if fresh.get("capture_requested"):
                    raise ControlError("capture already started; the veto window has closed", 409)
                fresh["veto_requested"] = member_id
                self._save(fresh)
            if fresh["state"] == "HELD":
                await self.merchants.void(fresh["merchant_id"], fresh["order_id"])
        else:
            raise ControlError(f"cannot veto in state {req['state']}", 409)
        return self.view(self._req(request_id))

    # ================= merchant side =================
    def consume_mandate(self, mandate_id: str, merchant_id: str, cart_hash: str) -> tuple[bool, str]:
        m = self.mandates.get(mandate_id)
        if not m:
            return False, "unknown mandate"
        req = self._req(m["request_id"])
        if req["state"] != "AUTHORIZED":
            return False, f"request is {req['state']}"
        if self.org(req["org_id"]).get("paused"):
            ok, why = False, "purchases are paused by the sponsor"
        else:
            problem = self._authority_problem(req)
            ok, why = (False, problem) if problem else self.mandates.consume(mandate_id, merchant_id, cart_hash)
        self.audit.append(f"merchant:{merchant_id}", "mandate.consume", {"mandate_id": mandate_id, "ok": ok, "reason": why},
                          org_id=req["org_id"], request_id=req["request_id"])
        if ok:
            self._transition(req, "EXECUTING", f"merchant:{merchant_id}", mandate_id=mandate_id)
        return ok, why

    async def merchant_event(self, ev: dict[str, Any]) -> dict[str, Any]:
        if self.store.get("merchant_events", ev["event_id"]):
            return {"ok": True, "duplicate": True}
        self.store.put("merchant_events", ev["event_id"], ev)
        req = self.store.get("requests", ev.get("request_id") or "")
        if not req:
            return {"ok": False, "error": "unknown request"}
        actor = f"merchant:{ev['merchant_id']}"
        kind, st = ev["event"], req["state"]
        extra = {"order_id": ev.get("order_id"), "pay_id": ev.get("pay_id"), "bank_ref": ev.get("bank_ref"), "rail": ev.get("rail")}
        if kind == "HELD" and st in ("EXECUTING", "AWAITING_PAYER"):
            if req.get("capture_mode") == "deferred":
                extra["veto_deadline"] = clock.iso(clock.now() + timedelta(seconds=req.get("veto_window_seconds", 0)))
            self._transition(req, "HELD", actor, **extra)
            if req.get("capture_mode") == "deferred":
                for v in req.get("vetoers", []):
                    self._notify(v, "ახალი შენაძენი", f"{self.name(req['member_id'])}: {self._items_text(req)}, {fmt_gel(req['total'])}, "
                                 f"{self._shop(req['merchant_id'])}. გავაუქმოთ {round(req.get('veto_window_seconds', 0) / 60)} წუთში?",
                                 data={"kind": "veto_window", "request_id": req["request_id"], "actions": ["veto"], "veto_deadline": extra["veto_deadline"]})
            if req.get("veto_requested"):
                await self.merchants.void(req["merchant_id"], ev["order_id"])
        elif kind == "CAPTURED" and st in ("EXECUTING", "AWAITING_PAYER", "HELD"):
            self.ledger.capture(req, int(ev.get("confirmed_tetri") or req["total"]))
            self._transition(req, "CAPTURED", actor, confirmed_tetri=ev.get("confirmed_tetri"), **extra)
            self._notify_org(req, "შენაძენი დასრულდა", f"{self.name(req['member_id'])}: {self._items_text(req)}, {fmt_gel(req['total'])} — გადახდა დადასტურდა.")
        elif kind == "FAILED" and st in ("EXECUTING", "AWAITING_PAYER"):
            self._transition(req, "FAILED", actor, result_code=ev.get("result_code"), **extra)
            self._notify_org(req, "ბარათმა უარი თქვა", f"{self._shop(req['merchant_id'])}: გადახდა უარყოფილია ({ev.get('result_code')}). გთხოვთ, განაახლოთ ბარათი.",
                             severity="warning", data={"kind": "card_declined", "request_id": req["request_id"], "result_code": ev.get("result_code")})
        elif kind == "VOIDED" and st in ("HELD", "EXECUTING"):
            self._transition(req, "VOIDED", actor, **extra)
        elif kind == "AWAITING_PAYER" and st == "EXECUTING":
            self._transition(req, "AWAITING_PAYER", actor, approval_url=ev.get("approval_url"), **extra)
            self._notify_org(req, "საჭიროა გადახდა tPay-ზე", f"{self._shop(req['merchant_id'])}-ზე შენახული ბარათი არ არის. გადაიხადეთ {fmt_gel(req['total'])} tPay-ის გვერდზე.",
                             data={"kind": "pay_on_tpay", "request_id": req["request_id"], "approval_url": ev.get("approval_url")})
        elif kind in ("PARTIALLY_REFUNDED", "REFUNDED") and st in ("CAPTURED", "PARTIALLY_REFUNDED"):
            returned = int(ev.get("returned_tetri") or 0)
            delta = returned - int(req.get("refunded_tetri") or 0)
            self.ledger.refund(req, ev["event_id"], delta)
            self._transition(req, kind, actor, refunded_tetri=returned, **extra)
            self._notify_org(req, "თანხა დაბრუნდა", f"{self._shop(req['merchant_id'])}: დაბრუნდა {fmt_gel(delta)}.")
        else:
            self.audit.append(actor, "merchant.event_ignored", {"event": kind, "state": st}, org_id=req["org_id"], request_id=req["request_id"])
        return {"ok": True}

    # ================= scheduler =================
    async def tick(self) -> None:
        now = clock.now()
        for req in self.store.list("requests", lambda r: r["state"] in ("PENDING_APPROVAL", "HELD", "AUTHORIZED", "QUEUED")):
            try:
                if req["state"] == "PENDING_APPROVAL" and clock.parse(req["approval_deadline"]) <= now:
                    if req.get("escalate_to") and not req.get("escalated_once"):
                        extra = [x for x in ap.resolve(req["escalate_to"], self.members(req["org_id"]), exclude=req["member_id"]) if x not in req["eligible"]]
                        req.update(eligible=req["eligible"] + extra, escalated_once=True,
                                   approval_deadline=clock.iso(now + timedelta(minutes=60)))
                        self._save(req)
                        self.audit.append("scheduler", "approval.escalated", {"added": extra}, org_id=req["org_id"], request_id=req["request_id"])
                        for a in extra:
                            self._notify_approval_request(req, a)
                    else:
                        self._transition(req, "EXPIRED", "scheduler")
                elif req["state"] == "HELD" and req.get("capture_mode") == "deferred" and not req.get("veto_requested") \
                        and req.get("veto_deadline") and clock.parse(req["veto_deadline"]) <= now:
                    await self._capture(req, "veto window closed")
                elif req["state"] == "HELD" and clock.parse(req["updated_at"]) + HOLD_GUARD <= now:
                    await self._capture(req, "30-day hold guard")
                elif req["state"] == "AUTHORIZED" and clock.parse(req["cart"]["expires_at"]) <= now and not self.mandates.live_for(req["request_id"]):
                    self._transition(req, "EXPIRED", "scheduler")
                elif req["state"] == "QUEUED":
                    await self._requeue(req)
            except Exception as e:
                log.warning("tick %s: %s", req["request_id"], e)

    async def _capture(self, req: dict, why: str) -> None:
        # Re-read under the store lock: the scheduler's copy may be stale, and a veto may have landed since.
        with self.store.lock:
            fresh = self._req(req["request_id"])
            if fresh["state"] != "HELD" or fresh.get("capture_requested") or fresh.get("veto_requested"):
                return
            fresh["capture_requested"] = clock.iso()
            self._save(fresh)
            req = fresh
        self.audit.append("scheduler", "capture.requested", {"why": why}, org_id=req["org_id"], request_id=req["request_id"])
        await self.merchants.capture(req["merchant_id"], req["order_id"])

    async def close_veto_window(self, request_id: str) -> dict[str, Any]:
        """DEMO: end the veto window now."""
        req = self._req(request_id)
        if req["state"] == "HELD":
            req["veto_deadline"] = clock.iso()
            self._save(req)
            await self._capture(req, "demo: window closed early")
        return self.view(self._req(request_id))

    async def _requeue(self, req: dict) -> None:
        sess = self.store.get("sessions", req["session_id"])
        member, org = self.member(req["member_id"]), self.org(req["org_id"])
        pdoc = self.policy_for(member)
        if not pdoc or not sess:
            return
        p = Policy.model_validate(pdoc["document"])
        if p.quiet_hours and self.quiet_hours_enabled:
            from .policy.engine import _in_quiet_hours
            if _in_quiet_hours(clock.now_local(), p.quiet_hours.from_, p.quiet_hours.to):
                return
        ctx = self._eval_context(req, member, org, pdoc)
        d = evaluate(ctx)
        if d.action == "QUEUE":
            return
        await self._apply_decision(req, d, member, org)

    # ================= notifications =================
    def _shop(self, merchant_id: str) -> str:
        reg = self.store.get("registry", merchant_id)
        return (reg or {}).get("name_ka") or merchant_id

    def _items_text(self, req: dict) -> str:
        return ", ".join(f"{i['title_ka']} ×{i['qty']}" for i in req["cart"].get("items", []))

    def _notify(self, member_id: str, title: str, body: str, *, severity: str = "info", data: dict | None = None) -> None:
        import asyncio
        nid = new_id("ntf")
        title, body, data = mask_text(title), mask_text(body), mask(data or {})  # alerts quote spender/seller text
        self.store.put("notifications", nid, {"id": nid, "member_id": member_id, "title": title, "body": body,
                                              "severity": severity, "data": data, "at": clock.iso()})
        try:
            asyncio.get_running_loop().create_task(self.notifier.notify(member_id, title, body, severity=severity, data=data or {}))
        except RuntimeError:
            pass
        self.audit.append("control", "notification.sent", {"to": member_id, "title": title, "severity": severity},
                          org_id=self.store.get("members", member_id)["org_id"] if self.store.get("members", member_id) else None,
                          request_id=(data or {}).get("request_id"))

    def _notify_org(self, req: dict, title: str, body: str, *, severity: str = "info", data: dict | None = None) -> None:
        targets = ap.resolve(["role:approver", "role:owner"], self.members(req["org_id"]), exclude=req["member_id"])
        for t in targets:
            self._notify(t, title, body, severity=severity, data=data or {"kind": "info", "request_id": req["request_id"]})

    def _notify_approval_request(self, req: dict, approver_id: str) -> None:
        why = "; ".join(r["text_ka"] for r in req.get("reasons", []) if r["kind"] in ("limit", "soft", "info"))
        self._notify(approver_id, "საჭიროა თქვენი დადასტურება",
                     f"{self.name(req['member_id'])}: {self._items_text(req)}, {fmt_gel(req['total'])}, {self._shop(req['merchant_id'])}",
                     data={"kind": "approval_request", "request_id": req["request_id"], "actions": ["approve", "reject"],
                           "spender_words": req.get("spender_words"), "agent_reasoning": req.get("justification"), "why": why,
                           "quorum": req.get("quorum"), "deadline": req.get("approval_deadline")})

    # ================= queries =================
    def requests_for(self, org_id: str | None = None, member_id: str | None = None, state: str | None = None) -> list[dict]:
        def match(r):
            if org_id and r["org_id"] != org_id:
                return False
            if state and r["state"] != state:
                return False
            if member_id and not (member_id == r["member_id"] or member_id in r.get("eligible", []) or member_id in r.get("vetoers", [])):
                return False
            return True
        return sorted(self.store.list("requests", match), key=lambda r: r["created_at"], reverse=True)

    def request_detail(self, request_id: str) -> dict[str, Any]:
        req = self._req(request_id)
        return {**self.view(req), "cart": req["cart"], "spender": self.name(req["member_id"]), "member_id": req["member_id"],
                "org_id": req["org_id"], "capture_mode": req.get("capture_mode"), "cart_hash": req["cart_hash"], "mandate_id": req.get("mandate_id"), "spender_words": req.get("spender_words"),
                "justification": req.get("justification"), "reasons": req.get("reasons"), "votes": req.get("votes"),
                "eligible": [{"member_id": e, "name": self.name(e)} for e in req.get("eligible", [])],
                "vetoers": req.get("vetoers", []), "veto_deadline": req.get("veto_deadline"), "history": req.get("history"),
                "approval_url": req.get("approval_url"), "created_at": req["created_at"], "findings": req.get("findings"),
                "alternatives": req.get("alternatives", []), "suggestion": req.get("suggestion"),
                "policy": f"{req.get('policy_id')}@v{req.get('policy_version')}"}

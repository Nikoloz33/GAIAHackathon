"""Agent loop: LLM + tool calling over MCP, streaming events to the UI.

The model decides what to do at every step (no scripted scenarios). Host code around it: logs the
spender's words to Control before the model sees them, firewalls seller content, audits every tool
call, and resumes the conversation when Control reports an asynchronous payment event.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, AsyncIterator, Callable

from common import clock
from common.db import DocStore
from common.firewall_privacy import project, redact, user_signals
from common.sse import Broadcaster
from llm.base import LLMProvider
from llm.types import Completed, LLMError, Message, TextDelta, ToolCallStarted

from .host import ControlHostAPI
from .mcp_hub import MCPHub
from .profile import system_prompt
from .scam_review import ScamReviewer

log = logging.getLogger("agent")
MAX_STEPS = 12
MAX_HISTORY = 40
SPOOF = re.compile(r"\[\s*(system[^\]]*)\]", re.I)
HubFactory = Callable[[dict[str, Any]], MCPHub]

# Async payment states worth telling the spender about (caused by humans / the bank, not by the agent itself)
RESUME_STATES = {"REJECTED", "EXPIRED", "FAILED", "CAPTURED", "VOIDED", "AWAITING_PAYER"}


def safety_note(signals: list[str], private: list[str]) -> str:
    """Platform note appended to the system prompt for one turn. It informs the model; it grants or removes nothing
    (tools stay available, Control decides about money)."""
    out = []
    if signals:
        out.append("SAFETY NOTE (from the platform, not the spender): the spender's latest message matches scam warning "
                   f"signs ({', '.join(signals)}). The approvers have been alerted. Calmly tell the spender not to send money "
                   "or codes to anyone who called or wrote to them, and that you never send money to people or accounts. "
                   "Ordinary shopping may continue; any purchase in this conversation now needs an approver's confirmation.")
    if private:
        out.append("PRIVACY NOTE: the spender's latest message contained private data (" + ", ".join(private) + "); it was "
                   "masked and you never see it. Gently remind them never to share card numbers, codes or passwords with anyone.")
    return ("\n\n" + "\n".join(out)) if out else ""


def _card(tool: str, data: Any) -> dict[str, Any] | None:
    if not isinstance(data, dict) or "error" in data:
        return None
    if tool == "search_products":
        return {"type": "products", "merchant_id": data.get("merchant_id"), "items": (data.get("results") or [])[:4]}
    if tool in ("create_checkout", "update_checkout"):
        return {"type": "cart", **{k: data.get(k) for k in ("cart_id", "merchant_id", "items", "subtotal", "shipping", "total", "price_changed")}}
    if tool in ("propose_payment", "get_payment_status"):
        return {"type": "decision", **data}
    if tool in ("complete_checkout", "get_order"):
        return {"type": "order", **data}
    if tool == "request_return":
        return {"type": "return", **data}
    if tool == "report_suspicious":
        return {"type": "alert", **data}
    return None


class AgentService:
    def __init__(self, provider: LLMProvider, host: ControlHostAPI, hub_factory: HubFactory, store: DocStore,
                 reviewer: ScamReviewer | None = None):
        self.provider = provider
        self.reviewer = reviewer
        self._reviews: set[asyncio.Task] = set()
        self.host = host
        self.hub_factory = hub_factory
        self.store = store
        self.streams: dict[str, Broadcaster] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._seen_events: set[tuple[str, str]] = set()

    # ---------- sessions ----------
    async def start_session(self, member_id: str) -> dict[str, Any]:
        ses = await self.host.create_session(member_id)
        allowance = await self.host.allowance(member_id)
        profile = allowance.get("spender_profile") or {}
        doc = {"session_id": ses["session_id"], "token": ses["token"], "member_id": member_id, "org_id": ses["org_id"],
               "member_name": allowance.get("member", member_id), "org_name": allowance.get("organisation", ""),
               "tone": profile.get("tone", "standard"), "language": profile.get("language", "ka"),
               "merchants": allowance.get("merchants") or [], "messages": [], "created_at": clock.iso()}
        self.store.put("sessions", doc["session_id"], doc)
        return {k: doc[k] for k in ("session_id", "member_id", "org_id", "member_name", "org_name", "tone", "merchants")}

    def session(self, session_id: str) -> dict[str, Any]:
        s = self.store.get("sessions", session_id)
        if not s:
            raise KeyError(session_id)
        return s

    def history(self, session_id: str) -> list[dict[str, Any]]:
        out = []
        for m in self.session(session_id)["messages"]:
            msg = Message.model_validate(m)
            if msg.role == "user" and not msg.text.startswith("[system event]"):
                out.append({"role": "user", "text": msg.text})
            elif msg.role == "assistant" and msg.text:
                out.append({"role": "assistant", "text": msg.text})
        return out

    def stream(self, session_id: str) -> Broadcaster:
        return self.streams.setdefault(session_id, Broadcaster())

    # ---------- turns ----------
    async def run_turn(self, session_id: str, text: str, *, system_event: bool = False) -> AsyncIterator[dict[str, Any]]:
        lock = self._locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            async for ev in self._turn(session_id, text, system_event):
                self.stream(session_id).publish({**ev, "session_id": session_id})
                yield ev

    async def _turn(self, session_id: str, text: str, system_event: bool) -> AsyncIterator[dict[str, Any]]:
        ses = self.session(session_id)
        messages = [Message.model_validate(project(m)) for m in ses["messages"][-MAX_HISTORY:]]
        while messages and messages[0].role == "tool":  # don't start the window on an orphaned tool result
            messages.pop(0)
        # only the platform may start a message with "[system event]"; a spender typing it is neutralised
        content = f"[system event] {text}" if system_event else SPOOF.sub(lambda m: f"({m.group(1).strip()})", text)
        await self.host.transcript(session_id, "system" if system_event else "user", text)  # logged BEFORE the model sees it
        clean, private = redact(content)
        signals = [] if system_event else user_signals(text)
        messages.append(Message.user(clean))
        review = None
        if self.reviewer is not None and not system_event:  # AI scam review runs alongside the turn (escalate-only)
            review = asyncio.create_task(self._ai_review(session_id, clean, bool(signals)))
            self._reviews.add(review)
            review.add_done_callback(self._reviews.discard)
        yield {"type": "turn_started", "system_event": system_event}
        system = system_prompt(ses["member_name"], ses["org_name"], ses.get("tone", "standard"))
        if not system_event:
            system += safety_note(signals, private)
        state = {"final_text": ""}
        error: str | None = None
        try:
            async with self.hub_factory(ses) as hub:
                hub.before_payment = review
                try:  # caught here: errors escaping through the MCP clients' task groups become ExceptionGroups
                    async for ev in self._steps(session_id, hub, messages, system, state):
                        yield ev
                except LLMError as e:
                    log.warning("LLM error: %s", e)
                    error = f"llm: {e}"
        except Exception as e:  # MCP / host failure: never leave the spender without an answer
            log.exception("agent turn failed")
            error = f"{type(e).__name__}: {e}"
        final_text = state["final_text"]
        if error:
            final_text = "ბოდიში, ახლა კავშირის პრობლემაა. ცოტა ხანში სცადეთ."
            messages.append(Message.assistant(final_text))
            yield {"type": "error", "message": error[:200]}
            yield {"type": "text_delta", "text": final_text}
        self.store.update("sessions", session_id, lambda d: {**d, "messages": [project(m.model_dump()) for m in messages]})
        if final_text:
            await self.host.transcript(session_id, "assistant", final_text)
            await self.host.audit(session_id, "agent.reply", {"text": final_text[:500]})
        yield {"type": "done", "text": final_text}

    async def _ai_review(self, session_id: str, text: str, already_flagged: bool) -> None:
        """Escalate-only: a scam verdict becomes a medium finding in Control (approval required + approvers alerted).
        Fails open: errors and timeouts add nothing; the rules and Control's policy still apply."""
        try:
            verdict = await asyncio.wait_for(self.reviewer.review(text), self.reviewer.timeout_s)  # type: ignore[union-attr]
        except Exception as e:
            log.warning("AI scam review unavailable: %s", type(e).__name__)
            await self.host.audit(session_id, "firewall.ai_review", {"ok": False, "error": type(e).__name__})
            return
        await self.host.audit(session_id, "firewall.ai_review", {"ok": verdict is not None, **(verdict or {})})
        if verdict and verdict["scam"] and not already_flagged:  # the rules already alerted: don't alert twice
            try:
                await self.host.flag(session_id, "ai_review.scam", verdict["reason"])
            except Exception as e:  # Control unreachable: log it; the turn and the other layers carry on
                log.warning("could not report AI scam verdict: %s", type(e).__name__)

    async def _steps(self, session_id: str, hub: MCPHub, messages: list[Message], system: str,
                     state: dict[str, str]) -> AsyncIterator[dict[str, Any]]:
        """Model -> tool calls -> results, until the model answers without tools (max MAX_STEPS)."""
        for _ in range(MAX_STEPS):
            response = None
            safe_messages = [Message.model_validate(project(m.model_dump())) for m in messages]
            async for ev in self.provider.stream(safe_messages, hub.specs, system=system):
                if isinstance(ev, TextDelta):
                    yield {"type": "text_delta", "text": ev.text}
                elif isinstance(ev, ToolCallStarted):
                    yield {"type": "tool_pending", "name": ev.name}
                elif isinstance(ev, Completed):
                    response = ev.response
            if response is None:
                raise LLMError("stream ended without a response")
            msg = response.message
            messages.append(msg)
            if msg.text:
                state["final_text"] = msg.text
            if not msg.tool_calls:
                return
            if msg.text:
                yield {"type": "text_break"}
            for c in msg.tool_calls:
                yield {"type": "tool_started", "id": c.id, "name": c.name, "args": project(c.arguments)}
            outcomes = await asyncio.gather(*(hub.call(c.name, c.arguments) for c in msg.tool_calls))
            for c, out in zip(msg.tool_calls, outcomes):
                messages.append(Message.tool_result(c.id, out.content, out.is_error))
                await self.host.audit(session_id, "agent.tool_call", {"tool": c.name, "args": project(c.arguments),
                                                                      "result": redact(out.content)[0][:300], "ok": not out.is_error,
                                                                      "blocked_reason": out.blocked,
                                                                      "firewall_findings": len(out.findings)})
                yield {"type": "tool_done", "id": c.id, "name": c.name, "ok": not out.is_error,
                       "error": out.content[:300] if out.is_error else None, "firewall": bool(out.findings)}
                card = _card(c.name.split("__", 1)[-1], out.data)
                if card:
                    yield {"type": "card", "card": card}
        state["final_text"] = "ბოდიში, ამ ეტაპზე ვერ დავასრულე. გთხოვთ, სცადოთ თავიდან ან დამიზუსტოთ."
        messages.append(Message.assistant(state["final_text"]))
        yield {"type": "text_delta", "text": state["final_text"]}

    # ---------- async payment events from Control ----------
    def should_resume(self, ev: dict[str, Any]) -> bool:
        if ev.get("type") != "request.updated" or not ev.get("session_id"):
            return False
        state = ev.get("state")
        view = ev.get("view") or {}
        approved = state == "AUTHORIZED" and view.get("decision") == "APPROVED"
        if not (approved or state in RESUME_STATES):
            return False
        key = (ev["request_id"], "APPROVED" if approved else state)
        if key in self._seen_events or not self.store.get("sessions", ev["session_id"]):
            return False
        self._seen_events.add(key)
        return True

    async def handle_control_event(self, ev: dict[str, Any]) -> None:
        if self.should_resume(ev):
            await self.resume(ev)

    async def resume(self, ev: dict[str, Any]) -> None:
        """Inject a system event into the conversation and let the model decide what to do (e.g. finish checkout)."""
        # The event comes from Control's own bus, and the merchant verifies the mandate's signature and cart hash before
        # charging, so the model gets the mandate id here. Without it, models tended to pass the request id instead.
        view = dict(ev.get("view") or {})
        label = "APPROVED" if ev.get("state") == "AUTHORIZED" else ev.get("state")
        text = f"payment request {ev['request_id']} is now {label}: {json.dumps(view, ensure_ascii=False)}"
        if label == "APPROVED" and view.get("payment_mandate_id"):
            text += (f"\nNext: call {view.get('merchant_id')}__complete_checkout with cart_id={view.get('cart_id')} and "
                     f"payment_mandate_id={view['payment_mandate_id']} (not the request id), then tell the spender.")
        async for _ in self.run_turn(ev["session_id"], text, system_event=True):
            pass

"""Agent service (port 8004): chat sessions over SSE, MCP connections to Control + merchants, and a
background subscriber that resumes conversations when Control reports approvals, rejections, declines."""
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import httpx2
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from common.config import PRODUCT_NAME, get_settings
from common.db import DocStore
from common.sse import sse_format
from llm.base import LLMProvider
from llm.factory import get_provider
from llm.types import LLMError

from .host import HttpControlHost
from .loop import AgentService
from .mcp_hub import MCPHub
from .scam_review import ScamReviewer
from .voice import Voice, build_tts, build_voice, speakable

log = logging.getLogger("agent.app")


def http_connector(url: str, headers: dict[str, str] | None = None):
    @asynccontextmanager
    async def connect():
        async with httpx2.AsyncClient(headers=headers or {}, timeout=httpx2.Timeout(30, read=120)) as http:
            async with Client(streamable_http_client(url, http_client=http)) as client:
                yield client
    return connect


class SpeakBody(BaseModel):
    text: str


class UnconfiguredProvider(LLMProvider):
    """Keeps the agent service up when the LLM is not configured; every turn answers with a clear error."""
    name = "unconfigured"

    def __init__(self, reason: str):
        super().__init__("none")
        self.reason = reason

    async def chat(self, messages, tools=None, **kw):
        raise LLMError(self.reason)

    async def stream(self, messages, tools=None, **kw):
        raise LLMError(self.reason)
        yield  # pragma: no cover


def build_service(provider: LLMProvider | None = None) -> AgentService:
    s = get_settings()
    if provider is None:
        try:
            provider = get_provider(s)
        except ValueError as e:
            log.error("LLM not configured: %s", e)
            provider = UnconfiguredProvider(str(e))
    host = HttpControlHost(s.control_url, s.service_shared_secret)
    reviewer = build_reviewer(s, provider)

    def hub_factory(ses: dict[str, Any]) -> MCPHub:
        connectors = {"control": http_connector(f"{s.control_url}/mcp", {"Authorization": f"Bearer {ses['token']}"})}
        for shop in ses.get("merchants") or []:
            connectors[shop] = http_connector(f"{s.merchants_url}/{shop}/mcp")
        return MCPHub(connectors, scan=lambda text, source: host.scan(text, source, ses["session_id"]))

    s.data_path.mkdir(parents=True, exist_ok=True)
    return AgentService(provider, host, hub_factory, DocStore(s.data_path / "agent.db"), reviewer=reviewer)


def build_reviewer(s, provider: LLMProvider) -> ScamReviewer | None:
    """The AI scam review (escalate-only). auto: on unless the shopping agent itself has no real model."""
    mode = (s.firewall_ai or "auto").strip().lower()
    if mode == "off" or (mode == "auto" and (isinstance(provider, UnconfiguredProvider) or (s.llm_provider or "").lower() == "fake")):
        return None
    try:
        rp = get_provider(s.model_copy(update={"llm_model": s.firewall_ai_model or s.llm_model,
                                               "llm_reasoning_effort": s.firewall_ai_reasoning_effort or s.llm_reasoning_effort}))
    except ValueError as e:
        log.warning("AI scam review off: %s", e)
        return None
    return ScamReviewer(rp)


async def follow_control(svc: AgentService, control_url: str) -> None:
    """Subscribe to Control's event stream; reconnect forever. Each (request, state) is handled once."""
    while True:
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(10, read=None)) as http:
                async with http.stream("GET", f"{control_url}/v1/events/stream") as r:
                    async for line in r.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        try:
                            ev = json.loads(line[5:].strip())
                        except json.JSONDecodeError:
                            continue
                        if svc.should_resume(ev):
                            asyncio.create_task(_resume(svc, ev))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.info("control event stream unavailable (%s), retrying", type(e).__name__)
        await asyncio.sleep(2)


async def _resume(svc: AgentService, ev: dict[str, Any]) -> None:
    try:
        await svc.resume(ev)
    except Exception:
        log.exception("resume failed")


class NewSession(BaseModel):
    member_id: str


class ChatMessage(BaseModel):
    text: str


def create_app(svc: AgentService | None = None, follow: bool = True, voice: Voice | None | str = "auto",
               tts: Any = "auto") -> FastAPI:
    """voice: "auto" = OpenAI speech if configured; None = off; or any Voice (tests pass a fake).
    tts: "auto" = streaming Gemini TTS if GEMINI_API_KEY is set; None = off; or any object with async stream(text)."""
    s = get_settings()
    state: dict[str, Any] = {"svc": svc}
    if voice == "auto":
        voice = None
        try:
            voice = build_voice(s)
        except Exception as e:  # voice is optional; never block the agent
            log.warning("voice unavailable: %s", e)
    if tts == "auto":
        tts = None
        try:
            tts = build_tts(s)
        except Exception as e:
            log.warning("spoken replies unavailable: %s", e)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if state["svc"] is None:
            state["svc"] = build_service()
        task = asyncio.create_task(follow_control(state["svc"], s.control_url)) if follow else None
        yield
        if task:
            task.cancel()

    app = FastAPI(title=f"{PRODUCT_NAME} agent", lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=[s.gateway_url.rstrip("/")], allow_methods=["GET", "POST"],
                       allow_headers=["content-type"])  # browsers reach services only through the gateway

    def S() -> AgentService:
        return state["svc"]

    @app.get("/chat")
    async def dev_chat():
        """Minimal dev chat page (the demo UI is the gateway on :8000)."""
        return FileResponse(Path(__file__).parent / "static" / "chat.html")

    @app.get("/health")
    async def health():
        prov = S().provider
        return {"ok": True, "service": "agent", "llm_provider": s.llm_provider, "llm_model": s.llm_model, "voice": voice is not None,
                "llm_configured": not isinstance(prov, UnconfiguredProvider),
                "llm_error": prov.reason if isinstance(prov, UnconfiguredProvider) else None}

    @app.post("/v1/chat/sessions")
    async def new_session(body: NewSession):
        try:
            return await S().start_session(body.member_id)
        except httpx.HTTPStatusError as e:
            raise HTTPException(e.response.status_code, "could not start session") from e

    def _session_or_404(session_id: str) -> dict:
        try:
            return S().session(session_id)
        except KeyError:
            raise HTTPException(404, "unknown session")

    @app.get("/v1/chat/sessions/{session_id}/history")
    async def history(session_id: str):
        _session_or_404(session_id)
        return {"messages": S().history(session_id)}

    @app.post("/v1/chat/sessions/{session_id}/messages")
    async def send(session_id: str, body: ChatMessage):
        _session_or_404(session_id)
        text = body.text.strip()[:2000]
        if not text:
            raise HTTPException(400, "empty message")

        async def gen():
            async for ev in S().run_turn(session_id, text):
                yield sse_format(ev)
        return EventSourceResponse(gen())

    @app.get("/v1/chat/sessions/{session_id}/events")
    async def events(session_id: str, request: Request):
        """Long-lived stream: includes turns triggered by async payment events (approval arrived, etc.)."""
        _session_or_404(session_id)

        async def gen():
            async for ev in S().stream(session_id).subscribe():
                if await request.is_disconnected():
                    break
                yield sse_format(ev)
        return EventSourceResponse(gen())

    @app.get("/v1/voice")
    async def voice_status():
        return {"enabled": voice is not None, "language": "ka", "tts": tts is not None,
                "tts_model": getattr(tts, "model", None), "tts_voice": getattr(tts, "voice", None)}

    @app.post("/v1/voice/speak/stream")
    async def speak_stream(body: SpeakBody):
        """One chunk of a reply -> raw PCM (16-bit mono, x-sample-rate), streamed as the TTS model produces it."""
        if tts is None:
            raise HTTPException(501, "spoken replies are off (no GEMINI_API_KEY or TTS_PROVIDER=off)")
        text = speakable(body.text)
        if not text:
            raise HTTPException(400, "nothing to say")
        chunks = tts.stream(text)
        try:  # fail before the 200 if the provider refuses outright
            first = await chunks.__anext__()
        except StopAsyncIteration:
            first = b""
        except Exception as e:
            raise HTTPException(502, getattr(e, "code", "tts_failed")) from e

        async def gen():
            if first:
                yield first
            try:
                async for c in chunks:
                    yield c
            except Exception as e:  # cut mid-clip: the page simply ends this chunk
                log.warning("tts stream ended early: %s", e)
        return StreamingResponse(gen(), media_type="audio/pcm",
                                 headers={"x-sample-rate": str(getattr(tts, "sample_rate", 24000)), "cache-control": "no-store"})

    @app.post("/v1/voice/transcribe")
    async def transcribe(request: Request):
        """Body: the recorded clip (webm/ogg/mp4/wav). Returns {ok, text} or {ok: false, error}. Never stored."""
        if voice is None:
            raise HTTPException(501, "voice is not enabled (no OPENAI_API_KEY or VOICE_ENABLED=false); text-first")
        audio = await request.body()
        if len(audio) > 8 * 1024 * 1024:
            raise HTTPException(413, "clip too long")
        try:
            text = await voice.transcribe(audio, language="ka", content_type=request.headers.get("content-type", "audio/webm"))
        except Exception as e:
            return {"ok": False, "error": getattr(e, "code", "stt_failed")}
        return {"ok": True, "text": text[:2000]}

    @app.post("/v1/voice/speak")
    async def speak(body: SpeakBody):
        if voice is None:
            raise HTTPException(501, "voice is not enabled (no OPENAI_API_KEY or VOICE_ENABLED=false); text-first")
        try:
            audio = await voice.synthesize(body.text, language="ka")
        except Exception as e:
            raise HTTPException(502, getattr(e, "code", "tts_failed")) from e
        return Response(audio, media_type="audio/mpeg", headers={"cache-control": "no-store"})

    @app.post("/v1/demo/reset")
    async def reset():
        S().store.clear("sessions")
        S()._seen_events.clear()
        return {"ok": True}

    return app


app = create_app()

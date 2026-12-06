"""Agent host -> Control calls that are NOT LLM tools (sessions, transcript logging, firewall scans, audit).

The LLM never sees these; they run in deterministic host code around the model.
"""
from __future__ import annotations

from typing import Any, Protocol

import httpx

from common.service_auth import json_body, sign_headers


class ControlHostAPI(Protocol):
    async def create_session(self, member_id: str) -> dict[str, Any]: ...
    async def allowance(self, member_id: str) -> dict[str, Any]: ...
    async def transcript(self, session_id: str, role: str, text: str) -> None: ...
    async def scan(self, text: str, source: str, session_id: str) -> dict[str, Any]: ...
    async def audit(self, session_id: str, type: str, payload: dict[str, Any]) -> None: ...
    async def flag(self, session_id: str, rule_id: str, excerpt: str) -> None: ...


class HttpControlHost:
    def __init__(self, base: str, secret: str, http: httpx.AsyncClient | None = None):
        self.base = base.rstrip("/")
        self.secret = secret
        self.http = http or httpx.AsyncClient(timeout=10)

    async def _post(self, path: str, obj: dict[str, Any]) -> dict[str, Any]:
        body = json_body(obj)
        r = await self.http.post(f"{self.base}{path}", content=body,
                                 headers={**sign_headers(self.secret, "agent", body), "content-type": "application/json"})
        r.raise_for_status()
        return r.json()

    async def create_session(self, member_id: str) -> dict[str, Any]:
        return await self._post("/v1/sessions", {"member_id": member_id})

    async def allowance(self, member_id: str) -> dict[str, Any]:
        r = await self.http.get(f"{self.base}/v1/members/{member_id}/allowance")
        r.raise_for_status()
        return r.json()

    async def transcript(self, session_id: str, role: str, text: str) -> None:
        await self._post(f"/v1/sessions/{session_id}/transcript", {"role": role, "text": text})

    async def scan(self, text: str, source: str, session_id: str) -> dict[str, Any]:
        return await self._post("/v1/firewall/scan", {"text": text, "source": source, "session_id": session_id})

    async def flag(self, session_id: str, rule_id: str, excerpt: str) -> None:
        await self._post("/v1/firewall/flag", {"session_id": session_id, "rule_id": rule_id, "excerpt": excerpt})

    async def audit(self, session_id: str, type: str, payload: dict[str, Any]) -> None:
        try:
            await self._post("/v1/agent/audit", {"session_id": session_id, "type": type, "payload": payload})
        except Exception:
            pass

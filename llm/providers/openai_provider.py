"""OpenAI adapter (Chat Completions + tools + streaming). The ONLY module that imports `openai`.

Also works with OpenAI-compatible endpoints via LLM_BASE_URL.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator, Iterator

import openai
from openai import AsyncOpenAI

from ..base import LLMProvider
from ..types import (
    ChatResponse,
    Completed,
    LLMError,
    Message,
    StopReason,
    StreamEvent,
    TextDelta,
    TextPart,
    ToolCallArgsDelta,
    ToolCallDone,
    ToolCallPart,
    ToolCallStarted,
    ToolResultPart,
    ToolSpec,
    Usage,
)

_FINISH: dict[str | None, StopReason] = {
    "stop": "end",
    "tool_calls": "tool_calls",
    "function_call": "tool_calls",
    "length": "max_tokens",
    "content_filter": "error",
    None: "end",
}


def to_openai_messages(messages: list[Message], system: str | None = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if system:
        out.append({"role": "system", "content": system})
    for m in messages:
        if m.role == "system":
            out.append({"role": "system", "content": m.text})
        elif m.role == "user":
            out.append({"role": "user", "content": m.text})
        elif m.role == "assistant":
            msg: dict[str, Any] = {"role": "assistant", "content": m.text or None}
            if m.tool_calls:
                msg["tool_calls"] = [
                    {"id": c.id, "type": "function",
                     "function": {"name": c.name, "arguments": json.dumps(c.arguments, ensure_ascii=False)}}
                    for c in m.tool_calls
                ]
            out.append(msg)
        elif m.role == "tool":
            for p in m.parts:
                if isinstance(p, ToolResultPart):
                    content = p.content if not p.is_error else f"ERROR: {p.content}"
                    out.append({"role": "tool", "tool_call_id": p.tool_call_id, "content": content})
    return out


def to_openai_tools(tools: list[ToolSpec] | None) -> list[dict[str, Any]]:
    return [
        {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
        for t in (tools or [])
    ]


def _parse_args(raw: str) -> dict[str, Any]:
    if not raw.strip():
        return {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {"value": val}
    except json.JSONDecodeError:
        return {"__invalid_json__": raw}


class OpenAIStreamAssembler:
    """Turns ChatCompletionChunk objects into neutral StreamEvents and a final ChatResponse."""

    def __init__(self) -> None:
        self.text: list[str] = []
        self.calls: dict[int, dict[str, Any]] = {}
        self.finish_reason: str | None = None
        self.usage = Usage()

    def feed(self, chunk: Any) -> Iterator[StreamEvent]:
        if getattr(chunk, "usage", None):
            self.usage = Usage(input_tokens=chunk.usage.prompt_tokens or 0, output_tokens=chunk.usage.completion_tokens or 0)
        for choice in chunk.choices or []:
            d = choice.delta
            if d is not None and d.content:
                self.text.append(d.content)
                yield TextDelta(text=d.content)
            for tc in (d.tool_calls or []) if d is not None else []:
                slot = self.calls.get(tc.index)
                if slot is None:
                    slot = self.calls[tc.index] = {"id": tc.id or f"call_{tc.index}", "name": "", "args": ""}
                if tc.function is not None and tc.function.name:
                    slot["name"] += tc.function.name
                    if not slot.get("started"):
                        slot["started"] = True
                        yield ToolCallStarted(id=slot["id"], name=slot["name"])
                if tc.function is not None and tc.function.arguments:
                    slot["args"] += tc.function.arguments
                    yield ToolCallArgsDelta(id=slot["id"], delta=tc.function.arguments)
            if choice.finish_reason:
                self.finish_reason = choice.finish_reason

    def finish(self) -> Iterator[StreamEvent]:
        calls = []
        for idx in sorted(self.calls):
            s = self.calls[idx]
            call = ToolCallPart(id=s["id"], name=s["name"], arguments=_parse_args(s["args"]))
            calls.append(call)
            yield ToolCallDone(call=call)
        msg = Message.assistant("".join(self.text), tool_calls=calls)
        reason = _FINISH.get(self.finish_reason, "end")
        if calls and reason == "end":
            reason = "tool_calls"
        yield Completed(response=ChatResponse(message=msg, stop_reason=reason, usage=self.usage))


class OpenAIProvider(LLMProvider):
    name = "openai"

    def __init__(self, model: str, *, api_key: str, base_url: str | None = None, temperature: float = 0.3,
                 max_tokens: int = 1500, max_retries: int = 3):
        super().__init__(model, temperature=temperature, max_tokens=max_tokens)
        self.client = AsyncOpenAI(api_key=api_key, base_url=base_url or None, max_retries=max_retries, timeout=60)

    def _kwargs(self, messages, tools, system, max_tokens, temperature) -> dict[str, Any]:
        kw: dict[str, Any] = {
            "model": self.model,
            "messages": to_openai_messages(messages, system),
            "max_completion_tokens": max_tokens or self.max_tokens,
        }
        t = temperature if temperature is not None else self.temperature
        if t is not None:
            kw["temperature"] = t
        if tools:
            kw["tools"] = to_openai_tools(tools)
            kw["parallel_tool_calls"] = True
        return kw

    async def _create(self, **kw):
        try:
            return await self.client.chat.completions.create(**kw)
        except openai.BadRequestError as e:
            # Some models reject `temperature`; retry once without it.
            if "temperature" in str(e) and "temperature" in kw:
                kw.pop("temperature")
                return await self.client.chat.completions.create(**kw)
            raise LLMError(str(e)) from e
        except openai.OpenAIError as e:
            raise LLMError(str(e)) from e

    async def chat(self, messages, tools=None, *, system=None, max_tokens=None, temperature=None) -> ChatResponse:
        resp = await self._create(**self._kwargs(messages, tools, system, max_tokens, temperature))
        choice = resp.choices[0]
        calls = [
            ToolCallPart(id=tc.id, name=tc.function.name, arguments=_parse_args(tc.function.arguments or ""))
            for tc in (choice.message.tool_calls or [])
            if getattr(tc, "function", None) is not None
        ]
        msg = Message.assistant(choice.message.content or "", tool_calls=calls)
        reason = _FINISH.get(choice.finish_reason, "end")
        usage = Usage(input_tokens=resp.usage.prompt_tokens, output_tokens=resp.usage.completion_tokens) if resp.usage else Usage()
        return ChatResponse(message=msg, stop_reason=reason, usage=usage)

    async def stream(self, messages, tools=None, *, system=None, max_tokens=None, temperature=None) -> AsyncIterator[StreamEvent]:
        kw = self._kwargs(messages, tools, system, max_tokens, temperature)
        kw["stream"] = True
        kw["stream_options"] = {"include_usage": True}
        stream = await self._create(**kw)
        asm = OpenAIStreamAssembler()
        try:
            async for chunk in stream:
                for ev in asm.feed(chunk):
                    yield ev
        except (openai.OpenAIError, asyncio.TimeoutError) as e:
            raise LLMError(str(e)) from e
        for ev in asm.finish():
            yield ev

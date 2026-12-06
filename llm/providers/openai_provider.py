"""OpenAI adapter: tools + streaming over Chat Completions or the Responses API. The ONLY module that imports
`openai`.

LLM_API=auto (default) starts on Chat Completions, which OpenAI-compatible endpoints (LLM_BASE_URL) also speak,
and switches to the Responses API for the rest of the process if the model refuses tools there (some reasoning
models only take function tools on /v1/responses). LLM_API=chat|responses pins one.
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



# ---------------- Responses API ----------------
def to_responses_input(messages: list[Message]) -> list[dict[str, Any]]:
    """Neutral messages -> Responses API input items. Tool calls and results are their own items, linked by call_id."""
    out: list[dict[str, Any]] = []
    for m in messages:
        if m.role in ("system", "user"):
            out.append({"role": m.role, "content": m.text})
        elif m.role == "assistant":
            if m.text:
                out.append({"role": "assistant", "content": m.text})
            for c in m.tool_calls:
                out.append({"type": "function_call", "call_id": c.id, "name": c.name,
                            "arguments": json.dumps(c.arguments, ensure_ascii=False)})
        elif m.role == "tool":
            for p in m.parts:
                if isinstance(p, ToolResultPart):
                    out.append({"type": "function_call_output", "call_id": p.tool_call_id,
                                "output": p.content if not p.is_error else f"ERROR: {p.content}"})
    return out


def to_responses_tools(tools: list[ToolSpec] | None) -> list[dict[str, Any]]:
    return [{"type": "function", "name": t.name, "description": t.description, "parameters": t.parameters,
             "strict": False} for t in (tools or [])]


def _responses_stop(resp: Any, has_calls: bool) -> StopReason:
    if has_calls:
        return "tool_calls"
    status = getattr(resp, "status", None)
    if status == "incomplete":
        reason = getattr(getattr(resp, "incomplete_details", None), "reason", None)
        return "max_tokens" if reason == "max_output_tokens" else "error"
    return "error" if status == "failed" else "end"


def _responses_usage(resp: Any) -> Usage:
    u = getattr(resp, "usage", None)
    return Usage(input_tokens=getattr(u, "input_tokens", 0) or 0, output_tokens=getattr(u, "output_tokens", 0) or 0) if u else Usage()


def from_responses(resp: Any) -> ChatResponse:
    text, calls = [], []
    for item in getattr(resp, "output", None) or []:
        if item.type == "message":
            text += [c.text for c in item.content or [] if getattr(c, "type", "") == "output_text"]
        elif item.type == "function_call":
            calls.append(ToolCallPart(id=item.call_id, name=item.name, arguments=_parse_args(item.arguments or "")))
    msg = Message.assistant("".join(text), tool_calls=calls)
    return ChatResponse(message=msg, stop_reason=_responses_stop(resp, bool(calls)), usage=_responses_usage(resp))


class ResponsesStreamAssembler:
    """Turns Responses API stream events into neutral StreamEvents and a final ChatResponse."""

    def __init__(self) -> None:
        self.text: list[str] = []
        self.calls: dict[int, dict[str, Any]] = {}  # output_index -> call slot
        self.final: Any = None

    def feed(self, ev: Any) -> Iterator[StreamEvent]:
        t = getattr(ev, "type", "")
        if t == "response.output_text.delta" and ev.delta:
            self.text.append(ev.delta)
            yield TextDelta(text=ev.delta)
        elif t == "response.output_item.added" and getattr(ev.item, "type", "") == "function_call":
            slot = self.calls[ev.output_index] = {"id": ev.item.call_id, "name": ev.item.name, "args": ""}
            yield ToolCallStarted(id=slot["id"], name=slot["name"])
        elif t == "response.function_call_arguments.delta" and ev.output_index in self.calls:
            slot = self.calls[ev.output_index]
            slot["args"] += ev.delta
            yield ToolCallArgsDelta(id=slot["id"], delta=ev.delta)
        elif t == "response.output_item.done" and getattr(ev.item, "type", "") == "function_call":
            slot = self.calls.setdefault(ev.output_index, {"id": ev.item.call_id, "name": ev.item.name, "args": ""})
            slot["args"] = ev.item.arguments or slot["args"]  # the complete arguments
        elif t in ("response.completed", "response.incomplete"):
            self.final = ev.response
        elif t in ("response.failed", "error"):
            err = getattr(getattr(ev, "response", None), "error", None) or ev
            raise LLMError(f"OpenAI stream failed: {getattr(err, 'message', None) or err}")

    def finish(self) -> Iterator[StreamEvent]:
        calls = []
        for idx in sorted(self.calls):
            s = self.calls[idx]
            call = ToolCallPart(id=s["id"], name=s["name"], arguments=_parse_args(s["args"]))
            calls.append(call)
            yield ToolCallDone(call=call)
        msg = Message.assistant("".join(self.text), tool_calls=calls)
        yield Completed(response=ChatResponse(message=msg, stop_reason=_responses_stop(self.final, bool(calls)),
                                              usage=_responses_usage(self.final)))


def _wants_responses_api(err: str) -> bool:
    """The 400s a model gives when it only takes function tools on /v1/responses."""
    return "/v1/responses" in err or ("reasoning_effort" in err and "tool" in err.lower())


class OpenAIProvider(LLMProvider):
    name = "openai"

    def __init__(self, model: str, *, api_key: str, base_url: str | None = None, temperature: float = 0.3,
                 max_tokens: int = 1500, max_retries: int = 3, reasoning_effort: str | None = None,
                 api: str = "auto"):
        super().__init__(model, temperature=temperature, max_tokens=max_tokens)
        self.client = AsyncOpenAI(api_key=api_key, base_url=base_url or None, max_retries=max_retries, timeout=90)
        self.reasoning_effort = reasoning_effort or None  # None = the model's default
        api = (api or "auto").strip().lower()
        if api not in ("auto", "chat", "responses"):
            raise ValueError(f"LLM_API must be auto | chat | responses, not '{api}'")
        self.auto_api = api == "auto"
        self.api = "chat" if api == "auto" else api  # what auto mode learns is kept for the process
        self._drop_temperature = False

    # ---------------- request building ----------------
    def _temperature(self, temperature: float | None) -> float | None:
        t = temperature if temperature is not None else self.temperature
        return None if self._drop_temperature else t

    def _kwargs(self, messages, tools, system, max_tokens, temperature, stream=False) -> dict[str, Any]:
        """Chat Completions request."""
        kw: dict[str, Any] = {"model": self.model, "messages": to_openai_messages(messages, system),
                              "max_completion_tokens": max_tokens or self.max_tokens}
        if (t := self._temperature(temperature)) is not None:
            kw["temperature"] = t
        if self.reasoning_effort:
            kw["reasoning_effort"] = self.reasoning_effort
        if tools:
            kw["tools"] = to_openai_tools(tools)
            kw["parallel_tool_calls"] = True
        if stream:
            kw["stream"] = True
            kw["stream_options"] = {"include_usage": True}
        return kw

    def _responses_kwargs(self, messages, tools, system, max_tokens, temperature, stream=False) -> dict[str, Any]:
        """Responses API request. store=False: we keep the conversation ourselves and resend it each turn."""
        kw: dict[str, Any] = {"model": self.model, "input": to_responses_input(messages), "store": False,
                              "max_output_tokens": max_tokens or self.max_tokens}
        if system:
            kw["instructions"] = system
        if (t := self._temperature(temperature)) is not None:
            kw["temperature"] = t
        if self.reasoning_effort:
            kw["reasoning"] = {"effort": self.reasoning_effort}
        if tools:
            kw["tools"] = to_responses_tools(tools)
            kw["parallel_tool_calls"] = True
        if stream:
            kw["stream"] = True
        return kw

    async def _request(self, messages, tools, system, max_tokens, temperature, *, stream: bool):
        """One request -> (api used, response). Adapts to what the model refuses (Chat Completions -> Responses API,
        no temperature) and remembers it, so later turns don't pay for the same failed round trip. The API is tracked
        per request: concurrent first requests must each retry on the Responses API, not fail because another one
        already switched the shared setting (and each response is parsed with the API that produced it)."""
        api = self.api
        for _ in range(3):
            build = self._responses_kwargs if api == "responses" else self._kwargs
            kw = build(messages, tools, system, max_tokens, temperature, stream)
            try:
                if api == "responses":
                    return api, await self.client.responses.create(**kw)
                return api, await self.client.chat.completions.create(**kw)
            except openai.BadRequestError as e:
                err = str(e)
                if self.auto_api and api == "chat" and tools and _wants_responses_api(err):
                    api = self.api = "responses"
                    continue
                if "temperature" in err and "temperature" in kw:  # some models reject `temperature`
                    self._drop_temperature = True
                    continue
                raise LLMError(err) from e
            except openai.OpenAIError as e:
                raise LLMError(str(e)) from e
        raise LLMError("the model kept rejecting the request after adapting it")

    # ---------------- interface ----------------
    async def chat(self, messages, tools=None, *, system=None, max_tokens=None, temperature=None) -> ChatResponse:
        api, resp = await self._request(messages, tools, system, max_tokens, temperature, stream=False)
        if api == "responses":
            return from_responses(resp)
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
        api, stream = await self._request(messages, tools, system, max_tokens, temperature, stream=True)
        asm = ResponsesStreamAssembler() if api == "responses" else OpenAIStreamAssembler()
        try:
            async for chunk in stream:
                for ev in asm.feed(chunk):
                    yield ev
        except (openai.OpenAIError, asyncio.TimeoutError) as e:
            raise LLMError(str(e)) from e
        for ev in asm.finish():
            yield ev

"""Anthropic adapter: STUB with the same interface.

Message/tool conversion to the Messages API shape is implemented and tested; the network
call is not. To finish it: `pip install anthropic`, create `anthropic.AsyncAnthropic`, call
`messages.create(model, system, messages, tools, max_tokens)` / `messages.stream(...)`, and map
`tool_use` blocks -> ToolCallPart, `stop_reason` "tool_use" -> "tool_calls".
"""
from __future__ import annotations

from typing import Any, AsyncIterator

from ..base import LLMProvider
from ..types import ChatResponse, Message, StreamEvent, TextPart, ToolCallPart, ToolResultPart, ToolSpec

_NOT_IMPL = "Anthropic adapter: network call not yet implemented (conversion is ready; see module docstring)"


def to_anthropic_tools(tools: list[ToolSpec] | None) -> list[dict[str, Any]]:
    return [{"name": t.name, "description": t.description, "input_schema": t.parameters} for t in (tools or [])]


def to_anthropic_messages(messages: list[Message], system: str | None = None) -> tuple[str | None, list[dict[str, Any]]]:
    systems = [system] if system else []
    out: list[dict[str, Any]] = []

    def push(role: str, blocks: list[dict[str, Any]]) -> None:
        # Anthropic requires alternating roles; merge consecutive same-role messages.
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": blocks})

    for m in messages:
        if m.role == "system":
            systems.append(m.text)
            continue
        blocks: list[dict[str, Any]] = []
        for p in m.parts:
            if isinstance(p, TextPart) and p.text:
                blocks.append({"type": "text", "text": p.text})
            elif isinstance(p, ToolCallPart):
                blocks.append({"type": "tool_use", "id": p.id, "name": p.name, "input": p.arguments})
            elif isinstance(p, ToolResultPart):
                blocks.append({"type": "tool_result", "tool_use_id": p.tool_call_id, "content": p.content, "is_error": p.is_error})
        role = "assistant" if m.role == "assistant" else "user"  # tool results travel as user turns
        push(role, blocks)
    return ("\n\n".join(systems) or None), out


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, model: str, *, api_key: str, temperature: float = 0.3, max_tokens: int = 1500):
        super().__init__(model, temperature=temperature, max_tokens=max_tokens)
        self.api_key = api_key

    async def chat(self, messages, tools=None, *, system=None, max_tokens=None, temperature=None) -> ChatResponse:
        raise NotImplementedError(_NOT_IMPL)

    async def stream(self, messages, tools=None, *, system=None, max_tokens=None, temperature=None) -> AsyncIterator[StreamEvent]:
        raise NotImplementedError(_NOT_IMPL)
        yield  # pragma: no cover  (makes this an async generator)

"""Scripted provider for tests and offline runs. Not a scenario script inside the agent:
the test decides what the 'model' says; the agent loop around it is the real code."""
from __future__ import annotations

from typing import Any, AsyncIterator, Callable

from ..base import LLMProvider
from ..types import ChatResponse, Completed, Message, StreamEvent, TextDelta, ToolCallDone, ToolCallStarted, ToolSpec

ScriptFn = Callable[[list[Message], list[ToolSpec] | None], Message]


class FakeProvider(LLMProvider):
    name = "fake"

    def __init__(self, script: list[Message] | ScriptFn | None = None, model: str = "fake-model", **kw: Any):
        super().__init__(model, **kw)
        self.script = script if script is not None else []
        self.calls: list[dict[str, Any]] = []

    def _next(self, messages: list[Message], tools: list[ToolSpec] | None) -> Message:
        self.calls.append({"messages": list(messages), "tools": tools})
        if callable(self.script):
            return self.script(messages, tools)
        if not self.script:
            return Message.assistant("(fake provider: script exhausted)")
        return self.script.pop(0)

    async def chat(self, messages, tools=None, *, system=None, max_tokens=None, temperature=None) -> ChatResponse:
        msg = self._next(messages, tools)
        return ChatResponse(message=msg, stop_reason="tool_calls" if msg.tool_calls else "end")

    async def stream(self, messages, tools=None, *, system=None, max_tokens=None, temperature=None) -> AsyncIterator[StreamEvent]:
        resp = await self.chat(messages, tools, system=system)
        if resp.message.text:
            yield TextDelta(text=resp.message.text)
        for c in resp.message.tool_calls:
            yield ToolCallStarted(id=c.id, name=c.name)
            yield ToolCallDone(call=c)
        yield Completed(response=resp)

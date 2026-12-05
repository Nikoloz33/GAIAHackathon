"""Provider-neutral LLM types. Agent code only ever sees these."""
from __future__ import annotations

from typing import Any, Literal, Union

from pydantic import BaseModel, Field

Role = Literal["system", "user", "assistant", "tool"]


class TextPart(BaseModel):
    type: Literal["text"] = "text"
    text: str


class ToolCallPart(BaseModel):
    type: Literal["tool_call"] = "tool_call"
    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class ToolResultPart(BaseModel):
    type: Literal["tool_result"] = "tool_result"
    tool_call_id: str
    content: str
    is_error: bool = False


Part = Union[TextPart, ToolCallPart, ToolResultPart]


class Message(BaseModel):
    role: Role
    parts: list[Part] = Field(default_factory=list)

    @classmethod
    def user(cls, text: str) -> "Message":
        return cls(role="user", parts=[TextPart(text=text)])

    @classmethod
    def system(cls, text: str) -> "Message":
        return cls(role="system", parts=[TextPart(text=text)])

    @classmethod
    def assistant(cls, text: str = "", tool_calls: list[ToolCallPart] | None = None) -> "Message":
        parts: list[Part] = [TextPart(text=text)] if text else []
        parts.extend(tool_calls or [])
        return cls(role="assistant", parts=parts)

    @classmethod
    def tool_result(cls, tool_call_id: str, content: str, is_error: bool = False) -> "Message":
        return cls(role="tool", parts=[ToolResultPart(tool_call_id=tool_call_id, content=content, is_error=is_error)])

    @property
    def text(self) -> str:
        return "".join(p.text for p in self.parts if isinstance(p, TextPart))

    @property
    def tool_calls(self) -> list[ToolCallPart]:
        return [p for p in self.parts if isinstance(p, ToolCallPart)]


class ToolSpec(BaseModel):
    """Tool definition written once, converted per provider by the adapter."""

    name: str
    description: str = ""
    parameters: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})


StopReason = Literal["end", "tool_calls", "max_tokens", "error"]


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0


class ChatResponse(BaseModel):
    message: Message
    stop_reason: StopReason
    usage: Usage = Field(default_factory=Usage)


# ---- streaming events ----
class TextDelta(BaseModel):
    type: Literal["text_delta"] = "text_delta"
    text: str


class ToolCallStarted(BaseModel):
    type: Literal["tool_call_started"] = "tool_call_started"
    id: str
    name: str


class ToolCallArgsDelta(BaseModel):
    type: Literal["tool_call_args_delta"] = "tool_call_args_delta"
    id: str
    delta: str


class ToolCallDone(BaseModel):
    type: Literal["tool_call_done"] = "tool_call_done"
    call: ToolCallPart


class Completed(BaseModel):
    type: Literal["completed"] = "completed"
    response: ChatResponse


StreamEvent = Union[TextDelta, ToolCallStarted, ToolCallArgsDelta, ToolCallDone, Completed]


class LLMError(Exception):
    """Raised by adapters for provider failures after retries."""

"""The one interface every provider adapter implements."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import AsyncIterator

from .types import ChatResponse, Message, StreamEvent, ToolSpec


class LLMProvider(ABC):
    name: str = "base"

    def __init__(self, model: str, *, temperature: float = 0.3, max_tokens: int = 1500):
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens

    @abstractmethod
    async def chat(
        self,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        *,
        system: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> ChatResponse:
        """One non-streaming completion. May return tool calls."""

    @abstractmethod
    def stream(
        self,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        *,
        system: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> AsyncIterator[StreamEvent]:
        """Streaming completion. Always ends with a `Completed` event."""

"""Smoke-test the configured LLM provider: one streamed reply with a tool call.

    uv run python -m scripts.llm_smoke
"""
from __future__ import annotations

import asyncio
import sys

from llm import Message, ToolSpec, get_provider
from llm.types import Completed, TextDelta, ToolCallDone

TOOL = ToolSpec(
    name="shop__search_products",
    description="Search the shop catalog. Returns products.",
    parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
)


async def main() -> int:
    p = get_provider()
    print(f"provider={p.name} model={p.model}")
    msgs = [Message.user("ჩაიდანი გამიფუჭდა, ახალი მინდა. მოძებნე მაღაზიაში.")]
    async for ev in p.stream(msgs, [TOOL], system="You are a shopping assistant. Use tools. Reply in Georgian."):
        if isinstance(ev, TextDelta):
            print(ev.text, end="", flush=True)
        elif isinstance(ev, ToolCallDone):
            print(f"\n[tool call] {ev.call.name}({ev.call.arguments})")
        elif isinstance(ev, Completed):
            print(f"\n[done] stop={ev.response.stop_reason} usage={ev.response.usage}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

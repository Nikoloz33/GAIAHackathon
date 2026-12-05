"""Smoke-test the configured LLM provider: a streamed tool call, then a reply that uses the tool result.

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


SYSTEM = "You are a shopping assistant. Use tools. Reply in Georgian."
RESULT = ('[{"id": "zm-1", "title_ka": "ელექტრო ჩაიდანი Tefal KO2408 1.7ლ", "price_tetri": 8900, "stock": 4}, '
          '{"id": "zm-2", "title_ka": "ჩაიდანი Philips HD9350", "price_tetri": 12900, "stock": 2}]')


async def turn(p, msgs) -> Completed:
    done = None
    async for ev in p.stream(msgs, [TOOL], system=SYSTEM):
        if isinstance(ev, TextDelta):
            print(ev.text, end="", flush=True)
        elif isinstance(ev, ToolCallDone):
            print(f"\n[tool call] {ev.call.name}({ev.call.arguments})")
        elif isinstance(ev, Completed):
            done = ev
            print(f"\n[done] stop={ev.response.stop_reason} usage={ev.response.usage}")
    return done


async def main() -> int:
    p = get_provider()
    print(f"provider={p.name} model={p.model}")
    msgs = [Message.user("ჩაიდანი გამიფუჭდა, ახალი მინდა. მოძებნე მაღაზიაში.")]
    first = await turn(p, msgs)
    calls = first.response.message.tool_calls
    if not calls:
        print("FAIL: the model did not call the tool")
        return 1
    msgs += [first.response.message] + [Message.tool_result(c.id, RESULT) for c in calls]
    second = await turn(p, msgs)  # the tool result goes back; the model must answer from it
    print(f"api={getattr(p, 'api', '-')}")
    ok = second.response.stop_reason in ("end", "tool_calls") and (second.response.message.text or
                                                                   second.response.message.tool_calls)
    print("OK" if ok else "FAIL: no answer after the tool result")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

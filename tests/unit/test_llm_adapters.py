import json
from pathlib import Path

import pytest

from common.config import Settings
from llm.factory import get_provider
from llm.providers.anthropic_provider import AnthropicProvider, to_anthropic_messages, to_anthropic_tools
from llm.providers.fake_provider import FakeProvider
from llm.providers.openai_provider import OpenAIStreamAssembler, to_openai_messages, to_openai_tools
from llm.tools import clean_schema, mcp_tool_to_spec, split_tool_name
from llm.types import Completed, Message, TextDelta, ToolCallDone, ToolCallPart, ToolCallStarted, ToolSpec

ROOT = Path(__file__).resolve().parents[2]

CONVO = [
    Message.user("ჩაიდანი გამიფუჭდა"),
    Message.assistant("ვეძებ...", tool_calls=[ToolCallPart(id="c1", name="zoommer__search_products", arguments={"query": "kettle"})]),
    Message.tool_result("c1", '{"results": []}'),
]
TOOLS = [ToolSpec(name="zoommer__search_products", description="Search", parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]})]


# ---------- OpenAI ----------
def test_openai_messages_conversion():
    out = to_openai_messages(CONVO, system="SYS")
    assert out[0] == {"role": "system", "content": "SYS"}
    assert out[1] == {"role": "user", "content": "ჩაიდანი გამიფუჭდა"}
    a = out[2]
    assert a["role"] == "assistant" and a["content"] == "ვეძებ..."
    assert a["tool_calls"][0]["id"] == "c1"
    assert a["tool_calls"][0]["function"]["name"] == "zoommer__search_products"
    assert json.loads(a["tool_calls"][0]["function"]["arguments"]) == {"query": "kettle"}
    assert out[3] == {"role": "tool", "tool_call_id": "c1", "content": '{"results": []}'}


def test_openai_tools_conversion():
    out = to_openai_tools(TOOLS)
    assert out == [{"type": "function", "function": {"name": "zoommer__search_products", "description": "Search", "parameters": TOOLS[0].parameters}}]


def _chunk(delta: dict, finish=None):
    from openai.types.chat import ChatCompletionChunk

    return ChatCompletionChunk.model_validate(
        {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m",
         "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    )


def test_openai_stream_assembly_text_and_tool_calls():
    chunks = [
        _chunk({"role": "assistant", "content": "გა"}),
        _chunk({"content": "მარჯობა"}),
        _chunk({"tool_calls": [{"index": 0, "id": "call_a", "type": "function", "function": {"name": "control__get_my_allowance", "arguments": ""}}]}),
        _chunk({"tool_calls": [{"index": 0, "function": {"arguments": "{}"}}]}),
        _chunk({"tool_calls": [{"index": 1, "id": "call_b", "type": "function", "function": {"name": "alta__search_products", "arguments": "{\"que"}}]}),
        _chunk({"tool_calls": [{"index": 1, "function": {"arguments": "ry\": \"kettle\"}"}}]}),
        _chunk({}, finish="tool_calls"),
    ]
    asm = OpenAIStreamAssembler()
    events = [e for c in chunks for e in asm.feed(c)] + list(asm.finish())
    texts = "".join(e.text for e in events if isinstance(e, TextDelta))
    assert texts == "გამარჯობა"
    started = [e.name for e in events if isinstance(e, ToolCallStarted)]
    assert started == ["control__get_my_allowance", "alta__search_products"]
    done = [e.call for e in events if isinstance(e, ToolCallDone)]
    assert done[1].arguments == {"query": "kettle"}
    final = events[-1]
    assert isinstance(final, Completed)
    assert final.response.stop_reason == "tool_calls"
    assert final.response.message.text == "გამარჯობა"
    assert len(final.response.message.tool_calls) == 2


def test_openai_stream_bad_json_args_become_error_marker():
    asm = OpenAIStreamAssembler()
    list(asm.feed(_chunk({"tool_calls": [{"index": 0, "id": "c", "type": "function", "function": {"name": "t", "arguments": "{bad"}}]})))
    events = list(asm.finish())
    call = [e.call for e in events if isinstance(e, ToolCallDone)][0]
    assert call.arguments == {"__invalid_json__": "{bad"}


# ---------- Anthropic (stub: conversion only) ----------
def test_anthropic_conversion():
    system, msgs = to_anthropic_messages([Message.system("SYS")] + CONVO)
    assert system == "SYS"
    assert msgs[0] == {"role": "user", "content": [{"type": "text", "text": "ჩაიდანი გამიფუჭდა"}]}
    assert msgs[1]["role"] == "assistant"
    assert msgs[1]["content"][1] == {"type": "tool_use", "id": "c1", "name": "zoommer__search_products", "input": {"query": "kettle"}}
    assert msgs[2] == {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c1", "content": '{"results": []}', "is_error": False}]}
    assert to_anthropic_tools(TOOLS) == [{"name": "zoommer__search_products", "description": "Search", "input_schema": TOOLS[0].parameters}]


def test_anthropic_merges_consecutive_tool_results():
    _, msgs = to_anthropic_messages([Message.tool_result("a", "1"), Message.tool_result("b", "2")])
    assert len(msgs) == 1 and len(msgs[0]["content"]) == 2


async def test_anthropic_stub_raises_clearly():
    p = AnthropicProvider(model="claude-x", api_key="k")
    with pytest.raises(NotImplementedError, match="Anthropic adapter"):
        await p.chat([Message.user("hi")])


# ---------- tools ----------
def test_mcp_tool_to_spec_namespaces_and_cleans():
    spec = mcp_tool_to_spec("zoommer", "search_products", "Search", {"title": "searchArgs", "type": "object", "$schema": "x", "properties": {"q": {"title": "Q", "type": "string"}}})
    assert spec.name == "zoommer__search_products"
    assert "title" not in spec.parameters and "$schema" not in spec.parameters
    assert spec.parameters["properties"]["q"] == {"type": "string"}
    assert split_tool_name("zoommer__search_products") == ("zoommer", "search_products")


def test_clean_schema_keeps_property_named_title():
    s = clean_schema({"type": "object", "properties": {"title": {"type": "string", "title": "Title"}}})
    assert s["properties"]["title"] == {"type": "string"}


# ---------- fake + factory ----------
async def test_fake_provider_streams_scripted_response():
    p = FakeProvider(script=[Message.assistant("ok", tool_calls=[ToolCallPart(id="1", name="t", arguments={"a": 1})])])
    events = [e async for e in p.stream([Message.user("x")], TOOLS)]
    assert isinstance(events[-1], Completed)
    assert events[-1].response.stop_reason == "tool_calls"
    assert p.calls[0]["messages"][0].text == "x"


def test_factory_selects_provider_from_settings():
    assert get_provider(Settings(llm_provider="fake")).name == "fake"
    assert get_provider(Settings(llm_provider="openai", openai_api_key="k", llm_model="m")).name == "openai"
    assert get_provider(Settings(llm_provider="anthropic", anthropic_api_key="k", llm_model="m")).name == "anthropic"
    with pytest.raises(ValueError):
        get_provider(Settings(llm_provider="nope"))
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        get_provider(Settings(llm_provider="openai", openai_api_key=None, _env_file=None))


# ---------- architecture rule ----------
def test_no_provider_sdk_imports_outside_llm_providers():
    offenders = []
    for py in ROOT.rglob("*.py"):
        rel = py.relative_to(ROOT).as_posix()
        if rel.startswith((".venv/", "llm/providers/", "tests/")) or "/node_modules/" in rel:
            continue
        for line in py.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if s.startswith(("import openai", "from openai", "import anthropic", "from anthropic")):
                offenders.append(rel)
    assert offenders == []



# ---------------- OpenAI: Chat Completions <-> Responses API ----------------
class _FakeEndpoint:
    """Stands in for client.chat.completions / client.responses: rejects what the real API rejects."""

    def __init__(self, log, name, reject):
        self.log, self.name, self.reject = log, name, reject

    async def create(self, **kw):
        import httpx
        import openai
        self.log.append((self.name, dict(kw)))
        msg = self.reject(self.name, kw)
        if msg:
            req = httpx.Request("POST", "https://api.openai.com/v1/x")
            raise openai.BadRequestError(msg, response=httpx.Response(400, request=req), body=None)
        return self.name


def _provider_with(reject, **kw):
    from types import SimpleNamespace
    from llm.providers.openai_provider import OpenAIProvider
    p = OpenAIProvider("gpt-x", api_key="test-key", **kw)
    log: list = []
    p.client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeEndpoint(log, "chat", reject)),
                               responses=_FakeEndpoint(log, "responses", reject))
    return p, log


TOOL = ToolSpec(name="search", description="s", parameters={"type": "object", "properties": {}})
TOOLS_ON_CHAT_400 = ("Error code: 400 - Function tools with reasoning_effort are not supported for gpt-x in "
                     "/v1/chat/completions. To use function tools, use /v1/responses or set reasoning_effort to 'none'.")


def _chat_refuses_tools(api, kw):
    return TOOLS_ON_CHAT_400 if api == "chat" and kw.get("tools") else None


async def test_openai_auto_switches_to_responses_api_when_chat_refuses_tools_and_remembers():
    p, log = _provider_with(_chat_refuses_tools, reasoning_effort="low")
    assert await p._request([Message.user("hi")], [TOOL], "be kind", None, None, stream=False) == ("responses", "responses")
    assert [a for a, _ in log] == ["chat", "responses"]
    kw = log[-1][1]
    assert kw["instructions"] == "be kind" and kw["store"] is False and kw["reasoning"] == {"effort": "low"}
    assert kw["tools"][0]["name"] == "search" and "function" not in kw["tools"][0]  # flat tool shape
    await p._request([Message.user("again")], [TOOL], None, None, None, stream=True)
    assert [a for a, _ in log] == ["chat", "responses", "responses"] and log[-1][1]["stream"] is True


async def test_openai_concurrent_first_requests_all_fall_back_to_responses():
    """Three turns start at once on a fresh process: each must retry on the Responses API, none may fail because
    another request already switched the shared setting (seen live with three spenders at the same moment)."""
    import asyncio

    class SlowChat(_FakeEndpoint):
        async def create(self, **kw):
            await asyncio.sleep(0.05)  # all three requests are in flight on chat before the first rejection
            return await super().create(**kw)
    p, log = _provider_with(_chat_refuses_tools)
    p.client.chat.completions = SlowChat(log, "chat", _chat_refuses_tools)
    out = await asyncio.gather(*(p._request([Message.user(str(i))], [TOOL], None, None, None, stream=False) for i in range(3)))
    assert out == [("responses", "responses")] * 3 and p.api == "responses"


async def test_openai_pinned_chat_does_not_switch_and_unrelated_400_is_llm_error():
    from llm.types import LLMError
    p, log = _provider_with(_chat_refuses_tools, api="chat")
    with pytest.raises(LLMError):
        await p._request([Message.user("hi")], [TOOL], None, None, None, stream=False)
    assert [a for a, _ in log] == ["chat"]
    p, log = _provider_with(lambda api, kw: "Error code: 400 - Invalid 'messages'")
    with pytest.raises(LLMError):
        await p._request([Message.user("hi")], [TOOL], None, None, None, stream=False)
    assert [a for a, _ in log] == ["chat"]


async def test_openai_temperature_drop_is_remembered():
    p, log = _provider_with(lambda api, kw: "Unsupported parameter: 'temperature'" if "temperature" in kw else None,
                            api="responses")
    await p._request([Message.user("hi")], None, None, None, None, stream=False)
    await p._request([Message.user("again")], None, None, None, None, stream=False)
    assert len(log) == 3 and "temperature" not in log[-1][1]


def test_responses_input_round_trips_a_tool_conversation():
    from llm.providers.openai_provider import to_responses_input
    msgs = [Message.user("ჩაიდანი მინდა"),
            Message.assistant("ვეძებ", tool_calls=[ToolCallPart(id="call_1", name="search", arguments={"q": "ჩაიდანი"})]),
            Message.tool_result("call_1", "[]"), Message.tool_result("call_2", "boom", is_error=True)]
    assert to_responses_input(msgs) == [
        {"role": "user", "content": "ჩაიდანი მინდა"},
        {"role": "assistant", "content": "ვეძებ"},
        {"type": "function_call", "call_id": "call_1", "name": "search", "arguments": '{"q": "ჩაიდანი"}'},
        {"type": "function_call_output", "call_id": "call_1", "output": "[]"},
        {"type": "function_call_output", "call_id": "call_2", "output": "ERROR: boom"},
    ]


def test_responses_stream_assembly_text_and_tool_calls():
    from types import SimpleNamespace as N
    from llm.providers.openai_provider import ResponsesStreamAssembler
    fc = N(type="function_call", call_id="call_9", name="zoommer__search_products", arguments="")
    events = [
        N(type="response.output_text.delta", delta="ვეძებ "),
        N(type="response.output_item.added", output_index=1, item=fc),
        N(type="response.function_call_arguments.delta", output_index=1, item_id="fc_1", delta='{"query":'),
        N(type="response.function_call_arguments.delta", output_index=1, item_id="fc_1", delta='"ჩაიდანი"}'),
        N(type="response.output_item.done", output_index=1, item=N(**{**vars(fc), "arguments": '{"query":"ჩაიდანი"}'})),
        N(type="response.completed", response=N(status="completed", incomplete_details=None,
                                                usage=N(input_tokens=11, output_tokens=7))),
    ]
    asm = ResponsesStreamAssembler()
    out = [e for ev in events for e in asm.feed(ev)] + list(asm.finish())
    assert [e.type for e in out] == ["text_delta", "tool_call_started", "tool_call_args_delta", "tool_call_args_delta",
                                     "tool_call_done", "completed"]
    done = out[-1].response
    assert done.stop_reason == "tool_calls" and done.usage.output_tokens == 7
    assert done.message.tool_calls[0].id == "call_9" and done.message.tool_calls[0].arguments == {"query": "ჩაიდანი"}


def test_responses_stream_failure_raises_llm_error():
    from types import SimpleNamespace as N
    from llm.providers.openai_provider import ResponsesStreamAssembler
    from llm.types import LLMError
    with pytest.raises(LLMError, match="overloaded"):
        list(ResponsesStreamAssembler().feed(N(type="response.failed", response=N(error=N(message="overloaded")))))

"""Spoken replies: what the voice says, which provider is used, and the agent's streaming speech endpoint."""
import base64
import json

import httpx
import pytest

from agent.voice import speakable
from common.config import Settings
from llm.factory import get_tts
from llm.providers.gemini_speech import GeminiSpeech, _pcm


def test_speakable_reads_prices_in_words_and_drops_markdown():
    assert speakable("**ფასი:** 32.40 ₾, მიტანით 37.40 ₾") == "ფასი: 32 ლარი და 40 თეთრი, მიტანით 37 ლარი და 40 თეთრი"
    assert speakable("- Xiaomi — 69.00 ₾\n- სხვა 5 ₾") == "Xiaomi — 69 ლარი სხვა 5 ლარი"
    assert speakable("[ბმული](https://x.ge) იხ. https://y.ge") == "ბმული იხ."


def test_tts_provider_choice():
    assert get_tts(Settings(_env_file=None, gemini_api_key=None)) is None
    t = get_tts(Settings(_env_file=None, gemini_api_key="k", gemini_tts_voice="Kore"))
    assert isinstance(t, GeminiSpeech) and t.voice == "Kore" and t.model == "gemini-3.8-flash-tts"
    assert get_tts(Settings(_env_file=None, gemini_api_key="k", tts_provider="off")) is None
    with pytest.raises(ValueError):
        get_tts(Settings(_env_file=None, gemini_api_key=None, tts_provider="gemini"))


def test_wav_header_is_stripped():
    assert _pcm(b"RIFF\x00\x00\x00\x00WAVEfmt " + b"\x00" * 20 + b"data\x04\x00\x00\x00abcd") == b"abcd"
    assert _pcm(b"\x01\x02") == b"\x01\x02"


async def test_gemini_stream_yields_pcm_with_one_fixed_voice():
    seen = []

    def handler(req: httpx.Request):
        body = json.loads(req.content)
        seen.append(body)
        assert req.url.path.endswith("gemini-3.8-flash-tts:streamGenerateContent") and req.headers["x-goog-api-key"] == "k"
        chunk = lambda b: "data: " + json.dumps({"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "audio/L16;rate=24000", "data": base64.b64encode(b).decode()}}]}}]})
        return httpx.Response(200, text=chunk(b"\x01\x00") + "\n\n" + chunk(b"\x02\x00") + "\n\n")

    g = GeminiSpeech("k", http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert [c async for c in g.stream("გამარჯობა")] == [b"\x01\x00", b"\x02\x00"]
    assert [c async for c in g.stream("მეორე")]
    voices = {b["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] for b in seen}
    assert voices == {"Sulafat"} and all(b["generationConfig"]["temperature"] == 0.3 for b in seen)
    assert all("systemInstruction" not in b for b in seen)  # the TTS models refuse it; and no style text to read aloud


async def test_agent_streams_speech_and_says_prices_in_words():
    from agent.app import create_app

    class FakeTTS:
        model, voice, sample_rate = "fake", "v", 24000

        def __init__(self):
            self.said = []

        async def stream(self, text):
            self.said.append(text)
            yield b"\x00\x01"
            yield b"\x00\x02"

    class NoSvc:
        pass

    tts = FakeTTS()
    app = create_app(NoSvc(), follow=False, voice=None, tts=tts)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent") as c:
        assert (await c.get("/v1/voice")).json()["tts"] is True
        r = await c.post("/v1/voice/speak/stream", json={"text": "ფასი 37.40 ₾."})
        assert r.status_code == 200 and r.content == b"\x00\x01\x00\x02" and r.headers["x-sample-rate"] == "24000"
        assert tts.said == ["ფასი 37 ლარი და 40 თეთრი."]
        assert (await c.post("/v1/voice/speak/stream", json={"text": "  "})).status_code == 400
    off = create_app(NoSvc(), follow=False, voice=None, tts=None)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=off), base_url="http://agent") as c:
        assert (await c.post("/v1/voice/speak/stream", json={"text": "x"})).status_code == 501



def test_gateway_imports_and_exposes_the_streaming_routes(tmp_path):
    """Smoke test: the gateway module imports cleanly and serves the streamed chat and TTS routes."""
    import gateway.app as G
    from common.db import DocStore
    app = G.create_app(store=DocStore(tmp_path / "g.db"))
    paths = {getattr(r, "path", "") for r in app.routes}
    assert {"/shop/api/chat/stream", "/shop/api/tts", "/shop/api/chat"} <= paths


async def test_gemini_transcribes_the_clip_and_is_the_default_stt():
    from llm.factory import get_speech
    from llm.providers.openai_speech import OpenAISpeech, SpeechError
    assert isinstance(get_speech(Settings(_env_file=None, gemini_api_key="k", openai_api_key="o")), GeminiSpeech)
    assert isinstance(get_speech(Settings(_env_file=None, gemini_api_key=None, openai_api_key="o")), OpenAISpeech)
    assert isinstance(get_speech(Settings(_env_file=None, gemini_api_key="k", openai_api_key="o", stt_provider="openai")), OpenAISpeech)

    answers = iter(["ჩაიდანი გამიფუჭდა", "[EMPTY]"])

    def handler(req: httpx.Request):
        body = json.loads(req.content)
        assert req.url.path.endswith("gemini-3.8-flash:generateContent")
        assert body["contents"][0]["parts"][0]["inlineData"]["mimeType"] == "audio/wav"
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": next(answers)}]}}]})

    g = GeminiSpeech("k", http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert await g.transcribe(b"x" * 4000, content_type="audio/wav") == "ჩაიდანი გამიფუჭდა"
    with pytest.raises(SpeechError):  # silence
        await g.transcribe(b"x" * 4000, content_type="audio/wav")
    with pytest.raises(SpeechError):  # too short to be speech
        await g.transcribe(b"x" * 10)

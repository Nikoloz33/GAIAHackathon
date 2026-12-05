"""Georgian speech over OpenAI: speech-to-text (gpt-4o-transcribe, language=ka) and text-to-speech (gpt-4o-mini-tts).

Ported from Ojakhi (Pavle, apps/agent/speech.py), made async and moved behind the provider layer: only
llm/providers/* may import the SDK. The browser records the clip and uploads it; no raw audio is stored.
"""
from __future__ import annotations

import hashlib
from collections import OrderedDict

from openai import AsyncOpenAI

TTS_STYLE = ("Speak Georgian (ქართული) naturally, warmly and a little slowly and clearly, "
             "like a patient helper talking to an elderly person.")
# Domain words help the recognizer with shop and product names.
STT_PROMPT = "ქართული საუბარი ონლაინ შოპინგზე: ჩაიდანი, პარაცეტამოლი, ვიტამინი, ზუმერი, ექსტრა, დრესაპი, ჯი პი სი, ლარი."
MIN_AUDIO_BYTES = 1500
MAX_TTS_CHARS = 600


class SpeechError(Exception):
    """code: too_short | no_match | stt_failed | tts_failed"""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}{': ' + detail if detail else ''}")
        self.code = code


def audio_ext(content_type: str) -> str:
    ct = (content_type or "").lower()
    for key, ext in (("webm", "webm"), ("ogg", "ogg"), ("mp4", "mp4"), ("mpeg", "mp3"), ("wav", "wav")):
        if key in ct:
            return ext
    return "webm"


class OpenAISpeech:
    def __init__(self, api_key: str, *, base_url: str | None = None, stt_model: str = "gpt-4o-transcribe",
                 tts_model: str = "gpt-4o-mini-tts", tts_voice: str = "coral", client: AsyncOpenAI | None = None):
        self.client = client or AsyncOpenAI(api_key=api_key, base_url=base_url or None, timeout=60)
        self.stt_model, self.tts_model, self.tts_voice = stt_model, tts_model, tts_voice
        self._cache: OrderedDict[str, bytes] = OrderedDict()

    async def transcribe(self, audio: bytes, *, language: str = "ka", content_type: str = "audio/webm") -> str:
        if len(audio) < MIN_AUDIO_BYTES:
            raise SpeechError("too_short")
        try:
            r = await self.client.audio.transcriptions.create(
                model=self.stt_model, file=(f"speech.{audio_ext(content_type)}", audio, content_type or "audio/webm"),
                language=language, prompt=STT_PROMPT)
        except Exception as e:  # network/API error: report, never crash the page
            raise SpeechError("stt_failed", type(e).__name__) from e
        text = (getattr(r, "text", "") or "").strip()
        if not text:
            raise SpeechError("no_match")
        return text

    async def synthesize(self, text: str, *, language: str = "ka") -> bytes:
        text = (text or "").strip()[:MAX_TTS_CHARS]
        if not text:
            raise SpeechError("no_match", "empty text")
        key = hashlib.sha256(f"{self.tts_voice}|{text}".encode()).hexdigest()
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        try:
            r = await self.client.audio.speech.create(model=self.tts_model, voice=self.tts_voice, input=text,
                                                      instructions=TTS_STYLE, response_format="mp3")
        except Exception as e:
            raise SpeechError("tts_failed", type(e).__name__) from e
        audio = r.content
        self._cache[key] = audio
        if len(self._cache) > 256:
            self._cache.popitem(last=False)
        return audio

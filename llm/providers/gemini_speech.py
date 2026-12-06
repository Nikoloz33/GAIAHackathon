"""Georgian speech over the Gemini API: streaming text-to-speech for spoken replies, and speech-to-text for the mic.

Plain REST over httpx (no SDK). `stream()` yields raw PCM (16-bit, mono, 24 kHz) as Gemini produces it, so the page
can start playing the first sentence ~1 s after it is written. Every call uses the same prebuilt voice, no style
prompt and a low temperature, so a reply split into several chunks keeps one voice.
"""
from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator

import httpx

from .openai_speech import MIN_AUDIO_BYTES, STT_PROMPT, SpeechError

API = "https://generativelanguage.googleapis.com/v1beta/models"
SAMPLE_RATE = 24000
MAX_TTS_CHARS = 1200
STT_INSTRUCTION = ("Transcribe this audio exactly as spoken, in Georgian script (ქართული). Output only the transcription: "
                   "no translation, no comments, no quotes. If there is no speech, output [EMPTY]. "
                   "Context, for spelling names: " + STT_PROMPT)


def _pcm(data: bytes) -> bytes:
    """Gemini sends raw L16 PCM; if a chunk ever arrives as a WAV file, drop the header."""
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        i = data.find(b"data", 12)
        return data[i + 8:] if i != -1 else b""
    return data


class GeminiSpeech:
    sample_rate = SAMPLE_RATE

    def __init__(self, api_key: str, *, model: str = "gemini-3.8-flash-tts", voice: str = "Sulafat",
                 temperature: float | None = 0.3, stt_model: str = "gemini-3.8-flash", http: httpx.AsyncClient | None = None):
        self.model, self.voice, self.temperature, self.stt_model = model, voice, temperature, stt_model
        self._headers = {"x-goog-api-key": api_key, "content-type": "application/json"}
        self.http = http or httpx.AsyncClient(timeout=httpx.Timeout(60, connect=10))

    def _body(self, text: str) -> dict:
        gc: dict = {"responseModalities": ["AUDIO"],
                    "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": self.voice}}}}
        if self.temperature is not None:
            gc["temperature"] = self.temperature
        return {"contents": [{"parts": [{"text": text}]}], "generationConfig": gc}

    async def stream(self, text: str) -> AsyncIterator[bytes]:
        text = (text or "").strip()[:MAX_TTS_CHARS]
        if not text:
            raise SpeechError("no_match", "empty text")
        url = f"{API}/{self.model}:streamGenerateContent?alt=sse"
        try:
            async with self.http.stream("POST", url, headers=self._headers, json=self._body(text)) as r:
                if r.status_code != 200:
                    raise SpeechError("tts_failed", f"HTTP {r.status_code}")
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    try:
                        d = json.loads(line[5:])
                    except ValueError:
                        continue
                    for c in d.get("candidates") or []:
                        for p in (c.get("content") or {}).get("parts") or []:
                            data = (p.get("inlineData") or {}).get("data")
                            if data:
                                yield _pcm(base64.b64decode(data))
        except SpeechError:
            raise
        except httpx.HTTPError as e:
            raise SpeechError("tts_failed", type(e).__name__) from e

    async def transcribe(self, audio: bytes, *, language: str = "ka", content_type: str = "audio/wav") -> str:
        """Speech-to-text with a Gemini model: the clip goes inline, the model returns only what was said."""
        if len(audio) < MIN_AUDIO_BYTES:
            raise SpeechError("too_short")
        mime = (content_type or "audio/wav").split(";")[0].strip() or "audio/wav"
        body = {"contents": [{"parts": [{"inlineData": {"mimeType": mime, "data": base64.b64encode(audio).decode()}},
                                        {"text": STT_INSTRUCTION}]}],
                "generationConfig": {"temperature": 0}}
        try:
            r = await self.http.post(f"{API}/{self.stt_model}:generateContent", headers=self._headers, json=body)
        except httpx.HTTPError as e:
            raise SpeechError("stt_failed", type(e).__name__) from e
        if r.status_code != 200:
            raise SpeechError("stt_failed", f"HTTP {r.status_code}")
        parts = ((r.json().get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
        text = " ".join(p.get("text", "") for p in parts if not p.get("thought")).strip().strip('"„“')
        if not text or text.upper() == "[EMPTY]":
            raise SpeechError("no_match")
        return text

    async def synthesize(self, text: str, *, language: str = "ka") -> bytes:
        """Whole clip as a WAV file (non-streaming callers)."""
        import io
        import wave
        pcm = b"".join([c async for c in self.stream(text)])
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            w.writeframes(pcm)
        return buf.getvalue()

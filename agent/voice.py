"""Georgian voice in/out for the spender page (ported from Ojakhi, Pavle).

The browser records a clip and uploads it; the server transcribes it (gpt-4o-transcribe, language=ka) and
the page READS BACK what was understood before the agent acts (CLAUDE.md §12.6). Replies can be spoken
(gpt-4o-mini-tts). No raw audio is stored. The provider lives in llm/providers/openai_speech.py, so no SDK is
imported here. Without an OpenAI key (or with VOICE_ENABLED=false) voice is off and the page stays text-first.
"""
from __future__ import annotations

from typing import Protocol


class SpeechToText(Protocol):
    async def transcribe(self, audio: bytes, *, language: str = "ka", content_type: str = "audio/webm") -> str: ...


class TextToSpeech(Protocol):
    async def synthesize(self, text: str, *, language: str = "ka") -> bytes: ...


class Voice(SpeechToText, TextToSpeech, Protocol):
    pass


class VoiceDisabled(Exception):
    pass


class NullVoice:
    async def transcribe(self, audio: bytes, *, language: str = "ka", content_type: str = "audio/webm") -> str:
        raise VoiceDisabled("voice is not enabled (no OPENAI_API_KEY or VOICE_ENABLED=false)")

    async def synthesize(self, text: str, *, language: str = "ka") -> bytes:
        raise VoiceDisabled("voice is not enabled (no OPENAI_API_KEY or VOICE_ENABLED=false)")


def build_voice(settings=None) -> Voice | None:
    from llm.factory import get_speech
    return get_speech(settings)

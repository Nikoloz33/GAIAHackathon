"""Georgian voice in/out for the spender page (ported from Ojakhi, Pavle).

The browser records a clip and uploads it; the server transcribes it (gpt-4o-transcribe, language=ka) and
the page READS BACK what was understood before the agent acts (CLAUDE.md §12.6). Replies can be spoken
(gpt-4o-mini-tts). No raw audio is stored. The provider lives in llm/providers/openai_speech.py, so no SDK is
imported here. Without an OpenAI key (or with VOICE_ENABLED=false) voice is off and the page stays text-first.
"""
from __future__ import annotations

import re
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


_MONEY = re.compile(r"(\d+)[.,](\d{2})\s*(?:₾|ლარი|GEL)")
_WHOLE = re.compile(r"(\d+)\s*(?:₾|GEL)")
_MD = re.compile(r"[*_#`>|]+|\[(.*?)\]\(.*?\)|https?://\S+")
_BULLET = re.compile(r"^\s*[-•]\s+", re.M)


def speakable(text: str) -> str:
    """What the voice should say: prices in words ("32 ლარი და 40 თეთრი"), no markdown, links or list bullets."""
    t = _MD.sub(lambda m: m.group(1) or "", text or "")
    t = _BULLET.sub("", t)
    t = _MONEY.sub(lambda m: f"{int(m.group(1))} ლარი" + (f" და {int(m.group(2))} თეთრი" if int(m.group(2)) else ""), t)
    t = _WHOLE.sub(lambda m: f"{m.group(1)} ლარი", t)
    return re.sub(r"\s+", " ", t).strip()


def build_tts(settings=None):
    from llm.factory import get_tts
    return get_tts(settings)


def build_voice(settings=None) -> Voice | None:
    from llm.factory import get_speech
    return get_speech(settings)

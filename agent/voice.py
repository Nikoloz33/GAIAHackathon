"""Voice hook (stretch goal, VOICE_ENABLED=false by default).

Text-first is the default. To add Georgian voice later, implement these two protocols with a provider
that has been tested on older Georgian speakers, and register them in agent/app.py. Always read back
what was understood before acting (CLAUDE.md §12.6). No raw audio is stored.
"""
from __future__ import annotations

from typing import Protocol


class SpeechToText(Protocol):
    async def transcribe(self, audio: bytes, *, language: str = "ka") -> str: ...


class TextToSpeech(Protocol):
    async def synthesize(self, text: str, *, language: str = "ka") -> bytes: ...


class VoiceDisabled(Exception):
    pass


class NullVoice:
    async def transcribe(self, audio: bytes, *, language: str = "ka") -> str:
        raise VoiceDisabled("voice is not enabled (VOICE_ENABLED=false)")

    async def synthesize(self, text: str, *, language: str = "ka") -> bytes:
        raise VoiceDisabled("voice is not enabled (VOICE_ENABLED=false)")

"""Pick the provider from configuration. Switching providers = editing .env only."""
from __future__ import annotations

from common.config import Settings, get_settings

from .base import LLMProvider


def get_speech(settings: Settings | None = None):
    """Georgian speech-to-text for the mic: Gemini when GEMINI_API_KEY is set (STT_PROVIDER=auto|gemini), else OpenAI.
    None when voice is off or no key is configured."""
    s = settings or get_settings()
    if not s.voice_enabled:
        return None
    name = (s.stt_provider or "auto").strip().lower()
    if name in ("auto", "gemini") and s.gemini_api_key:
        from .providers.gemini_speech import GeminiSpeech

        return GeminiSpeech(s.gemini_api_key, model=s.gemini_tts_model, voice=s.gemini_tts_voice,
                            temperature=s.gemini_tts_temperature, stt_model=s.gemini_stt_model)
    if name == "gemini":
        raise ValueError("STT_PROVIDER=gemini but GEMINI_API_KEY is not set in .env")
    if not s.openai_api_key:
        return None
    from .providers.openai_speech import OpenAISpeech

    return OpenAISpeech(s.openai_api_key, base_url=s.llm_base_url if (s.llm_provider or "").lower() == "openai" else None,
                        stt_model=s.voice_stt_model, tts_model=s.voice_tts_model, tts_voice=s.voice_tts_voice)


def get_tts(settings: Settings | None = None):
    """Streaming Georgian TTS for spoken replies, or None (TTS_PROVIDER=off, or auto without a Gemini key)."""
    s = settings or get_settings()
    name = (s.tts_provider or "auto").strip().lower()
    if name == "off" or not s.voice_enabled:
        return None
    if name in ("auto", "gemini") and s.gemini_api_key:
        from .providers.gemini_speech import GeminiSpeech

        return GeminiSpeech(s.gemini_api_key, model=s.gemini_tts_model, voice=s.gemini_tts_voice, temperature=s.gemini_tts_temperature,
                            stt_model=s.gemini_stt_model)
    if name == "gemini":
        raise ValueError("TTS_PROVIDER=gemini but GEMINI_API_KEY is not set in .env")
    return None


def get_provider(settings: Settings | None = None) -> LLMProvider:
    s = settings or get_settings()
    name = (s.llm_provider or "").strip().lower()
    common = {"temperature": s.llm_temperature, "max_tokens": s.llm_max_tokens}
    if name == "openai":
        if not s.openai_api_key:
            raise ValueError("LLM_PROVIDER=openai but OPENAI_API_KEY is not set in .env")
        from .providers.openai_provider import OpenAIProvider

        return OpenAIProvider(s.llm_model, api_key=s.openai_api_key, base_url=s.llm_base_url,
                              reasoning_effort=s.llm_reasoning_effort, api=s.llm_api, **common)
    if name == "anthropic":
        if not s.anthropic_api_key:
            raise ValueError("LLM_PROVIDER=anthropic but ANTHROPIC_API_KEY is not set in .env")
        from .providers.anthropic_provider import AnthropicProvider

        return AnthropicProvider(s.llm_model, api_key=s.anthropic_api_key, **common)
    if name == "fake":
        from .providers.fake_provider import FakeProvider

        return FakeProvider(model=s.llm_model, **common)
    raise ValueError(f"Unknown LLM_PROVIDER '{s.llm_provider}' (expected openai | anthropic | fake)")

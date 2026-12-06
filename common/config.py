"""Central settings, read from environment / .env. One place, every service."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PRODUCT_NAME = "Mandati"  # rename here (+ page titles in gateway/pages)
PRODUCT_NAME_KA = "მანდატი"

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", env_file_encoding="utf-8", extra="ignore")

    # LLM (provider agnostic)
    llm_provider: str = "openai"
    llm_model: str = "gpt-4.1"
    llm_base_url: str | None = None
    llm_temperature: float = 0.3
    llm_max_tokens: int = 1500
    llm_api: str = "auto"  # OpenAI: auto | chat | responses
    llm_reasoning_effort: str | None = None  # OpenAI reasoning models: none|low|medium|high; empty = model default
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None

    # Service URLs
    tbc_base_url: str = "http://localhost:8001"
    # Optional: how the BROWSER reaches mock tPay (checkout links), when it differs from tbc_base_url (e.g. docker)
    tbc_public_url: str | None = None
    control_url: str = "http://localhost:8002"
    merchants_url: str = "http://localhost:8003"
    agent_url: str = "http://localhost:8004"
    notifier_url: str = "http://localhost:8005"
    payments_url: str = "http://localhost:8006"
    gateway_url: str = "http://localhost:8000"
    # Public HTTPS base for Flitt server callbacks and return URLs (e.g. a cloudflared tunnel). Without it the
    # payments reconciler learns results by polling Flitt /status every few seconds.
    public_base_url: str | None = None

    # Payment rails: tbc_mock (mock tPay) | flitt_sandbox (real Flitt sandbox, public test merchant only)
    payment_rail: str = "tbc_mock"
    flitt_enabled: bool = True
    flitt_merchant_id: int = 1549901
    flitt_secret: str = "test"

    # Mock tPay credentials (mock only)
    tpay_api_key: str = "mock-apikey-change-me"
    tpay_client_id: str = "mock-merchant"
    tpay_client_secret: str = "mock-secret-change-me"

    service_shared_secret: str = "dev-only-shared-secret"
    # Per-service signing keys, e.g. SERVICE_KEYS='{"agent":"…","gateway":"…"}'; missing ones derive from the shared secret.
    service_keys: dict[str, str] = {}
    keys_dir: str = ".keys"
    data_dir: str = "data"
    # Catalog snapshots (shops.json + <shop>/catalog.json) and demo seed. Tests point these at tests/fixtures.
    catalog_dir: str = "merchants/catalogs"
    seed_file: str = "seed/orgs.yaml"

    demo_mode: bool = True
    demo_veto_window_seconds: int | None = 90
    quiet_hours_enabled: bool = True  # false = ignore policies' quiet hours (e.g. testing at night)
    mock_callback_delay_seconds: float = 1.0
    # Georgian voice in/out (ported from Ojakhi): on when an OpenAI key is set; VOICE_ENABLED=false turns it off.
    voice_enabled: bool = True
    voice_stt_model: str = "gpt-4o-transcribe"
    voice_tts_model: str = "gpt-4o-mini-tts"
    voice_tts_voice: str = "coral"
    # Spoken replies on the spender page. auto = Gemini when GEMINI_API_KEY is set, else off. Speech-to-text stays OpenAI.
    tts_provider: str = "auto"  # auto | gemini | off
    gemini_api_key: str | None = None
    gemini_tts_model: str = "gemini-3.8-flash-tts"  # faster, lighter: gemini-3.8-flash-lite-tts
    gemini_tts_voice: str = "Sulafat"  # one fixed voice for every chunk, so it never changes mid-reply
    gemini_tts_temperature: float = 0.3  # low = steadier delivery from chunk to chunk
    # Mic input (speech-to-text). auto = Gemini when GEMINI_API_KEY is set, else OpenAI (gpt-4o-transcribe).
    stt_provider: str = "auto"  # auto | gemini | openai
    gemini_stt_model: str = "gemini-3.8-flash"
    # AI scam review of spender messages: a secondary, escalate-only signal (agent/scam_review.py).
    # auto = on with a real LLM provider, off with the fake one. Empty model/effort = same as the shopping agent.
    firewall_ai: str = "auto"  # auto | on | off
    firewall_ai_model: str | None = None
    firewall_ai_reasoning_effort: str | None = None
    timezone: str = "Asia/Tbilisi"

    @property
    def keys_path(self) -> Path:
        p = Path(self.keys_dir)
        return p if p.is_absolute() else ROOT / p

    @property
    def data_path(self) -> Path:
        p = Path(self.data_dir)
        return p if p.is_absolute() else ROOT / p

    @property
    def catalog_path(self) -> Path:
        p = Path(self.catalog_dir)
        return p if p.is_absolute() else ROOT / p

    @property
    def seed_path(self) -> Path:
        p = Path(self.seed_file)
        return p if p.is_absolute() else ROOT / p


@lru_cache
def get_settings() -> Settings:
    return Settings()

"""Configuration module — loads all API keys and settings from .env."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


# Load .env from project root (2 levels up from this file)
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
load_dotenv(_PROJECT_ROOT / ".env")


def _required(key: str) -> str:
    """Get a required env var or raise."""
    value = os.environ.get(key)
    if not value:
        raise RuntimeError(
            f"Missing required environment variable: {key}. "
            f"Make sure it's set in {_PROJECT_ROOT / '.env'}"
        )
    return value


def _optional(key: str, default: str = "") -> str:
    """Get an optional env var with a fallback."""
    return os.environ.get(key, default)


def _gemini_api_key() -> str:
    """Gemini key — accepts GOOGLE_API_KEY or GEMINI_API_KEY."""
    for key in ("GOOGLE_API_KEY", "GEMINI_API_KEY"):
        value = os.environ.get(key)
        if value:
            return value
    raise RuntimeError(
        f"Missing required environment variable: GEMINI_API_KEY "
        f"(or GOOGLE_API_KEY). Make sure it's set in {_PROJECT_ROOT / '.env'}"
    )


@dataclass(frozen=True)
class Config:
    """Immutable configuration container for SENSEI."""

    # --- LiveKit ---
    livekit_url: str = field(default_factory=lambda: _required("LIVEKIT_URL"))
    livekit_api_key: str = field(default_factory=lambda: _required("LIVEKIT_API_KEY"))
    livekit_api_secret: str = field(default_factory=lambda: _required("LIVEKIT_API_SECRET"))

    # --- Gemini (Antigravity models — primary LLM) ---
    gemini_api_key: str = field(default_factory=_gemini_api_key)
    gemini_model: str = field(default="gemini-3.6-flash")

    # --- Groq (optional fallback / STT) ---
    groq_api_key: str = field(default_factory=lambda: _optional("GROQ_API_KEY", ""))
    groq_model: str = field(default="llama-3.1-8b-instant")

    # --- Sarvam AI (unused — kept for legacy compatibility) ---
    sarvam_api_key: str = field(default_factory=lambda: _optional("SARVAM_API_KEY", ""))

    # --- ElevenLabs ---
    elevenlabs_api_key: str = field(default_factory=lambda: _required("ELEVENLABS_API_KEY"))

    # --- Proactive agent ---
    # Comma-separated stock tickers to monitor (e.g. "AAPL,GOOGL,TSLA,MSFT")
    stock_watchlist: str = field(default_factory=lambda: _optional("SENSEI_STOCK_WATCHLIST", "AAPL,GOOGL,TSLA,MSFT"))
    # Enable weather alerts ("true" / "false") — default OFF because geo-IP services
    # are frequently blocked on corporate/Windows networks
    weather_alerts_enabled: bool = field(default_factory=lambda: _optional("SENSEI_WEATHER_ALERTS", "false").lower() == "true")

    # --- Optional / future ---
    google_tts_credentials: str = field(default_factory=lambda: _optional("GOOGLE_TTS_CREDENTIALS"))
    livekit_ws_url: str = field(default_factory=lambda: _optional("LIVEKIT_WS_URL", ""))


# Singleton — load once, use everywhere
cfg = Config()

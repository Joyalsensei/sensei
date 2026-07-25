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


@dataclass(frozen=True)
class Config:
    """Immutable configuration container for SENSEI."""

    # --- LiveKit ---
    livekit_url: str = field(default_factory=lambda: _required("LIVEKIT_URL"))
    livekit_api_key: str = field(default_factory=lambda: _required("LIVEKIT_API_KEY"))
    livekit_api_secret: str = field(default_factory=lambda: _required("LIVEKIT_API_SECRET"))

    # --- Gemini (fallback) ---
    gemini_api_key: str = field(default_factory=lambda: _optional("GEMINI_API_KEY", ""))
    gemini_model: str = field(default="gemini-2.0-flash")

    # --- Groq ---
    groq_api_key: str = field(default_factory=lambda: _required("GROQ_API_KEY"))
    groq_model: str = field(default="llama-3.1-8b-instant")

    # --- Sarvam AI ---
    sarvam_api_key: str = field(default_factory=lambda: _required("SARVAM_API_KEY"))

    # --- ElevenLabs ---
    elevenlabs_api_key: str = field(default_factory=lambda: _required("ELEVENLABS_API_KEY"))

    # --- Optional / future ---
    google_tts_credentials: str = field(default_factory=lambda: _optional("GOOGLE_TTS_CREDENTIALS"))
    livekit_ws_url: str = field(default_factory=lambda: _optional("LIVEKIT_WS_URL", ""))


# Singleton — load once, use everywhere
cfg = Config()

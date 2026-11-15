"""Configuration module — loads all API keys and settings from .env."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


# Load .env from project root (2 levels up from this file).
# override=True: .env always wins over any pre-existing environment variables,
# so a stale shell/Windows env var can never silently shadow the config file.
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
load_dotenv(_PROJECT_ROOT / ".env", override=True)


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


def _thinking_level() -> str | None:
    """Internal scratchpad — Gemini silent reasoning level.

    ``SENSEI_THINKING_LEVEL`` accepts ``minimal`` (fastest), ``low``, or
    ``high``; empty / ``off`` disables the scratchpad. Defaults to
    ``minimal`` so SENSEI reasons silently before answering (Phase 4) without
    a noticeable latency hit. Gemini 3 models only — non-Gemini-3 fallbacks
    (e.g. ``gemini-flash-latest``) keep their default behaviour, since the
    LiveKit plugin rejects ``thinking_level`` for them.
    """
    raw = os.environ.get("SENSEI_THINKING_LEVEL", "minimal").strip().lower()
    if raw in ("", "off", "none", "false", "0"):
        return None
    if raw not in ("minimal", "low", "high"):
        return "minimal"
    return raw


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
    # Primary model — overridable via GEMINI_MODEL in .env. Free-tier quota
    # is ~5 requests/minute per model, so the guard rotates across the chain
    # and cycles models back in once each one's per-minute window resets.
    gemini_model: str = field(default_factory=lambda: _optional("GEMINI_MODEL", "gemini-3.6-flash"))
    # Comma-separated fallback models — SENSEI rotates to these automatically
    # when the current model's quota is exhausted. NOTE: entries below were
    # verified to exist (gemini-2.5-flash was dropped — it now returns 404);
    # any that are themselves rate-limited (429) get parked automatically by
    # the guard until their per-minute window resets.
    gemini_fallback_models: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            m.strip()
            for m in _optional(
                "GEMINI_FALLBACK_MODELS",
                "gemini-3.5-flash,gemini-3-flash-preview,gemini-3.1-flash-lite,"
                "gemini-3.5-flash-lite,gemini-flash-latest",
            ).split(",")
            if m.strip()
        )
    )
    # Internal scratchpad — silent reasoning before SENSEI answers (Phase 4).
    # The LiveKit google plugin streams Gemini's thinking parts and drops them
    # before they reach the spoken stream, so reasoning is invisible by design.
    sensei_thinking_level: str | None = field(default_factory=_thinking_level)

    # --- Groq (optional LLM fallback + STT) ---
    groq_api_key: str = field(default_factory=lambda: _optional("GROQ_API_KEY", ""))
    groq_model: str = field(default="openai/gpt-oss-120b")
    # Groq LLM models used as a cross-provider fallback when Gemini is
    # exhausted.  Each model has its own RPM/TPM bucket on Groq's free
    # tier, so more models = more headroom.  Set groq_llm_model to empty
    # to disable the Groq fallback entirely.
    #
    # These must be ids Groq still serves: the free-tier text models are
    # gpt-oss-120b, gpt-oss-20b and qwen3.8-27b.  The old defaults
    # (llama-3.1-8b-instant, qwen3.6-27b) now answer 404 model_not_found, so
    # this tier silently did nothing while Gemini's quota was exhausted.
    groq_llm_model: str = field(
        default_factory=lambda: _optional("GROQ_LLM_MODEL", "openai/gpt-oss-120b")
    )
    # Comma-separated additional Groq models tried after groq_llm_model.
    # Rotated on 429 just like the Gemini chain.
    groq_llm_fallback_models: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            m.strip()
            for m in _optional(
                "GROQ_LLM_FALLBACK_MODELS",
                "openai/gpt-oss-20b,qwen/qwen3.8-27b",
            ).split(",")
            if m.strip()
        )
    )
    # Comma-separated Whisper models for speech-to-text. Groq's free tier caps
    # ~20 requests/minute *per model*; FallbackSTT rotates across these (each
    # has its own quota bucket) and parks a 429'd model until its window
    # resets, so SENSEI never goes deaf mid-conversation.
    groq_stt_models: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            m.strip()
            for m in _optional(
                "GROQ_STT_MODELS", "whisper-large-v3,whisper-large-v3-turbo"
            ).split(",")
            if m.strip()
        )
    )
    # Local faster-whisper model used as the deaf-proof tier when every Groq
    # Whisper model is rate-limited or down: "tiny" / "base" / "small"
    # (offline, free). Empty / "off" disables it. The model downloads once
    # on first use (~75 MB for tiny) and is skipped automatically when free
    # RAM is low — like the local TTS tiers, this is a fair-weather backup.
    sensei_stt_local_model: str = field(
        default_factory=lambda: _optional("SENSEI_STT_LOCAL_MODEL", "tiny").strip().lower()
    )

    # --- Sarvam AI (unused — kept for legacy compatibility) ---
    sarvam_api_key: str = field(default_factory=lambda: _optional("SARVAM_API_KEY", ""))

    # --- ElevenLabs (optional — the voice ladder skips it when empty) ---
    elevenlabs_api_key: str = field(default_factory=lambda: _optional("ELEVENLABS_API_KEY", ""))

    # --- Proactive agent ---
    # Comma-separated stock tickers to monitor (e.g. "AAPL,GOOGL,TSLA,MSFT")
    stock_watchlist: str = field(default_factory=lambda: _optional("SENSEI_STOCK_WATCHLIST", "AAPL,GOOGL,TSLA,MSFT"))
    # Enable weather alerts ("true" / "false") — default OFF because geo-IP services
    # are frequently blocked on corporate/Windows networks
    weather_alerts_enabled: bool = field(default_factory=lambda: _optional("SENSEI_WEATHER_ALERTS", "false").lower() == "true")

    # --- FRIDAY Steps 1+2: background standby + wake word ---
    # Custom-trained "SENSEI" openWakeWord model (.onnx). Defaults to
    # models/sensei.onnx next to the project; empty/unset means wake-by-name
    # is disabled until the model is trained (openWakeWord Colab) or another
    # path is provided — Caps Lock still works.
    sensei_wake_model: str = field(
        default_factory=lambda: _optional(
            "SENSEI_WAKE_MODEL", str(_PROJECT_ROOT / "models" / "sensei.onnx")
        )
    )
    # openWakeWord detection threshold (0..1). Lower = more sensitive but more
    # false wakes; the default is a good middle ground for a name model.
    sensei_wake_threshold: float = field(
        default_factory=lambda: float(_optional("SENSEI_WAKE_THRESHOLD", "0.5"))
    )
    # Optional mic device for the wake listener (name fragment or index, as
    # accepted by sounddevice). Empty = system default input device.
    sensei_wake_device: str = field(default_factory=lambda: _optional("SENSEI_WAKE_DEVICE", ""))
    # Idle minutes before the *agent* ends a session on its own (silence →
    # back to ambient). The standby spawns the agent with this value; the
    # agent's watchdog reads the env var directly, so manual
    # `sensei-agent console` stays at 0 (runs until Ctrl+C) regardless.
    # 0 disables the auto-end entirely.
    sensei_session_idle_minutes: float = field(
        default_factory=lambda: float(_optional("SENSEI_SESSION_IDLE_MINUTES", "5") or 0)
    )
    # Caps Lock hold duration (seconds) that enters/exits Quiet mode.
    sensei_quiet_hold_seconds: float = field(
        default_factory=lambda: float(_optional("SENSEI_QUIET_HOLD_SECONDS", "2.0") or 2.0)
    )

    # --- OpenRouter (optional — free cloud LLM fallback) ---
    openrouter_api_key: str = field(default_factory=lambda: _optional("OPENROUTER_API_KEY", ""))
    # Primary free model — use the :free suffix for zero-cost models.
    # Full catalog at https://openrouter.ai/collections/free-models
    openrouter_model: str = field(
        default_factory=lambda: _optional("OPENROUTER_MODEL", "openai/gpt-oss-20b:free")
    )
    # Comma-separated fallback models — rotated on 429 like Gemini/Groq.
    openrouter_fallback_models: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            m.strip()
            for m in _optional(
                "OPENROUTER_FALLBACK_MODELS",
                "nvidia/nemotron-3-nano-30b-a3b:free,"
                "nvidia/nemotron-nano-9b-v2:free,"
                "google/gemma-4-26b-a4b-it:free",
            ).split(",")
            if m.strip()
        )
    )

    # --- Local inference engine (Ollama / any OpenAI-compatible server) ---
    # "auto" probes the base URL once at boot and uses the local engine only
    # if it answers; "off" disables it; "on" requires it (logs loudly when
    # unreachable). Local engines are appended AFTER the cloud chain, so they
    # act as a free offline floor when every cloud quota is exhausted.
    sensei_local_engine: str = field(
        default_factory=lambda: _optional("SENSEI_LOCAL_ENGINE", "auto").strip().lower()
    )
    # Any server that speaks the OpenAI chat-completions API works here:
    # Ollama (/v1), LM Studio, llama.cpp server, vLLM.
    local_engine_base_url: str = field(
        default_factory=lambda: _optional(
            "SENSEI_LOCAL_ENGINE_URL", "http://127.0.0.1:11434/v1"
        ).strip()
    )
    # Empty = auto-pick the first model the server advertises.
    local_engine_model: str = field(
        default_factory=lambda: _optional("SENSEI_LOCAL_ENGINE_MODEL", "").strip()
    )
    local_engine_api_key: str = field(
        default_factory=lambda: _optional("SENSEI_LOCAL_ENGINE_KEY", "local")
    )

    # --- Background memory extraction ---
    # When on, every finished exchange is handed to a worker thread that pulls
    # out durable facts on its own — SENSEI no longer has to remember to call
    # store_memory(). Runs off the voice loop, so it never adds turn latency.
    sensei_memory_extraction: bool = field(
        default_factory=lambda: _optional("SENSEI_MEMORY_EXTRACTION", "on").strip().lower()
        not in ("0", "off", "false", "no")
    )
    # Cheap, fast model for extraction — it only ever writes short fact lists.
    memory_extraction_model: str = field(
        default_factory=lambda: _optional(
            "SENSEI_MEMORY_EXTRACTION_MODEL", "gemini-3.1-flash-lite"
        ).strip()
    )
    # Turns shorter than this are skipped ("ok", "thanks", "do it").
    memory_extraction_min_chars: int = field(
        default_factory=lambda: int(_optional("SENSEI_MEMORY_EXTRACTION_MIN_CHARS", "24") or 24)
    )

    # --- Skills (SKILL.md procedures loaded on demand) ---
    # Directory of SKILL.md folders. Defaults to the notes folder next to the
    # memory DB so skills travel with the rest of the user's data.
    sensei_skills_dir: str = field(
        default_factory=lambda: _optional(
            "SENSEI_SKILLS_DIR",
            str(Path.home() / "Documents" / "sensei_notes" / "skills"),
        )
    )

    # --- Scheduler (cron / interval / once) ---
    sensei_scheduler_enabled: bool = field(
        default_factory=lambda: _optional("SENSEI_SCHEDULER", "on").strip().lower()
        not in ("0", "off", "false", "no")
    )

    # --- Traces (local turn/tool log for the HUD and prompt tuning) ---
    sensei_traces_enabled: bool = field(
        default_factory=lambda: _optional("SENSEI_TRACES", "on").strip().lower()
        not in ("0", "off", "false", "no")
    )

    # --- Optional / future ---
    google_tts_credentials: str = field(default_factory=lambda: _optional("GOOGLE_TTS_CREDENTIALS"))
    livekit_ws_url: str = field(default_factory=lambda: _optional("LIVEKIT_WS_URL", ""))


# Singleton — load once, use everywhere
cfg = Config()

"""Quota-aware STT wrapper — rotates Groq Whisper models on 429 rate limits.

Groq's free tier caps each Whisper model at ~20 speech-to-text requests per
minute. When the active model's per-minute budget is spent, transcription
fails with HTTP 429 and SENSEI goes deaf mid-conversation. ``FallbackSTT``
mirrors the LLM quota guard (:mod:`sensei.llm_guard`): it parks the exhausted
model for ~60s and sends the *same* audio to the next model.

``whisper-large-v3`` and ``whisper-large-v3-turbo`` have **separate** quota
buckets on Groq (limits apply per model ID), so rotating between them roughly
doubles the usable headroom — and each model comes back into rotation once its
per-minute window resets, so a long conversation never permanently loses one.

The Agent pipeline sees this as a normal non-streaming ``stt.STT``
(``streaming=False``): LiveKit wraps it in a ``StreamAdapter`` automatically,
segments are cut by VAD, and each one is transcribed here with model rotation.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor

from livekit.agents import stt as lk_stt
from livekit.agents.types import (
    APIConnectOptions,
    DEFAULT_API_CONNECT_OPTIONS,
    NOT_GIVEN,
    NotGivenOr,
)
from livekit.agents.utils import AudioBuffer, is_given

from sensei.llm_guard import (
    _DEFAULT_COOLDOWN_SECONDS,
    _cooldown_for_error,
    _is_quota_error,
)

logger = logging.getLogger(__name__)

# Groq Whisper STT models — each has its own rate-limit bucket. Order matters:
# the first healthy model is preferred, and the chain is scanned cyclically.
_DEFAULT_MODELS = ("whisper-large-v3", "whisper-large-v3-turbo")

# Dedicated worker pool so STT transcription never queues behind the (long,
# CPU-bound) Pocket/Kokoro TTS generations that share asyncio's default
# executor on this slow machine.
_STT_THREAD_POOL_SIZE = 2


class FallbackSTT(lk_stt.STT):
    """Non-streaming STT that rotates across Groq Whisper models on 429.

    ``recognize()`` transcribes through the current model; on a rate limit the
    model is parked for ~60s and the same audio is retried on the next model.
    If every model is cooling down, the last error propagates — the session
    logs it and waits for the next speech segment rather than crashing.
    """

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.groq.com/openai/v1",
        models: Sequence[str] = _DEFAULT_MODELS,
        timeout: float = 30.0,
    ) -> None:
        # Lazy import: the openai SDK is only needed when actually transcribing.
        import openai

        super().__init__(
            capabilities=lk_stt.STTCapabilities(
                streaming=False,
                interim_results=False,
            )
        )
        self._models: list[str] = [m.strip() for m in models if m.strip()]
        if not self._models:
            raise ValueError(
                "FallbackSTT: no Groq Whisper models configured — set "
                "GROQ_STT_MODELS in .env"
            )
        self._cooldown_until: list[float] = [0.0] * len(self._models)
        self._index = 0
        self._client = openai.OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
        )
        self._executor = ThreadPoolExecutor(
            max_workers=_STT_THREAD_POOL_SIZE,
            thread_name_prefix="sensei-stt",
        )
        logger.info(
            "FallbackSTT active — Groq Whisper model chain: %s",
            ", ".join(self._models),
        )

    @property
    def models(self) -> tuple[str, ...]:
        """The model chain in rotation order."""
        return tuple(self._models)

    # -- rotation machinery ------------------------------------------------

    def _park_current(self, exc: BaseException | None) -> None:
        """Park the current model until its cooldown expires.

        Monotonic (``max``): a longer cooldown is never downgraded by a later
        re-park, so an exhausted model stays parked for at least its window.
        """
        delay = _cooldown_for_error(exc)
        self._cooldown_until[self._index] = max(
            self._cooldown_until[self._index], time.monotonic() + delay
        )
        logger.warning(
            "STT model %s rate-limited — parked for %.0fs, rotating",
            self._models[self._index],
            delay if delay != float("inf") else _DEFAULT_COOLDOWN_SECONDS,
        )

    def _pick_available(self, exc: BaseException | None = None) -> int | None:
        """Park the current model (if ``exc`` given), then pick the next index.

        Scans the chain cyclically from the current index, skipping models
        still in cooldown. On a fresh call with no ``exc`` it returns the
        current model when healthy, otherwise wraps to the next eligible one
        (so an exhausted model is given a full minute to recover). Returns
        ``None`` when every model is currently cooling down.
        """
        if exc is not None:
            self._park_current(exc)
        now = time.monotonic()
        n = len(self._models)
        for offset in range(n):
            idx = (self._index + offset) % n
            if self._cooldown_until[idx] <= now:
                self._index = idx
                return idx
        return None

    # -- STT interface ------------------------------------------------------

    async def _recognize_impl(
        self,
        buffer: AudioBuffer,
        *,
        language: NotGivenOr[str] = NOT_GIVEN,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
    ) -> lk_stt.SpeechEvent:
        """Transcribe audio, rotating to the next model on a 429.

        The base ``recognize()`` (inherited) wraps this with the standard
        retry/metrics handling; each attempt here is a single REST call and
        rotation *is* the retry. If every model is cooling down, the last
        error is re-raised — the session logs it and waits for the next
        speech segment.
        """
        lang = str(language) if is_given(language) else None
        loop = asyncio.get_running_loop()
        last_exc: BaseException | None = None
        attempts = 0
        while attempts < len(self._models):
            idx = self._pick_available()
            if idx is None:
                # All models cooling — cycle through them so each gets exactly
                # one shot (one of them may have just recovered its window).
                idx = (self._index + attempts) % len(self._models)
            attempts += 1
            try:
                text = await loop.run_in_executor(
                    self._executor,
                    self._transcribe,
                    self._models[idx],
                    buffer,
                    lang,
                )
                return lk_stt.SpeechEvent(
                    type=lk_stt.SpeechEventType.FINAL_TRANSCRIPT,
                    alternatives=[
                        lk_stt.SpeechData(text=text, language=lang or "en"),
                    ],
                )
            except Exception as exc:
                last_exc = exc
                if not _is_quota_error(exc):
                    raise
                self._park_current(exc)
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("STT: no Groq Whisper models configured")

    def _transcribe(
        self, model: str, buffer: AudioBuffer, language: str | None
    ) -> str:
        """One Groq Whisper REST call (sync — run in a worker thread)."""
        kwargs: dict[str, object] = {}
        if language:
            kwargs["language"] = language
        resp = self._client.audio.transcriptions.create(
            model=model,
            file=("speech.wav", buffer.to_wav_bytes(), "audio/wav"),
            **kwargs,
        )
        text = getattr(resp, "text", "") or ""
        return text.strip()

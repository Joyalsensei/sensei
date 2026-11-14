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
import hashlib
import logging
import time
from collections import OrderedDict
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor

from livekit.agents import APIConnectionError, stt as lk_stt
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
_STT_THREAD_POOL_SIZE = 4

# Deaf-proof tier: local faster-whisper, used only when EVERY Groq model is
# down. RAM-gated like the local TTS tiers — tiny int8 needs ~300-400 MB, so
# it must never be loaded into an already-starved 4 GB machine.
_LOCAL_STT_MIN_FREE_MB = 800
_VALID_LOCAL_MODELS = ("tiny", "base", "small")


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
        timeout: float = 15.0,
        local_model: str = "",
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
        # Local deaf-proof tier (faster-whisper, offline). Loaded lazily on
        # first use — never at boot — and RAM-gated. Disabled when the env
        # knob is empty/off or names an unknown size.
        self._local_name = (local_model or "").strip().lower()
        if self._local_name in ("", "off", "none", "false", "0"):
            self._local_name = ""
        elif self._local_name not in _VALID_LOCAL_MODELS:
            logger.warning(
                "Unknown SENSEI_STT_LOCAL_MODEL %r — local STT disabled "
                "(use one of %s)",
                local_model,
                ", ".join(_VALID_LOCAL_MODELS),
            )
            self._local_name = ""
        self._local_engine = None  # faster_whisper.WhisperModel — lazy
        # In-session transcript cache (sha1 of the wav bytes → text). Repeats
        # of the same phrase within a session skip Groq entirely — a free
        # "repeat listener" that saves quota on words SENSEI says back or the
        # user repeats. LRU, hard-capped.
        self._cache: OrderedDict[str, str] = OrderedDict()
        self._cache_max = 128
        logger.info(
            "FallbackSTT active — Groq Whisper model chain: %s%s",
            ", ".join(self._models),
            f" + local faster-whisper '{self._local_name}' (RAM-gated)"
            if self._local_name
            else "",
        )

    @property
    def models(self) -> tuple[str, ...]:
        """The model chain in rotation order."""
        return tuple(self._models)

    @property
    def local_model(self) -> str:
        """The configured local faster-whisper model ("" = disabled)."""
        return self._local_name

    def _cache_put(self, key: str | None, text: str) -> None:
        """Store a transcript under its audio hash (LRU, capped)."""
        if not key or not text:
            return
        self._cache[key] = text
        self._cache.move_to_end(key)
        while len(self._cache) > self._cache_max:
            self._cache.popitem(last=False)

    def _local_enabled(self) -> bool:
        """True when the local tier is configured AND there is RAM to spare.

        Mirrors the local-TTS guard: on this 4 GB laptop a loaded Whisper
        model on top of Chrome/torch is how machines die with "paging file
        is too small". When free RAM is low the tier reports disabled so the
        caller keeps whatever error Groq gave instead of crashing the turn.
        """
        if not self._local_name:
            return False
        try:
            import psutil

            free_mb = psutil.virtual_memory().available / (1024 * 1024)
            if free_mb < _LOCAL_STT_MIN_FREE_MB:
                logger.warning(
                    "Local STT skipped — only %.0f MB free (< %d MB required)",
                    free_mb,
                    _LOCAL_STT_MIN_FREE_MB,
                )
                return False
        except Exception:
            pass  # psutil unavailable — assume there is room
        return True

    def _transcribe_local(self, buffer: AudioBuffer) -> str:
        """One local faster-whisper transcription (sync — worker thread).

        Loads the model on first use (downloads once, ~75 MB for tiny) and
        keeps it resident for the session. int8 + CPU keeps the footprint
        small enough for the RAM gate above.
        """
        import tempfile

        from faster_whisper import WhisperModel

        if self._local_engine is None:
            self._local_engine = WhisperModel(
                self._local_name, device="cpu", compute_type="int8"
            )
            logger.info("Local faster-whisper model '%s' loaded", self._local_name)
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", suffix=".wav", delete=False
            ) as fh:
                fh.write(buffer.to_wav_bytes())
                tmp_path = fh.name
            segments, _info = self._local_engine.transcribe(
                tmp_path, beam_size=1, vad_filter=True
            )
            text = " ".join(seg.text.strip() for seg in segments).strip()
            return text
        finally:
            if tmp_path:
                import os

                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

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

        # Cache hit: the exact same audio bytes were transcribed earlier this
        # session — return the transcript without spending any Groq quota.
        cache_key: str | None = None
        try:
            cache_key = hashlib.sha1(buffer.to_wav_bytes()).hexdigest()
            cached = self._cache.get(cache_key)
            if cached:
                self._cache.move_to_end(cache_key)
                logger.debug("STT cache hit — %r", cached[:60])
                return lk_stt.SpeechEvent(
                    type=lk_stt.SpeechEventType.FINAL_TRANSCRIPT,
                    alternatives=[
                        lk_stt.SpeechData(text=cached, language=lang or "en"),
                    ],
                )
        except Exception:
            cache_key = None  # buffer/audio issue — just transcribe normally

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
                self._cache_put(cache_key, text)
                return lk_stt.SpeechEvent(
                    type=lk_stt.SpeechEventType.FINAL_TRANSCRIPT,
                    alternatives=[
                        lk_stt.SpeechData(text=text, language=lang or "en"),
                    ],
                )
            except Exception as exc:
                last_exc = exc
                if _is_quota_error(exc):
                    self._park_current(exc)
                else:
                    # Not a quota issue (outage / 5xx / bad audio) — move to
                    # the next model without parking this one; a full Groq
                    # outage cycles the chain once then falls to the local
                    # tier below instead of killing the turn immediately.
                    logger.warning(
                        "STT model %s failed (%s) — trying the next model",
                        self._models[idx],
                        exc,
                    )

        # Every Groq model failed — deaf-proof tier: one local faster-whisper
        # attempt (offline, free, RAM-gated). If that fails too, the last
        # Groq error propagates and the session waits for the next segment.
        if self._local_enabled():
            try:
                text = await loop.run_in_executor(
                    self._executor, self._transcribe_local, buffer
                )
                if text:
                    logger.info(
                        "Local faster-whisper STT used — all Groq models unavailable"
                    )
                    self._cache_put(cache_key, text)
                    return lk_stt.SpeechEvent(
                        type=lk_stt.SpeechEventType.FINAL_TRANSCRIPT,
                        alternatives=[
                            lk_stt.SpeechData(text=text, language=lang or "en"),
                        ],
                    )
            except Exception as exc:
                logger.warning("Local STT fallback failed: %s", exc)
                last_exc = exc
        # Every provider is unreachable (laptop offline, total Groq outage, no
        # local model). Raise LiveKit's OWN connection error instead of the raw
        # provider exception: the recognition pump (`_stt_pump`) only retries
        # APIError and lets anything else stop the stream for the rest of the
        # session — which is how one DNS blip left SENSEI permanently deaf.
        # APIConnectionError is retried with backoff, so hearing comes back.
        if last_exc is not None:
            raise APIConnectionError(
                f"STT: all providers unreachable ({last_exc})"
            ) from last_exc
        raise RuntimeError("STT: no Whisper models available")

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

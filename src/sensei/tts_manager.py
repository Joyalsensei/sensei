"""TTS manager — routes short phrases to local TTS, longer text to ElevenLabs.

Architecture::

    SenseiTTS  (implements livekit.agents.tts.TTS)
      ├── short text (≤50 chars)  ──→  Pyttsx3TTS (local, zero-cost)
      ├── long text                ──→  ElevenLabs TTS (high-quality)
      └── fallback on failure      ──→  swap engines

This saves ElevenLabs quota for substantive responses while keeping quick
acknowledgments instant and free.
"""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile
import wave

from livekit.agents import tts as lk_tts
from livekit.agents.types import APIConnectOptions, DEFAULT_API_CONNECT_OPTIONS

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
_SHORT_PHRASE_MAX_CHARS = 50          # ≤ this → local TTS
_TTS_SAMPLE_RATE = 22050              # pyttsx3 default
_TTS_NUM_CHANNELS = 1
_TTS_SAMPLE_WIDTH = 2                 # 16-bit


# ---------------------------------------------------------------------------
# Pyttsx3 chunked stream
# ---------------------------------------------------------------------------

class Pyttsx3ChunkedStream(lk_tts.ChunkedStream):
    """ChunkedStream that synthesises text via pyttsx3 → WAV → AudioFrame."""

    async def _run(self, output_emitter: lk_tts.AudioEmitter) -> None:
        """Generate audio with pyttsx3 and push frames to the emitter."""
        import pyttsx3  # lazy import — only used for fallback

        text = self._input_text

        # ── Synthesize to a temporary WAV file ──────────────────────────
        tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        try:
            tmp_path = tmp.name
            tmp.close()

            # pyttsx3 calls run in a thread because it's blocking
            loop = asyncio.get_running_loop()

            def _synth() -> None:
                engine = pyttsx3.init(driverName="sapi5")
                engine.setProperty("rate", 180)
                engine.setProperty("volume", 0.9)
                engine.save_to_file(text, tmp_path)
                engine.runAndWait()
                engine.stop()

            await loop.run_in_executor(None, _synth)

            # ── Read WAV data ───────────────────────────────────────────
            with wave.open(tmp_path, "rb") as wf:
                sample_rate = wf.getframerate()
                frames = wf.readframes(wf.getnframes())

            if not frames:
                logger.warning("Pyttsx3TTS produced empty audio for: %r", text)
                return

            # ── Push raw PCM frames ─────────────────────────────────────
            output_emitter.initialize(
                request_id=self._request_id,
                sample_rate=sample_rate,
                num_channels=_TTS_NUM_CHANNELS,
                mime_type="audio/L16",          # raw 16-bit linear PCM
                stream=False,
            )
            output_emitter.push(frames)
            output_emitter.end_input()

        except Exception:
            logger.exception("Pyttsx3TTS synthesis failed")
            raise
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Pyttsx3 TTS (local)
# ---------------------------------------------------------------------------

class Pyttsx3TTS(lk_tts.TTS):
    """Zero-cost local TTS using the system SAPI5 engine (Windows).

    Useful as a fallback when cloud TTS is unavailable, or for very short
    utterances where latency matters most.
    """

    def __init__(self) -> None:
        super().__init__(
            capabilities=lk_tts.TTSCapabilities(streaming=False),
            sample_rate=_TTS_SAMPLE_RATE,
            num_channels=_TTS_NUM_CHANNELS,
        )

    def synthesize(
        self,
        text: str,
        *,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
    ) -> lk_tts.ChunkedStream:
        return Pyttsx3ChunkedStream(
            tts=self,
            input_text=text,
            conn_options=conn_options,
        )

    def stream(
        self,
        *,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
    ) -> lk_tts.SynthesizeStream:
        raise NotImplementedError("Pyttsx3TTS does not support streaming")


# ---------------------------------------------------------------------------
# Routing TTS — short → local, long → ElevenLabs
# ---------------------------------------------------------------------------

class SenseiTTS(lk_tts.TTS):
    """TTS router that chooses the engine based on utterance length.

    * Short phrases (≤ *short_phrase_max* chars) are sent to
      *short_tts* (default: :class:`Pyttsx3TTS`).
    * Longer text is sent to *long_tts* (default: ElevenLabs).
    * If the chosen engine fails, the other is tried as fallback.
    * Streaming (for real-time LLM output) always goes to *long_tts*.
    """

    def __init__(
        self,
        long_tts: lk_tts.TTS,
        short_tts: lk_tts.TTS | None = None,
        short_phrase_max: int = _SHORT_PHRASE_MAX_CHARS,
    ) -> None:
        self._long_tts = long_tts
        self._short_tts = short_tts or Pyttsx3TTS()
        self._short_phrase_max = short_phrase_max

        # Advertise the capabilities of the *long* engine (primary)
        super().__init__(
            capabilities=long_tts.capabilities,
            sample_rate=long_tts.sample_rate,
            num_channels=long_tts.num_channels,
        )

    # ── Properties ──────────────────────────────────────────────────────

    @property
    def short_tts(self) -> lk_tts.TTS:
        return self._short_tts

    @property
    def long_tts(self) -> lk_tts.TTS:
        return self._long_tts

    # ── Synthesize (one-off) ────────────────────────────────────────────

    def synthesize(
        self,
        text: str,
        *,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
    ) -> lk_tts.ChunkedStream:
        if len(text) <= self._short_phrase_max:
            logger.debug("Routing short phrase (%d chars) to local TTS", len(text))
            return self._try_with_fallback(
                primary=self._short_tts,
                fallback=self._long_tts,
                text=text,
                conn_options=conn_options,
            )
        logger.debug("Routing long phrase (%d chars) to ElevenLabs", len(text))
        return self._try_with_fallback(
            primary=self._long_tts,
            fallback=self._short_tts,
            text=text,
            conn_options=conn_options,
        )

    # ── Stream (real-time LLM output) ──────────────────────────────────

    def stream(
        self,
        *,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
    ) -> lk_tts.SynthesizeStream:
        # Streaming is always handled by the high-quality engine
        return self._long_tts.stream(conn_options=conn_options)

    # ── Fallback helper ─────────────────────────────────────────────────

    @staticmethod
    def _try_with_fallback(
        primary: lk_tts.TTS,
        fallback: lk_tts.TTS,
        text: str,
        conn_options: APIConnectOptions,
    ) -> lk_tts.ChunkedStream:
        """Return a ChunkedStream that tries *primary*, then *fallback*."""
        return _FallbackChunkedStream(
            primary=primary,
            fallback=fallback,
            input_text=text,
            conn_options=conn_options,
        )


# ---------------------------------------------------------------------------
# Internal — ChunkedStream with engine fallback
# ---------------------------------------------------------------------------

class _FallbackChunkedStream(lk_tts.ChunkedStream):
    """A ChunkedStream that wraps two TTS engines for automatic fallback."""

    def __init__(
        self,
        primary: lk_tts.TTS,
        fallback: lk_tts.TTS,
        input_text: str,
        conn_options: APIConnectOptions,
    ) -> None:
        self._primary = primary
        self._fallback = fallback
        super().__init__(
            tts=primary,
            input_text=input_text,
            conn_options=conn_options,
        )

    async def _run(self, output_emitter: lk_tts.AudioEmitter) -> None:
        """Try primary engine; on failure, try fallback."""
        engines = [(self._primary, "primary"), (self._fallback, "fallback")]

        last_exc: Exception | None = None

        for engine, label in engines:
            try:
                stream = engine.synthesize(
                    self._input_text,
                    conn_options=self._conn_options,
                )
                async for audio in stream:
                    output_emitter.push(audio.frame.data)
                output_emitter.end_input()
                return  # success
            except Exception as exc:
                last_exc = exc
                logger.warning(
                    "%s TTS failed for %r: %s. %s",
                    label,
                    self._input_text,
                    exc,
                    "Trying fallback …" if label == "primary" else "No more engines.",
                )

        # Both engines failed — raise the last exception
        raise RuntimeError(
            f"All TTS engines failed for: {self._input_text!r}"
        ) from last_exc

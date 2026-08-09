"""TTS with automatic fallback — ElevenLabs primary, local pyttsx3 backup.

If the primary (ElevenLabs) engine fails — bad/expired key, out of quota,
network blip — SENSEI falls back to the Windows built-in SAPI5 voice so it
never goes completely silent (and never crashes the session).

Architecture::

    FallbackTTS
      ├── synthesize() → _FallbackChunkedStream
      │     ├── 1. try ElevenLabs
      │     └── 2. on failure → Pyttsx3TTS (local, zero-cost)
      └── stream()    → ElevenLabs directly (real-time LLM output)
"""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile
import uuid
import wave

from livekit.agents import tts as lk_tts
from livekit.agents.types import APIConnectOptions, DEFAULT_API_CONNECT_OPTIONS

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
_TTS_SAMPLE_RATE = 22050              # pyttsx3 default
_TTS_NUM_CHANNELS = 1


# ---------------------------------------------------------------------------
# Pyttsx3 chunked stream (local fallback)
# ---------------------------------------------------------------------------

class Pyttsx3ChunkedStream(lk_tts.ChunkedStream):
    """ChunkedStream that synthesises text via pyttsx3 → WAV → AudioFrame."""

    async def _run(self, output_emitter: lk_tts.AudioEmitter) -> None:
        """Generate audio with pyttsx3 and push frames to the emitter."""
        import pyttsx3  # lazy import — only used as fallback

        text = self._input_text

        # ── Synthesize to a temporary WAV file ──────────────────────────
        tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        try:
            tmp_path = tmp.name
            tmp.close()

            # pyttsx3 calls are blocking — run in a thread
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
            # Note: stream=False auto-starts a segment — no start_segment() call.
            output_emitter.initialize(
                request_id=uuid.uuid4().hex[:12],
                sample_rate=sample_rate,
                num_channels=_TTS_NUM_CHANNELS,
                mime_type="audio/pcm",          # raw 16-bit linear PCM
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
# Pyttsx3 TTS (local fallback engine)
# ---------------------------------------------------------------------------

class Pyttsx3TTS(lk_tts.TTS):
    """Zero-cost local TTS using the system SAPI5 engine (Windows)."""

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
# Fallback router — primary first, fallback on failure
# ---------------------------------------------------------------------------

class FallbackTTS(lk_tts.TTS):
    """TTS router that tries *primary* (ElevenLabs) and falls back to *fallback*.

    Parameters
    ----------
    primary : lk_tts.TTS
        The high-quality cloud engine (ElevenLabs).
    fallback : lk_tts.TTS
        The local engine used when *primary* fails (pyttsx3).
    """

    def __init__(self, primary: lk_tts.TTS, fallback: lk_tts.TTS) -> None:
        self._primary = primary
        self._fallback = fallback

        # Advertise the capabilities of the primary (cloud) engine
        super().__init__(
            capabilities=primary.capabilities,
            sample_rate=primary.sample_rate,
            num_channels=primary.num_channels,
        )

    @property
    def primary(self) -> lk_tts.TTS:
        return self._primary

    @property
    def fallback(self) -> lk_tts.TTS:
        return self._fallback

    def synthesize(
        self,
        text: str,
        *,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
    ) -> lk_tts.ChunkedStream:
        return _FallbackChunkedStream(
            primary=self._primary,
            fallback=self._fallback,
            input_text=text,
            conn_options=conn_options,
        )

    def stream(
        self,
        *,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
    ) -> lk_tts.SynthesizeStream:
        # Real-time streaming output — with fallback on failure
        return FallbackSynthesizeStream(
            primary=self._primary,
            fallback=self._fallback,
            conn_options=conn_options,
        )


# ---------------------------------------------------------------------------
# Streaming with engine fallback
# ---------------------------------------------------------------------------

class FallbackSynthesizeStream(lk_tts.SynthesizeStream):
    """SynthesizeStream that tries the primary engine, then the fallback.

    Text pushed into this stream is forwarded to the primary (cloud) engine
    in real time.  If the primary fails before producing any audio, the full
    buffered text is re-synthesised through the fallback (local) engine.
    """

    def __init__(
        self,
        primary: lk_tts.TTS,
        fallback: lk_tts.TTS,
        conn_options: APIConnectOptions,
    ) -> None:
        self._primary = primary
        self._fallback = fallback
        super().__init__(tts=primary, conn_options=conn_options)

    async def _run(self, output_emitter: lk_tts.AudioEmitter) -> None:
        buffered: list[str] = []
        emitter_started = False

        primary_stream = self._primary.stream(conn_options=self._conn_options)

        async def _feed_primary() -> None:
            """Forward our input text to the primary stream, buffering as we go."""
            try:
                async for chunk in self._input_ch:
                    if isinstance(chunk, str):
                        buffered.append(chunk)
                        primary_stream.push_text(chunk)
                    else:  # _FlushSentinel
                        primary_stream.flush()
            finally:
                primary_stream.end_input()

        feed_task = asyncio.create_task(_feed_primary())

        try:
            try:
                async for ev in primary_stream:
                    if not emitter_started:
                        frame = ev.frame
                        output_emitter.initialize(
                            request_id=uuid.uuid4().hex[:12],
                            sample_rate=frame.sample_rate,
                            num_channels=frame.num_channels,
                            mime_type="audio/pcm",
                            stream=True,
                        )
                        output_emitter.start_segment(
                            segment_id=uuid.uuid4().hex[:12]
                        )
                        emitter_started = True
                    output_emitter.push(bytes(ev.frame.data))
            except Exception as exc:
                full_text = "".join(buffered)
                if emitter_started:
                    # Partial audio already heard — don't retry mid-stream
                    logger.error(
                        "Primary streaming TTS failed mid-stream after partial audio: %s",
                        exc,
                    )
                    return
                if not full_text.strip():
                    raise
                logger.warning(
                    "Primary streaming TTS failed (%s) — trying local fallback …", exc
                )
                fb_stream = self._fallback.synthesize(
                    full_text,
                    conn_options=self._conn_options,
                )
                async for audio in fb_stream:
                    if not emitter_started:
                        frame = audio.frame
                        output_emitter.initialize(
                            request_id=uuid.uuid4().hex[:12],
                            sample_rate=frame.sample_rate,
                            num_channels=frame.num_channels,
                            mime_type="audio/pcm",
                            stream=False,
                        )
                        emitter_started = True
                    output_emitter.push(bytes(audio.frame.data))
        finally:
            if not feed_task.done():
                feed_task.cancel()
                try:
                    await feed_task
                except BaseException:
                    pass


# ---------------------------------------------------------------------------
# Internal — ChunkedStream with engine fallback
# ---------------------------------------------------------------------------

class _FallbackChunkedStream(lk_tts.ChunkedStream):
    """A ChunkedStream that tries the primary engine, then the fallback."""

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
        """Try the primary engine; on failure, try the fallback.

        The outer emitter is initialized from the first frame produced by
        whichever engine succeeds (livekit 1.6.6 doesn't auto-initialize).
        """
        engines = [(self._primary, "primary"), (self._fallback, "fallback")]

        last_exc: Exception | None = None

        for engine, label in engines:
            try:
                stream = engine.synthesize(
                    self._input_text,
                    conn_options=self._conn_options,
                )

                emitter_started = False
                async for audio in stream:
                    if not emitter_started:
                        frame = audio.frame
                        # stream=False auto-starts a segment — no start_segment()
                        output_emitter.initialize(
                            request_id=uuid.uuid4().hex[:12],
                            sample_rate=frame.sample_rate,
                            num_channels=frame.num_channels,
                            mime_type="audio/pcm",
                            stream=False,
                        )
                        emitter_started = True
                    # AudioFrame.data is a memoryview — the emitter accepts bytes
                    output_emitter.push(bytes(audio.frame.data))

                if not emitter_started:
                    raise RuntimeError(f"{label} engine produced no frames")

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

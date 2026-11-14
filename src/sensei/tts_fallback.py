"""TTS with automatic fallback — a four-tier voice ladder.

If a tier fails — network blip, missing model, bad/expired key — SENSEI
drops to the next tier so it never goes silent or crashes the session::

    EdgeTTS     →  free cloud neural voice (no key, near-real-time)
    ElevenLabs  →  premium cloud voice (needs a valid key + quota)
    KokoroTTS   →  local neural voice (free, offline backup)
    Pyttsx3TTS  →  local SAPI5 voice (last resort, never silent)

Set ``SENSEI_TTS_ENGINE=pocket`` in .env to make the local Kyutai PocketTTS
voice (``jane``) the primary tier instead of EdgeTTS — Kokoro is skipped in
that mode since PocketTTS already fills the local-neural role::

    PocketTTS   →  local neural voice (jane — FRIDAY-style, fully offline)
    ElevenLabs  →  premium cloud voice (needs a valid key + quota)
    EdgeTTS     →  free cloud neural voice (no key, near-real-time)
    Pyttsx3TTS  →  local SAPI5 voice (last resort, never silent)

Architecture::

    Voice ladder — best available voice first::

        EdgeTTS     →  free cloud neural voice (no key, near-real-time)
        ElevenLabs  →  premium cloud voice (needs a valid key + quota)
        KokoroTTS   →  local neural voice (free, offline backup)
        Pyttsx3TTS  →  local SAPI5 voice (last resort, never silent)

    FallbackTTS
      ├── synthesize() → _FallbackChunkedStream
      │     ├── 1. try the leading tier
      │     └── 2. on failure → next tier … → Pyttsx3TTS (SAPI5)
      └── stream()    → leading tier directly (streaming synthesis)
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import tempfile
import threading
import uuid
import wave
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import av  # PyAV — already a livekit dependency (MP3 → PCM decode)
import numpy as np

from livekit.agents import tts as lk_tts
from livekit.agents.types import APIConnectOptions, DEFAULT_API_CONNECT_OPTIONS
# Imported at module level on purpose: importing livekit plugins triggers
# Plugin.register_plugin(), which must run on the main thread (at import
# time). A lazy import inside the job entrypoint would run on a worker
# thread and crash with "Plugins must be registered on the main thread".
from livekit.plugins import elevenlabs

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
_TTS_SAMPLE_RATE = 22050              # pyttsx3 default
_TTS_NUM_CHANNELS = 1


# ---------------------------------------------------------------------------
# Fallback voice selection (never a random male voice)
# ---------------------------------------------------------------------------

def _select_fallback_voice(engine) -> None:
    """Prefer a female SAPI5 voice for the local fallback.

    The default Windows voice is usually male (e.g. "Microsoft David").
    This picks a female voice when available ("Zira"/"Aria", or any voice
    reporting gender Female).  Set ``SENSEI_FALLBACK_VOICE`` in .env to
    force a specific voice by name (e.g. ``SENSEI_FALLBACK_VOICE=Zira``).
    """
    preferred = os.environ.get("SENSEI_FALLBACK_VOICE", "").strip().lower()
    try:
        voices = list(engine.getProperty("voices"))
    except Exception:
        return
    if not voices:
        return

    chosen = None
    if preferred:
        for v in voices:
            name = str(getattr(v, "name", "")).lower()
            if preferred in name or preferred in str(getattr(v, "id", "")).lower():
                chosen = v
                break

    if chosen is None:
        for v in voices:
            name = str(getattr(v, "name", "")).lower()
            gender = str(getattr(v, "gender", "")).lower()
            if gender.startswith("fem") or "zira" in name or "aria" in name:
                chosen = v
                break

    if chosen is None:
        logger.debug("Fallback TTS: no female voice found — using default")
        return

    try:
        engine.setProperty("voice", chosen.id)
        logger.info("Fallback TTS voice set to: %s", getattr(chosen, "name", chosen.id))
    except Exception:
        logger.debug("Fallback TTS: could not set voice", exc_info=True)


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
                _select_fallback_voice(engine)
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
# Edge TTS — free cloud neural voice (primary tier of the voice ladder)
# ---------------------------------------------------------------------------

_EDGE_DEFAULT_VOICE = "en-US-AriaNeural"
# Short timeouts so a hung network fails fast and the ladder can move on
# (edge-tts defaults would stall a turn for up to 60s before falling back).
_EDGE_CONNECT_TIMEOUT = 5
_EDGE_RECEIVE_TIMEOUT = 15


def _edge_voice() -> str:
    """Edge-TTS voice — overridable via ``SENSEI_EDGE_VOICE`` in .env."""
    return os.environ.get("SENSEI_EDGE_VOICE", "").strip() or _EDGE_DEFAULT_VOICE


def _edge_communicate(text: str) -> "edge_tts.Communicate":
    """Build an Edge-TTS Communicate with sane (short) timeouts."""
    import edge_tts

    return edge_tts.Communicate(
        text,
        voice=_edge_voice(),
        rate="+0%",
        connect_timeout=_EDGE_CONNECT_TIMEOUT,
        receive_timeout=_EDGE_RECEIVE_TIMEOUT,
    )


class _Mp3PcmDecoder:
    """Incrementally decode MP3 → mono 16-bit PCM at a fixed sample rate.

    Wraps PyAV's low-level codec API (already a livekit dependency) so
    Edge-TTS's streaming MP3 can be decoded chunk-by-chunk without having
    to buffer the whole utterance first.
    """

    def __init__(self, sample_rate: int = 24000) -> None:
        self._codec = av.CodecContext.create("mp3", "r")
        self._resampler = av.AudioResampler(
            format="s16", layout="mono", rate=sample_rate
        )

    @staticmethod
    def _resampled_frames(out) -> list:
        """Normalise resampler output (None | frame | list[frame])."""
        if not out:
            return []
        return out if isinstance(out, (list, tuple)) else [out]

    def feed(self, data: bytes) -> list[bytes]:
        """Decode one MP3 chunk → raw s16 PCM byte blobs (mono)."""
        pcm = []
        for packet in self._codec.parse(data):
            for frame in self._codec.decode(packet):
                for resampled in self._resampled_frames(
                    self._resampler.resample(frame)
                ):
                    pcm.append(
                        np.ascontiguousarray(resampled.to_ndarray()).tobytes()
                    )
        return pcm

    def flush(self) -> list[bytes]:
        """Return any audio still buffered inside the codec/resampler."""
        pcm = []
        for frame in self._codec.decode(None):
            for resampled in self._resampled_frames(
                self._resampler.resample(frame)
            ):
                pcm.append(np.ascontiguousarray(resampled.to_ndarray()).tobytes())
        for resampled in self._resampled_frames(self._resampler.resample(None)):
            pcm.append(np.ascontiguousarray(resampled.to_ndarray()).tobytes())
        return pcm


class EdgeChunkedStream(lk_tts.ChunkedStream):
    """ChunkedStream that synthesises text via Edge-TTS (cloud neural voice)."""

    async def _run(self, output_emitter: lk_tts.AudioEmitter) -> None:
        text = self._input_text
        try:
            decoder = _Mp3PcmDecoder(sample_rate=self._tts.sample_rate)
            communicate = _edge_communicate(text)
            emitter_started = False

            async for chunk in communicate.stream():
                if chunk["type"] != "audio":
                    continue
                for pcm in decoder.feed(chunk["data"]):
                    if not pcm:
                        continue
                    if not emitter_started:
                        # stream=False auto-starts a segment.
                        output_emitter.initialize(
                            request_id=uuid.uuid4().hex[:12],
                            sample_rate=self._tts.sample_rate,
                            num_channels=_TTS_NUM_CHANNELS,
                            mime_type="audio/pcm",
                            stream=False,
                        )
                        emitter_started = True
                    output_emitter.push(pcm)

            for pcm in decoder.flush():
                if not pcm:
                    continue
                if not emitter_started:
                    output_emitter.initialize(
                        request_id=uuid.uuid4().hex[:12],
                        sample_rate=self._tts.sample_rate,
                        num_channels=_TTS_NUM_CHANNELS,
                        mime_type="audio/pcm",
                        stream=False,
                    )
                    emitter_started = True
                output_emitter.push(pcm)

            if not emitter_started:
                logger.warning("EdgeTTS produced empty audio for: %r", text)
                return
            output_emitter.end_input()
        except Exception as exc:
            # One line, not a traceback: the ladder below recovers the reply,
            # and the raw stack (DNS blips on a laptop) only buried real errors.
            logger.warning("EdgeTTS synthesis failed for %r (%s)", text, exc)
            raise


class EdgeSynthesizeStream(lk_tts.SynthesizeStream):
    """SynthesizeStream over Edge-TTS — streams sentence by sentence.

    Text is buffered until a complete sentence arrives (or the buffer grows
    past a length threshold); each chunk is then sent to Edge-TTS and the
    returned audio is decoded and pushed immediately, so speech starts well
    before the LLM finishes the rest of the turn.
    """

    def __init__(
        self,
        *,
        tts: lk_tts.TTS,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
        progress: list[str] | None = None,
    ) -> None:
        super().__init__(tts=tts, conn_options=conn_options)
        # Completed sentences — lets the fallback router resume a reply
        # after a mid-turn crash instead of going silent.
        self._progress = progress if progress is not None else []

    async def _run(self, output_emitter: lk_tts.AudioEmitter) -> None:
        emitter_started = False

        async def _speak(text: str) -> None:
            nonlocal emitter_started
            text = text.strip()
            if not text:
                return
            decoder = _Mp3PcmDecoder(sample_rate=self._tts.sample_rate)
            communicate = _edge_communicate(text)
            async for chunk in communicate.stream():
                if chunk["type"] != "audio":
                    continue
                for pcm in decoder.feed(chunk["data"]):
                    if not pcm:
                        continue
                    if not emitter_started:
                        output_emitter.initialize(
                            request_id=uuid.uuid4().hex[:12],
                            sample_rate=self._tts.sample_rate,
                            num_channels=_TTS_NUM_CHANNELS,
                            mime_type="audio/pcm",
                            stream=True,
                        )
                        output_emitter.start_segment(
                            segment_id=uuid.uuid4().hex[:12]
                        )
                        emitter_started = True
                    output_emitter.push(pcm)
            for pcm in decoder.flush():
                if not pcm:
                    continue
                if not emitter_started:
                    output_emitter.initialize(
                        request_id=uuid.uuid4().hex[:12],
                        sample_rate=self._tts.sample_rate,
                        num_channels=_TTS_NUM_CHANNELS,
                        mime_type="audio/pcm",
                        stream=True,
                    )
                    output_emitter.start_segment(
                        segment_id=uuid.uuid4().hex[:12]
                    )
                    emitter_started = True
                output_emitter.push(pcm)

        try:
            async for sentence in _iter_stream_sentences(self._input_ch):
                await _speak(sentence)
                self._progress.append(sentence)
        except Exception as exc:
            logger.warning("EdgeTTS streaming failed (%s) — falling back", exc)
            raise
        if emitter_started:
            output_emitter.end_input()


class EdgeTTS(lk_tts.TTS):
    """Free, natural cloud neural TTS (Microsoft Edge voices).

    No API key, no quota, no local CPU/RAM cost — synthesis happens on
    Microsoft's servers and streams back as MP3 (decoded locally with PyAV).
    Voice defaults to ``en-US-AriaNeural``; override with
    ``SENSEI_EDGE_VOICE`` in .env. Requires internet; on failure the ladder
    falls back to Kokoro → SAPI5 automatically.
    """

    def __init__(self) -> None:
        super().__init__(
            capabilities=lk_tts.TTSCapabilities(streaming=True),
            sample_rate=24000,
            num_channels=_TTS_NUM_CHANNELS,
        )

    def synthesize(
        self,
        text: str,
        *,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
    ) -> lk_tts.ChunkedStream:
        return EdgeChunkedStream(
            tts=self,
            input_text=text,
            conn_options=conn_options,
        )

    def stream(
        self,
        *,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
        progress: list[str] | None = None,
    ) -> lk_tts.SynthesizeStream:
        return EdgeSynthesizeStream(
            tts=self, conn_options=conn_options, progress=progress
        )


# ---------------------------------------------------------------------------
# Kokoro — local neural voice (offline backup tier of the voice ladder)
# ---------------------------------------------------------------------------

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_KOKORO_MODEL_DIR = _PROJECT_ROOT / "models" / "kokoro"
_KOKORO_DEFAULT_VOICE = "af_heart"

_kokoro: "Kokoro" | None = None
_kokoro_lock = threading.Lock()


def _kokoro_voice() -> str:
    """Kokoro voice — overridable via ``SENSEI_KOKORO_VOICE`` in .env."""
    return os.environ.get("SENSEI_KOKORO_VOICE", "").strip() or _KOKORO_DEFAULT_VOICE


def _get_kokoro() -> "Kokoro":
    """Load the Kokoro ONNX model once (lazy singleton, ~3s first load).

    Model files live in ``models/kokoro/`` (int8 preferred) and the
    espeak-ng phonemizer DLL + data in ``models/espeak-ng/`` — both are
    project-local, so nothing depends on a system install or the venv.
    """
    global _kokoro
    if _kokoro is None:
        with _kokoro_lock:
            if _kokoro is None:
                import onnxruntime as ort
                from kokoro_onnx import EspeakConfig, Kokoro

                model_dir = Path(
                    os.environ.get("SENSEI_KOKORO_MODEL_DIR", "").strip()
                    or _KOKORO_MODEL_DIR
                )
                model_path = model_dir / "kokoro-v1.0.int8.onnx"
                if not model_path.exists():
                    model_path = model_dir / "kokoro-v1.0.onnx"
                    if model_path.exists():
                        logger.warning(
                            "Using fp32 Kokoro model — needs ~1.5GB RAM at load"
                        )
                voices_path = model_dir / "voices-v1.0.bin"
                if not model_path.exists() or not voices_path.exists():
                    raise RuntimeError(
                        f"Kokoro model files not found in {model_dir}. "
                        "Expected kokoro-v1.0.int8.onnx (or kokoro-v1.0.onnx) "
                        "and voices-v1.0.bin."
                    )

                espeak_dir = _PROJECT_ROOT / "models" / "espeak-ng"
                espeak_lib = espeak_dir / "libespeak-ng.dll"
                if not espeak_lib.exists():
                    espeak_lib = espeak_dir / "espeak-ng.dll"
                espeak_data = espeak_dir / "espeak-ng-data"
                if not espeak_lib.exists() or not espeak_data.exists():
                    raise RuntimeError(
                        f"espeak-ng files not found in {espeak_dir}. "
                        "Expected libespeak-ng.dll (or espeak-ng.dll) and "
                        "espeak-ng-data/."
                    )
                espeak_config = EspeakConfig(
                    lib_path=str(espeak_lib),
                    data_path=str(espeak_data),
                )

                # Keep the memory footprint small on low-RAM machines:
                # disable onnxruntime's memory arena + pattern optimiser
                # (they reserve large slabs and cause "bad allocation" when
                # free RAM is scarce) and cap threads at 2.
                opts = ort.SessionOptions()
                opts.intra_op_num_threads = 2
                opts.graph_optimization_level = (
                    ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                )
                opts.enable_cpu_mem_arena = False
                opts.enable_mem_pattern = False
                session = ort.InferenceSession(
                    str(model_path),
                    sess_options=opts,
                    providers=["CPUExecutionProvider"],
                )
                _kokoro = Kokoro.from_session(
                    session,
                    str(voices_path),
                    espeak_config=espeak_config,
                )
    return _kokoro


def _kokoro_to_pcm(text: str) -> tuple[bytes, int]:
    """Synthesise text with Kokoro → (mono 16-bit PCM, sample rate)."""
    audio, sample_rate = _get_kokoro().create(
        text, voice=_kokoro_voice(), speed=1.0, lang="en-us"
    )
    pcm = np.clip(audio * 32767.0, -32768.0, 32767.0).astype(np.int16).tobytes()
    return pcm, sample_rate


_SENTENCE_ABBREVS = {
    "mr", "mrs", "ms", "dr", "st", "vs", "etc", "e.g", "i.e", "no", "jr",
    "sr", "prof", "inc", "ltd", "corp", "co", "u.s", "u.k", "a.m", "p.m",
}


def _is_sentence_end(text: str, match: re.Match[str]) -> bool:
    """True if the punctuation at ``match`` really ends a sentence.

    Rejects common abbreviations ("Mr.", "Dr.", "U.S.", "No.") and
    single-letter initials so they don't create jarring mid-stream splits.
    """
    word = text[: match.start()].split()[-1].strip().lower() if text[: match.start()].split() else ""
    if not word:
        return True
    # Reject single-letter initials ("J.") and known abbreviations ("Mr.", "U.S.")
    return len(word) >= 2 and word not in _SENTENCE_ABBREVS


def _pop_complete_sentence(text: str) -> tuple[str | None, str]:
    """Split the first completed sentence off ``text``.

    Returns ``(None, text)`` while no sentence has ended yet (the LLM may
    still be writing it). Sentence endings are ``. ! ? …`` followed by
    whitespace or end-of-text.
    """
    for match in re.finditer(r"[.!?…](\s+|$)", text):
        if _is_sentence_end(text, match):
            end = match.end()
            return text[:end].strip(), text[end:]
    return None, text


_STREAM_SENTENCE_MAX_CHARS = 100


async def _iter_stream_sentences(
    input_ch: Any,
    max_chars: int = _STREAM_SENTENCE_MAX_CHARS,
) -> AsyncIterator[str]:
    """Yield speech-ready chunks from a livekit text stream.

    Yields each completed sentence as soon as it arrives, and also flushes
    buffers that grow past ``max_chars`` without a sentence boundary — LLM
    text streams in word-sized chunks, and waiting for a full stop would
    delay the first audio by seconds.
    """
    buffer = ""
    async for chunk in input_ch:
        if not isinstance(chunk, str):
            continue  # flush sentinel — handled by sentence splitting
        buffer += chunk
        while True:
            sentence, rest = _pop_complete_sentence(buffer)
            if sentence is None:
                break
            buffer = rest
            yield sentence
        if len(buffer) >= max_chars:
            # Flush long buffers even without a sentence end, but cut at the
            # last space so we never split a word in half.
            cut = buffer.rfind(" ", 0, max_chars)
            if cut > 0:
                sentence, buffer = buffer[:cut], buffer[cut:]
            else:
                sentence, buffer = buffer, ""
            sentence = sentence.strip()
            if sentence:
                yield sentence
    if buffer.strip():
        yield buffer.strip()


class KokoroChunkedStream(lk_tts.ChunkedStream):
    """ChunkedStream that synthesises text via local Kokoro neural TTS."""

    async def _run(self, output_emitter: lk_tts.AudioEmitter) -> None:
        text = self._input_text
        try:
            pcm, sample_rate = await asyncio.get_running_loop().run_in_executor(
                None, _kokoro_to_pcm, text
            )
            if not pcm:
                logger.warning("KokoroTTS produced empty audio for: %r", text)
                return

            # stream=False auto-starts a segment — no start_segment() call.
            output_emitter.initialize(
                request_id=uuid.uuid4().hex[:12],
                sample_rate=sample_rate,
                num_channels=_TTS_NUM_CHANNELS,
                mime_type="audio/pcm",
                stream=False,
            )
            output_emitter.push(pcm)
            output_emitter.end_input()
        except Exception:
            logger.exception("KokoroTTS synthesis failed for: %r", text)
            raise


class KokoroSynthesizeStream(lk_tts.SynthesizeStream):
    """SynthesizeStream over Kokoro — streams sentence by sentence.

    Text is buffered until a complete sentence arrives (livekit pushes LLM
    text in chunks, not per sentence); each completed sentence is then
    synthesised and pushed immediately, so speech starts while the LLM is
    still writing the rest of the turn.

    Note: livekit 1.6.6 ``SynthesizeStream`` instances handle exactly one
    segment — ``push_text`` is silently dropped after a ``flush()``. The
    default voice pipeline only flushes via ``end_input()`` at turn end, so
    this is safe here; do not introduce mid-turn flush calls on this stream.
    """

    def __init__(
        self,
        *,
        tts: lk_tts.TTS,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
        progress: list[str] | None = None,
    ) -> None:
        super().__init__(tts=tts, conn_options=conn_options)
        # Completed sentences — lets the fallback router resume a reply
        # after a mid-turn crash instead of going silent.
        self._progress = progress if progress is not None else []

    async def _run(self, output_emitter: lk_tts.AudioEmitter) -> None:
        kokoro = await asyncio.get_running_loop().run_in_executor(None, _get_kokoro)
        emitter_started = False

        async def _speak(text: str) -> None:
            nonlocal emitter_started
            text = text.strip()
            if not text:
                return
            stream = kokoro.create_stream(
                text, voice=_kokoro_voice(), speed=1.0, lang="en-us"
            )
            async for audio, sample_rate in stream:
                if len(audio) == 0:
                    continue
                pcm = np.clip(audio * 32767.0, -32768.0, 32767.0).astype(
                    np.int16
                ).tobytes()
                if not emitter_started:
                    output_emitter.initialize(
                        request_id=uuid.uuid4().hex[:12],
                        sample_rate=sample_rate,
                        num_channels=_TTS_NUM_CHANNELS,
                        mime_type="audio/pcm",
                        stream=True,
                    )
                    output_emitter.start_segment(segment_id=uuid.uuid4().hex[:12])
                    emitter_started = True
                output_emitter.push(pcm)

        try:
            async for sentence in _iter_stream_sentences(self._input_ch):
                await _speak(sentence)
                self._progress.append(sentence)
        except Exception:
            logger.exception("KokoroTTS streaming failed")
            raise
        if emitter_started:
            output_emitter.end_input()


class KokoroTTS(lk_tts.TTS):
    """Local, free, natural neural TTS (Kokoro-82M via ONNX).

    No API key, no quota, works offline. Voice defaults to ``af_heart``;
    override with ``SENSEI_KOKORO_VOICE`` in .env (e.g. ``af_alloy``).
    Model files live in ``models/kokoro/`` (override the directory with
    ``SENSEI_KOKORO_MODEL_DIR``); the espeak-ng phonemizer DLL + data live
    in ``models/espeak-ng/``. Both are project-local — if the project is
    moved or cleaned, re-copy them before Kokoro can speak.
    """

    def __init__(self) -> None:
        super().__init__(
            capabilities=lk_tts.TTSCapabilities(streaming=True),
            sample_rate=24000,
            num_channels=_TTS_NUM_CHANNELS,
        )

    def synthesize(
        self,
        text: str,
        *,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
    ) -> lk_tts.ChunkedStream:
        return KokoroChunkedStream(
            tts=self,
            input_text=text,
            conn_options=conn_options,
        )

    def stream(
        self,
        *,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
        progress: list[str] | None = None,
    ) -> lk_tts.SynthesizeStream:
        return KokoroSynthesizeStream(
            tts=self, conn_options=conn_options, progress=progress
        )


# ---------------------------------------------------------------------------
# PocketTTS — local neural voice (primary tier when SENSEI_TTS_ENGINE=pocket)
# ---------------------------------------------------------------------------
# Wraps the process-wide PocketTTSEngine singleton from sensei/tts_engine.py
# (Kyutai Pocket TTS, 100M params, CPU-only). The model loads once and stays
# resident; synthesis is blocking, so every call hops to an executor thread
# exactly like Kokoro does. Voice defaults to ``jane`` (FRIDAY-style) —
# override with SENSEI_POCKET_VOICE in .env.

_POCKET_SAMPLE_RATE = 24000  # PocketTTS native output rate


class PocketChunkedStream(lk_tts.ChunkedStream):
    """ChunkedStream that synthesises text via the local PocketTTS engine."""

    async def _run(self, output_emitter: lk_tts.AudioEmitter) -> None:
        text = self._input_text
        try:
            sample_rate, chunks = await asyncio.get_running_loop().run_in_executor(
                None, _pocket_synthesize, text
            )
            if not chunks:
                logger.warning("PocketTTS produced empty audio for: %r", text)
                return

            # stream=False auto-starts a segment — no start_segment() call.
            output_emitter.initialize(
                request_id=uuid.uuid4().hex[:12],
                sample_rate=sample_rate,
                num_channels=_TTS_NUM_CHANNELS,
                mime_type="audio/pcm",
                stream=False,
            )
            for pcm in chunks:
                output_emitter.push(pcm)
            output_emitter.end_input()
        except Exception:
            logger.exception("PocketTTS synthesis failed for: %r", text)
            raise


class PocketSynthesizeStream(lk_tts.SynthesizeStream):
    """SynthesizeStream over PocketTTS — streams sentence by sentence.

    Text is buffered until a complete sentence arrives (livekit pushes LLM
    text in chunks, not per sentence); each completed sentence is then
    synthesised and pushed immediately, so speech starts while the LLM is
    still writing the rest of the turn.

    Note: livekit 1.6.6 ``SynthesizeStream`` instances handle exactly one
    segment — ``push_text`` is silently dropped after a ``flush()``. The
    default voice pipeline only flushes via ``end_input()`` at turn end, so
    this is safe here; do not introduce mid-turn flush calls on this stream.
    """

    def __init__(
        self,
        *,
        tts: lk_tts.TTS,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
        progress: list[str] | None = None,
    ) -> None:
        super().__init__(tts=tts, conn_options=conn_options)
        # Completed sentences — lets the fallback router resume a reply
        # after a mid-turn crash instead of going silent.
        self._progress = progress if progress is not None else []

    async def _run(self, output_emitter: lk_tts.AudioEmitter) -> None:
        emitter_started = False

        async def _speak(text: str) -> None:
            nonlocal emitter_started
            text = text.strip()
            if not text:
                return
            async for sample_rate, pcm in _pocket_stream_synthesize(text):
                if not pcm:
                    continue
                if not emitter_started:
                    output_emitter.initialize(
                        request_id=uuid.uuid4().hex[:12],
                        sample_rate=sample_rate,
                        num_channels=_TTS_NUM_CHANNELS,
                        mime_type="audio/pcm",
                        stream=True,
                    )
                    output_emitter.start_segment(
                        segment_id=uuid.uuid4().hex[:12]
                    )
                    emitter_started = True
                output_emitter.push(pcm)

        try:
            async for sentence in _iter_stream_sentences(self._input_ch):
                await _speak(sentence)
                self._progress.append(sentence)
        except Exception:
            logger.exception("PocketTTS streaming failed")
            raise
        if emitter_started:
            output_emitter.end_input()


class PocketTTS(lk_tts.TTS):
    """Local, free, natural neural TTS (Kyutai Pocket TTS — FRIDAY's voice).

    No API key, no quota, works fully offline after the one-time model
    download. Voice defaults to ``jane`` (calm, FRIDAY-style); override with
    ``SENSEI_POCKET_VOICE`` in .env (e.g. ``cosette`` or ``fantine``, or a
    path to a .wav/.safetensors to clone a custom voice). Synthesis is
    pipelined (decode ahead in a background thread), so no stutter even on
    a modest CPU — this is the voice the user approved in the local demo.
    """

    def __init__(self) -> None:
        super().__init__(
            capabilities=lk_tts.TTSCapabilities(streaming=True),
            sample_rate=_POCKET_SAMPLE_RATE,
            num_channels=_TTS_NUM_CHANNELS,
        )

    def synthesize(
        self,
        text: str,
        *,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
    ) -> lk_tts.ChunkedStream:
        return PocketChunkedStream(
            tts=self,
            input_text=text,
            conn_options=conn_options,
        )

    def stream(
        self,
        *,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
        progress: list[str] | None = None,
    ) -> lk_tts.SynthesizeStream:
        return PocketSynthesizeStream(
            tts=self, conn_options=conn_options, progress=progress
        )


def _reset_pocket_after_crash(engine) -> None:
    """Discard a crashed PocketTTS model so the next utterance reloads it.

    A mid-synthesis failure (e.g. torch's quantized kernel failing under
    memory pressure) can leave the model in an undefined state. ``close()``
    drops it; the engine lazily reloads on the next call, so recovery is
    automatic and costs one slow turn (~10s) after the crash.
    """
    try:
        engine.close()
        logger.warning(
            "PocketTTS model reset after a synthesis crash — "
            "it will reload on the next utterance (one-time delay)."
        )
    except Exception:
        logger.debug("PocketTTS model reset failed", exc_info=True)


def _pocket_synthesize(text: str) -> tuple[int, list[bytes]]:
    """Synthesise ``text`` with PocketTTS → (sample rate, int16 PCM blobs).

    Runs on an executor thread (model synthesis is blocking). Uses the
    engine's streaming generator so the first chunk of audio is available
    before the whole utterance finishes decoding.
    """
    from sensei.tts_engine import get_engine

    engine = get_engine()
    chunks: list[bytes] = []
    try:
        for audio in engine.synthesize_stream(text):
            pcm = np.clip(
                np.asarray(audio, dtype=np.float32) * 32767.0, -32768.0, 32767.0
            ).astype(np.int16).tobytes()
            if pcm:
                chunks.append(pcm)
    except Exception:
        _reset_pocket_after_crash(engine)
        raise
    return engine.sample_rate, chunks


async def _pocket_stream_synthesize(text: str) -> AsyncIterator[tuple[int, bytes]]:
    """Stream PocketTTS synthesis → (sample rate, PCM blob) as it's produced.

    The model runs on an executor thread; each decoded chunk is handed back
    to the event loop immediately (``call_soon_threadsafe``), so the
    emitter receives the first ~200 ms of audio within a few hundred ms —
    not after the whole sentence finishes decoding.

    This is the fix for the "8.7s of silence before any audio" problem on
    slow CPUs: before, ``_speak`` awaited the *entire* sentence synthesis in
    one blocking executor call (tts_ttfb ~8-10s, then LiveKit flushed the
    emitter because generation lagged real-time). Now the first chunk flows
    straight through and playback starts while the rest is still decoding.

    Yields ``(sample_rate, pcm)`` per chunk. Raises the underlying
    synthesis error if the producer thread fails mid-stream.
    """
    from sensei.tts_engine import get_engine

    engine = get_engine()
    # Unbounded is deliberate: the consumer always drains while the producer
    # runs, and the producer is the bottleneck on a CPU — so the queue never
    # actually grows, and we never hit a QueueFull edge case on the worker.
    q: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def _produce() -> None:
        """Run the blocking streaming generator on a worker thread."""
        try:
            sample_rate = engine.sample_rate
            for audio in engine.synthesize_stream(text):
                pcm = np.clip(
                    np.asarray(audio, dtype=np.float32) * 32767.0,
                    -32768.0, 32767.0,
                ).astype(np.int16).tobytes()
                if pcm:
                    loop.call_soon_threadsafe(q.put_nowait, (sample_rate, pcm))
        except Exception:
            loop.call_soon_threadsafe(q.put_nowait, None)
            # A crashed model must not keep failing turn after turn — drop
            # it so the next utterance lazily reloads a fresh one.
            _reset_pocket_after_crash(engine)
            raise
        else:
            loop.call_soon_threadsafe(q.put_nowait, None)  # end sentinel

    task = loop.run_in_executor(None, _produce)
    try:
        while True:
            item = await q.get()
            if item is None:
                break
            yield item
        # The producer thread always ends with a None sentinel, but it may
        # have failed mid-stream — surface that error to the caller.
        await task
    finally:
        # If the consumer stops early, don't leak the producer task. Note:
        # cancelling it can't kill the running worker thread — the CPU-bound
        # synthesis keeps decoding until it finishes naturally (bounded by
        # the sentence length), then exits. Never blocks, just burns a
        # little CPU if a turn is interrupted mid-sentence.
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


# Minimum free RAM (MB) required to attempt loading the local PocketTTS
# model — torch + the int8 model need ~1 GB. On a nearly-full 4 GB machine
# the load starves the rest of SENSEI and Windows can refuse outright
# ("The paging file is too small…", os error 1455) — so skip jane entirely
# when there isn't enough headroom.
_LOCAL_TTS_MIN_FREE_MB = 1500


def _memory_ok_for_local_tts() -> bool:
    """True when there's enough free RAM to safely load the local voice.

    Uses ``psutil`` (already a SENSEI dependency). If the check itself
    fails, assume OK so a broken psutil never blocks the agent.
    """
    try:
        import psutil

        free_mb = psutil.virtual_memory().available / (1024 * 1024)
        return free_mb >= _LOCAL_TTS_MIN_FREE_MB
    except Exception:
        return True


async def _preload_pocket() -> None:
    """Load the PocketTTS model once at startup (executor thread).

    The greeting is spoken right after the session starts; without this the
    first utterance would pay the full model-load latency (~seconds). The
    engine stays resident afterwards, so every later turn is instant.
    """
    from sensei.tts_engine import get_engine

    await asyncio.get_running_loop().run_in_executor(None, get_engine().load)


# ---------------------------------------------------------------------------
# Hybrid — jane for short sentences, EdgeTTS for long ones
# ---------------------------------------------------------------------------
# On a weak CPU, jane (local PocketTTS) decodes long sentences slower than
# real-time, which makes LiveKit flush the audio buffer and the voice break.
# Short sentences decode fine. The hybrid routes each completed sentence by
# length: short → jane (her warm local voice), long → EdgeTTS (cloud, never
# stutters). The voice may switch between sentences, never within one.
# Enable with SENSEI_TTS_ENGINE=hybrid.


class HybridSynthesizeStream(lk_tts.SynthesizeStream):
    """SynthesizeStream that routes each sentence to jane or EdgeTTS by length."""

    def __init__(
        self,
        *,
        tts: lk_tts.TTS,
        primary: lk_tts.TTS,
        fallback: lk_tts.TTS,
        max_chars: int,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
        progress: list[str] | None = None,
    ) -> None:
        super().__init__(tts=tts, conn_options=conn_options)
        self._primary = primary    # PocketTTS (jane) — short sentences
        self._fallback = fallback  # EdgeTTS — long sentences
        self._max_chars = max_chars
        # Completed sentences — lets the fallback router resume a reply
        # after a mid-turn crash instead of going silent.
        self._progress = progress if progress is not None else []

    async def _run(self, output_emitter: lk_tts.AudioEmitter) -> None:
        emitter_started = False

        async def _push(sample_rate: int, pcm: bytes) -> None:
            nonlocal emitter_started
            if not pcm:
                return
            if not emitter_started:
                output_emitter.initialize(
                    request_id=uuid.uuid4().hex[:12],
                    sample_rate=sample_rate,
                    num_channels=_TTS_NUM_CHANNELS,
                    mime_type="audio/pcm",
                    stream=True,
                )
                output_emitter.start_segment(segment_id=uuid.uuid4().hex[:12])
                emitter_started = True
            output_emitter.push(pcm)

        try:
            async for sentence in _iter_stream_sentences(self._input_ch):
                sentence = sentence.strip()
                if not sentence:
                    continue
                if len(sentence) <= self._max_chars:
                    # jane — streaming local synthesis (smooth for short text)
                    async for sample_rate, pcm in _pocket_stream_synthesize(sentence):
                        await _push(sample_rate, pcm)
                else:
                    # EdgeTTS — cloud synthesis for long sentences
                    logger.debug(
                        "Hybrid TTS: %d-char sentence -> EdgeTTS "
                        "(over %d-char jane cap)",
                        len(sentence), self._max_chars,
                    )
                    stream = self._fallback.synthesize(
                        sentence, conn_options=self._conn_options
                    )
                    async for audio in stream:
                        await _push(
                            audio.frame.sample_rate, bytes(audio.frame.data)
                        )
                self._progress.append(sentence)
        except Exception:
            logger.exception("Hybrid TTS streaming failed")
            raise
        if emitter_started:
            output_emitter.end_input()


class HybridTTS(lk_tts.TTS):
    """jane for short sentences, EdgeTTS for long ones — smooth on weak CPUs.

    The laptop can't decode PocketTTS faster than real-time for long
    sentences (audio buffer flushes → stutter), but short ones are fine.
    ``stream()`` routes each completed sentence by length: short sentences
    keep jane's local voice, longer ones switch to the free cloud EdgeTTS
    voice. Enable with ``SENSEI_TTS_ENGINE=hybrid``; the cap is tunable via
    ``SENSEI_HYBRID_MAX_CHARS`` (default 80).
    """

    def __init__(
        self,
        *,
        primary: lk_tts.TTS,
        fallback: lk_tts.TTS,
        max_chars: int,
    ) -> None:
        # Both engines output 24 kHz — safe to advertise either engine's rate.
        super().__init__(
            capabilities=lk_tts.TTSCapabilities(streaming=True),
            sample_rate=primary.sample_rate,
            num_channels=_TTS_NUM_CHANNELS,
        )
        self._primary = primary
        self._fallback = fallback
        self._max_chars = max_chars

    def synthesize(
        self,
        text: str,
        *,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
    ) -> lk_tts.ChunkedStream:
        # Non-streaming calls are rare (greeting/fallback paths) — EdgeTTS
        # is always smooth, so delegate there.
        return self._fallback.synthesize(text, conn_options=conn_options)

    def stream(
        self,
        *,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
        progress: list[str] | None = None,
    ) -> lk_tts.SynthesizeStream:
        return HybridSynthesizeStream(
            tts=self,
            primary=self._primary,
            fallback=self._fallback,
            max_chars=self._max_chars,
            conn_options=conn_options,
            progress=progress,
        )


# ---------------------------------------------------------------------------
# Fallback router — primary first, fallback on failure
# ---------------------------------------------------------------------------

# After the primary TTS crashes mid-turn, how long we keep collecting the
# rest of the LLM's reply before continuing it on the fallback tier.
_FALLBACK_DRAIN_TIMEOUT = 1.5

# TTS engines whose SynthesizeStreams report spoken-sentence progress — used
# to resume a reply on the fallback tier after a mid-turn crash.
_SENTENCE_STREAMING_TTS = (EdgeTTS, KokoroTTS, PocketTTS, HybridTTS)


def _primary_stream(
    primary: lk_tts.TTS,
    conn_options: APIConnectOptions,
    progress: list[str],
) -> lk_tts.SynthesizeStream:
    """Create the primary's streaming stream, wiring sentence progress when supported."""
    if isinstance(primary, _SENTENCE_STREAMING_TTS):
        return primary.stream(conn_options=conn_options, progress=progress)
    return primary.stream(conn_options=conn_options)


def _strip_spoken_prefix(text: str, spoken: list[str]) -> str:
    """Remove sentences already spoken by a failed TTS engine.

    ``spoken`` holds the completed sentences (in order) the engine managed
    to speak before it crashed. Each appears as a substring of ``text``
    (stream chunk boundaries may vary), so we strip them one at a time. The
    remainder is the unspoken text, re-synthesised by the fallback tier.
    """
    remainder = text
    for sentence in spoken:
        s = sentence.strip()
        if not s:
            continue
        idx = remainder.find(s)
        if idx < 0:
            return remainder
        remainder = remainder[idx + len(s):]
    return remainder


class FallbackTTS(lk_tts.TTS):
    """TTS router that tries *primary* first, then falls back to *fallback*.

    Parameters
    ----------
    primary : lk_tts.TTS
        The preferred engine for this tier.
    fallback : lk_tts.TTS
        The next-best engine used when *primary* fails.

    If the primary fails with an auth error (401/403 — bad or expired API
    key), it is disabled for the rest of the session so later turns don't
    pay a doomed network round-trip before reaching a working engine.
    """

    def __init__(self, primary: lk_tts.TTS, fallback: lk_tts.TTS) -> None:
        self._primary = primary
        self._fallback = fallback
        # Circuit breaker: once the primary proves unusable (e.g. a 401/403
        # from a bad API key), skip it for the rest of the session instead of
        # paying a doomed network round-trip on every single turn.
        self._primary_broken = False

        # Advertise the capabilities of the primary (cloud) engine
        super().__init__(
            capabilities=primary.capabilities,
            sample_rate=primary.sample_rate,
            num_channels=primary.num_channels,
        )

    @property
    def primary_broken(self) -> bool:
        """True once the primary engine has been permanently disabled."""
        return self._primary_broken

    def mark_primary_broken(self) -> None:
        """Disable the primary engine for the rest of this session."""
        if not self._primary_broken:
            self._primary_broken = True
            logger.warning(
                "TTS tier disabled for this session: %s",
                type(self._primary).__name__,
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
            owner=self,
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
        # Real-time streaming output — with fallback on failure. `progress`
        # tracks sentences the primary has already spoken, so a mid-turn
        # crash can resume the rest of the reply on the fallback tier.
        return FallbackSynthesizeStream(
            owner=self,
            primary=self._primary,
            fallback=self._fallback,
            conn_options=conn_options,
            progress=[],
        )


def _is_auth_error(exc: Exception) -> bool:
    """401/403 from a cloud engine = bad/expired key — never worth retrying."""
    return getattr(exc, "status_code", None) in (401, 403)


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
        owner: FallbackTTS,
        primary: lk_tts.TTS,
        fallback: lk_tts.TTS,
        conn_options: APIConnectOptions,
        progress: list[str] | None = None,
    ) -> None:
        self._owner = owner
        self._primary = primary
        self._fallback = fallback
        self._progress = progress if progress is not None else []
        super().__init__(tts=primary, conn_options=conn_options)

    async def _run(self, output_emitter: lk_tts.AudioEmitter) -> None:
        buffered: list[str] = []
        emitter_started = False

        if self._owner.primary_broken:
            # Primary is unusable for this session — route straight to fallback.
            async for chunk in self._input_ch:
                if isinstance(chunk, str):
                    buffered.append(chunk)
            full_text = "".join(buffered)
            if full_text.strip():
                fb_stream = self._fallback.synthesize(
                    full_text, conn_options=self._conn_options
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
            return

        primary_stream = _primary_stream(
            self._primary, self._conn_options, self._progress
        )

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
                if _is_auth_error(exc):
                    self._owner.mark_primary_broken()
                if emitter_started:
                    # The primary died mid-turn after partial audio. Instead
                    # of going silent, finish the rest of the reply on the
                    # fallback tier (only the unspoken remainder).
                    logger.error(
                        "Primary streaming TTS failed mid-stream after partial audio: %s",
                        exc,
                    )
                    await self._continue_on_fallback(
                        output_emitter, buffered, feed_task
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

    async def _continue_on_fallback(
        self,
        output_emitter: lk_tts.AudioEmitter,
        buffered: list[str],
        feed_task: asyncio.Task[None],
    ) -> None:
        """Finish the current reply on the fallback tier after a mid-turn crash.

        Stops feeding the dead primary, collects any text the LLM is still
        streaming, strips the sentences the primary already spoke, and
        re-synthesises the remainder through the fallback engine.
        """
        # 1. Stop pushing into the dead primary stream.
        if not feed_task.done():
            feed_task.cancel()
            try:
                await feed_task
            except BaseException:
                pass

        # 2. Collect any text still queued from the LLM (bounded wait).
        try:
            async with asyncio.timeout(_FALLBACK_DRAIN_TIMEOUT):
                async for chunk in self._input_ch:
                    if isinstance(chunk, str):
                        buffered.append(chunk)
        except (TimeoutError, RuntimeError):
            pass

        # 3. Speak only what wasn't already spoken.
        remainder = _strip_spoken_prefix("".join(buffered), self._progress)
        if not remainder.strip():
            logger.warning(
                "No unspoken text left after the primary TTS crash — nothing to continue with."
            )
            return
        logger.warning(
            "Continuing turn on fallback TTS after primary crash — "
            "unspoken remainder: %r",
            remainder.strip()[:80],
        )
        try:
            fb_stream = self._fallback.synthesize(
                remainder, conn_options=self._conn_options
            )
            async for audio in fb_stream:
                # Emitter is already initialized (stream=True) — just push.
                output_emitter.push(bytes(audio.frame.data))
        except Exception as fb_exc:
            logger.error(
                "Fallback TTS also failed while continuing the turn: %s", fb_exc
            )


# ---------------------------------------------------------------------------
# Internal — ChunkedStream with engine fallback
# ---------------------------------------------------------------------------

class _FallbackChunkedStream(lk_tts.ChunkedStream):
    """A ChunkedStream that tries the primary engine, then the fallback."""

    def __init__(
        self,
        owner: FallbackTTS,
        primary: lk_tts.TTS,
        fallback: lk_tts.TTS,
        input_text: str,
        conn_options: APIConnectOptions,
    ) -> None:
        self._owner = owner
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
        engines: list[tuple[lk_tts.TTS, str]] = []
        if not self._owner.primary_broken:
            engines.append((self._primary, "primary"))
        engines.append((self._fallback, "fallback"))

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
                if label == "primary" and _is_auth_error(exc):
                    self._owner.mark_primary_broken()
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


# ---------------------------------------------------------------------------
# Voice ladder factory + startup preflight
# ---------------------------------------------------------------------------

def _pocket_mode() -> bool:
    """True when SENSEI_TTS_ENGINE=pocket — the local jane voice leads."""
    return os.environ.get("SENSEI_TTS_ENGINE", "").strip().lower() == "pocket"


def _hybrid_mode() -> bool:
    """True when SENSEI_TTS_ENGINE=hybrid — jane short, EdgeTTS long."""
    return os.environ.get("SENSEI_TTS_ENGINE", "").strip().lower() == "hybrid"


# Sentences up to this many characters keep jane's local voice in hybrid
# mode; longer ones switch to EdgeTTS (which never stutters on a weak CPU).
_HYBRID_DEFAULT_MAX_CHARS = 80


def _hybrid_max_chars() -> int:
    """Hybrid routing cap — SENSEI_HYBRID_MAX_CHARS in .env (default 80)."""
    raw = os.environ.get("SENSEI_HYBRID_MAX_CHARS", "").strip()
    if not raw:
        return _HYBRID_DEFAULT_MAX_CHARS
    try:
        return max(20, int(raw))
    except ValueError:
        return _HYBRID_DEFAULT_MAX_CHARS


def build_voice_ladder() -> FallbackTTS:
    """Build the voice ladder — best available voice first.

    Default tiers (SENSEI_TTS_ENGINE unset):
        Tier 1  EdgeTTS     — free cloud neural voice (no key, near-real-time).
        Tier 2  ElevenLabs  — premium cloud voice, only when a key is configured.
        Tier 3  KokoroTTS   — local neural voice (offline backup, no key).
        Tier 4  Pyttsx3TTS  — local SAPI5 voice (last resort, never silent).

    With SENSEI_TTS_ENGINE=pocket, PocketTTS (the local jane voice) leads
    and Kokoro is skipped — PocketTTS already fills the local-neural role,
    so keeping both would waste ~1 GB of RAM and ~3s of load time.

    With SENSEI_TTS_ENGINE=hybrid, jane leads but only for short sentences;
    long sentences route to EdgeTTS automatically (jane decodes long text
    slower than real-time on this CPU, which causes stutter).
    """
    from sensei.config import cfg

    if _pocket_mode():
        tiers: list[lk_tts.TTS] = [PocketTTS(), EdgeTTS(), Pyttsx3TTS()]
    elif _hybrid_mode():
        edge = EdgeTTS()
        tiers = [
            HybridTTS(
                primary=PocketTTS(),
                fallback=edge,
                max_chars=_hybrid_max_chars(),
            ),
            edge,
            Pyttsx3TTS(),
        ]
    else:
        tiers = [EdgeTTS(), KokoroTTS(), Pyttsx3TTS()]
    if cfg.elevenlabs_api_key.strip():
        tiers.insert(1, elevenlabs.TTS(api_key=cfg.elevenlabs_api_key))

    ladder: lk_tts.TTS = tiers[-1]
    for tier in reversed(tiers[:-1]):
        ladder = FallbackTTS(primary=tier, fallback=ladder)
    assert isinstance(ladder, FallbackTTS)
    return ladder


async def _elevenlabs_key_valid(api_key: str) -> bool:
    """Quick check that an ElevenLabs API key actually works (GET /v1/user)."""
    if not api_key:
        return False
    try:
        import httpx

        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(
                "https://api.elevenlabs.io/v1/user",
                headers={"xi-api-key": api_key},
            )
            return resp.status_code == 200
    except Exception:
        # Network hiccup — don't disable the tier on a transient failure;
        # the runtime circuit breaker will handle a genuinely bad key.
        return True


async def preflight_voice_ladder(ladder: FallbackTTS) -> None:
    """Validate/warm cloud + local TTS tiers at startup, before the greeting.

    * A rejected ElevenLabs key (401) is detected once here and the tier is
      disabled for the whole session — otherwise every turn would pay a
      ~1.5s doomed round-trip before falling back to a working engine.
    * In pocket mode, the PocketTTS model is preloaded so the greeting is
      not delayed by the first (~seconds-long) model load.
    """
    node: lk_tts.TTS | None = ladder
    seen: set[int] = set()
    while isinstance(node, FallbackTTS):
        if id(node) in seen:
            break
        seen.add(id(node))
        if isinstance(node.primary, (PocketTTS, HybridTTS)) and not node.primary_broken:
            if not _memory_ok_for_local_tts():
                # Not enough free RAM for torch + the ~1 GB local model —
                # skip jane for this session so startup stays clean and the
                # rest of SENSEI isn't starved.
                node.mark_primary_broken()
                logger.warning(
                    "PocketTTS tier disabled at startup — less than %d MB "
                    "free RAM, skipping the local model; using the cloud "
                    "ladder (EdgeTTS).",
                    _LOCAL_TTS_MIN_FREE_MB,
                )
            else:
                try:
                    await _preload_pocket()
                except Exception as exc:
                    # A failed local model load must never kill the agent — the
                    # ladder falls back to ElevenLabs → EdgeTTS → SAPI5 instead.
                    node.mark_primary_broken()
                    logger.warning(
                        "PocketTTS tier disabled at startup (%s) — "
                        "falling back to the cloud/local ladder.",
                        exc,
                    )
        if isinstance(node.primary, elevenlabs.TTS) and not node.primary_broken:
            from sensei.config import cfg

            if not await _elevenlabs_key_valid(cfg.elevenlabs_api_key):
                node.mark_primary_broken()
                logger.warning(
                    "ElevenLabs tier disabled: API key rejected by the server. "
                    "Update ELEVENLABS_API_KEY in .env to re-enable it."
                )
        node = node.fallback if isinstance(node.fallback, FallbackTTS) else None

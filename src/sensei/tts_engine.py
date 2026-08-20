"""Kyutai Pocket TTS — local, offline, real-time voice for SENSEI.

A single importable module wrapping Kyutai's Pocket TTS (100M params, runs
on CPU) with a memory-conscious design for the 4 GB target machine:

* **Load once, stay resident.** The model is loaded exactly one time and
  kept in memory (≈0.5–1.1 GB depending on ``quantize``); it is *never*
  reloaded between utterances.
* **Voice state caching.** The chosen voice is encoded once and exported
  to a ``.safetensors`` file (``export_model_state``). Every later startup
  loads the KV cache straight from disk — no audio re-encoding, no network.
* **int8 quantization on by default.** ``quantize=True`` shrinks the model
  footprint to fit the 4 GB budget alongside the rest of SENSEI.
* **Streaming synthesis.** ``generate_audio_stream`` yields audio chunks as
  they are produced, so playback begins while the rest of the utterance is
  still being generated (first chunk ≈ 200 ms).
* **Sentence-level LLM streaming.** ``stream_llm_response()`` buffers the
  LLM token stream to sentence boundaries and speaks each sentence the
  moment it completes — speech overlaps with the LLM still writing the rest
  of the turn.

Everything is local and offline after a **one-time** download of the model
and voice sample (≈400 MB into the Hugging Face cache). Only SENSEI's news
and data fetching touches the internet.

Installation::

    pip install pocket-tts sounddevice

    # Linux only — keep PyTorch CPU-only (avoid the multi-GB CUDA wheel):
    pip install torch --index-url https://download.pytorch.org/whl/cpu

Environment overrides (all optional, ``SENSEI_*`` convention):

    SENSEI_POCKET_VOICE          voice name, or a .wav / .safetensors path     (jane)
    SENSEI_POCKET_QUANTIZE       1/true → int8 model, 0/false → fp32              (1)
    SENSEI_POCKET_LANGUAGE       language config ("english", "french_24l", …)  (english)
    SENSEI_POCKET_CACHE_DIR      directory for cached voice .safetensors files  (models/pocket)
    SENSEI_POCKET_TEMP           sampling temperature (lower = steadier,          (0.85)
                                 higher = more expressive/livelier)
    SENSEI_POCKET_EOS_THRESHOLD  stop threshold (higher = shorter utterances)    (-4.0)
    SENSEI_POCKET_PREBUFFER_MS   audio buffered before playback starts (ms)      (250)
    SENSEI_POCKET_LATENCY_MS     sounddevice ring-buffer depth (ms)              (200)

Usage::

    from sensei.tts_engine import PocketTTSEngine

    engine = PocketTTSEngine()      # voice="jane" by default (calm, FRIDAY-style)
    engine.load()                   # model + voice state, once, at startup
    engine.set_voice("cosette")     # switch anytime — cached states reload fast
    engine.speak("Good morning, boss.")

    # low-latency: speak each sentence as the LLM streams it
    engine.stream_llm_response(llm_text_chunks)
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Project-local cache dirs (both already covered by .gitignore).
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_DEFAULT_CACHE_DIR = _PROJECT_ROOT / "models" / "pocket"
_DEFAULT_OUT_DIR = _PROJECT_ROOT / "voice_samples"

# Pre-made English voices (kyutai/tts-voices). Female-priority list first —
# pick from it unless you have a specific reason not to.
FEMALE_VOICES = (
    "fantine", "jane", "cosette", "anna", "azelma", "caro_davy",
    "eponine", "eve", "mary", "vera", "alba",
)
ALL_VOICES = (
    "alba", "anna", "azelma", "bill_boerst", "caro_davy", "charles",
    "cosette", "eponine", "eve", "fantine", "george", "jane", "jean",
    "javert", "marius", "mary", "michael", "paul", "peter_yearsley",
    "stuart_bell", "vera",
)

_DEFAULT_VOICE = "jane"  # calm, composed — closest to a FRIDAY-style assistant
_DEFAULT_LANGUAGE = "english"
_DEFAULT_QUANTIZE = True  # 4 GB budget — int8 shrinks the model footprint
# Sampling temperature: 0.7 (library default) is steady but a touch flat;
# 0.85 adds warmth/life without risking garbled words. Tune via
# SENSEI_POCKET_TEMP in .env (lower = calmer, higher = more expressive).
_DEFAULT_TEMP = 0.85

# Synthesis runs in a background thread (pipelined playback) so the next
# sentence decodes while the current one plays. 64 buffered chunks ≈ a few
# seconds of decode head-start; backpressure stops the producer when full.
_PIPELINE_QUEUE_DEPTH = 64

# Playback tuning — the two knobs for "stammering" audio on slow CPUs.
# PocketTTS decodes in bursts (fast chunk, then CPU pause); if the speaker
# buffer runs dry during a pause you hear stutter. Pre-buffering ~250 ms
# before starting playback absorbs the bursts (first-audio ≈ 200 ms synth +
# 250 ms buffer). On a 4 GB machine under memory pressure, lower the value
# via SENSEI_POCKET_PREBUFFER_MS=150 only if speech sounds smooth. The
# device rate is 44.1/48 kHz — we stream 24 kHz and let PortAudio resample,
# so keep the ring buffer deep.
_DEFAULT_PREBUFFER_MS = 250
_DEFAULT_LATENCY_MS = 200
_PLAYBACK_BLOCKSIZE = 2048      # write granularity (~85 ms @ 24 kHz)


def _env_str(key: str, default: str) -> str:
    return os.environ.get(key, "").strip() or default


def _env_bool(key: str, default: bool) -> bool:
    raw = os.environ.get(key, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _env_float(key: str, default: float) -> float:
    raw = os.environ.get(key, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


# ---------------------------------------------------------------------------
# Speech-text normalisation (fixes words PocketTTS mispronounces)
# ---------------------------------------------------------------------------
# PocketTTS has no phonemiser — raw text goes straight into a SentencePiece
# tokenizer, so technical units ("26.2°C", "15.1 km/h WNW"), symbols and
# Latin abbreviations are often read out wrongly. We rewrite them into plain
# speech-friendly words *before* synthesis. Pure text transform: no audio,
# no network, applied on every utterance in both the demo and the LiveKit
# adapter (both call synthesize()/synthesize_stream()).

# Compound units first (longest wins — "km/h" must not be split by "km").
_SPEAK_COMPOUND_UNITS = (
    ("km/h", "kilometers per hour"),
    ("kmph", "kilometers per hour"),
    ("kph", "kilometers per hour"),
    ("mph", "miles per hour"),
    ("mbps", "megabits per second"),
    ("kbps", "kilobits per second"),
    ("GHz", "gigahertz"),
    ("MHz", "megahertz"),
    ("kHz", "kilohertz"),
    ("GB", "gigabytes"),
    ("MB", "megabytes"),
    ("TB", "terabytes"),
)

# Simple units — matched as whole words so "km" never matches inside "km/h"
# (already expanded above) or inside normal words.
_SPEAK_UNIT_WORDS = {
    "km": "kilometers",
    "cm": "centimeters",
    "mm": "millimeters",
    "m": "meters",
    "kg": "kilograms",
    "g": "grams",
    "ml": "milliliters",
    "hz": "hertz",
}

# Standalone compass points (weather reports: "15.1 km/h WNW").
_SPEAK_COMPASS = {
    "N": "north", "S": "south", "E": "east", "W": "west",
    "NE": "northeast", "NW": "northwest",
    "SE": "southeast", "SW": "southwest",
    "NNE": "north northeast", "NNW": "north northwest",
    "ENE": "east northeast", "WNW": "west northwest",
    "ESE": "east southeast", "WSW": "west southwest",
    "SSE": "south southeast", "SSW": "south southwest",
}

# Latin abbreviations the LLM likes to emit but the voice garbles.
_SPEAK_LATIN = (
    ("e.g.", "for example"),
    ("i.e.", "that is"),
    ("etc.", "et cetera"),
    ("vs.", "versus"),
    ("vs", "versus"),
    ("approx.", "approximately"),
    ("min.", "minutes"),
    ("max.", "maximum"),
)

# Symbols that trip up the tokenizer.
_SPEAK_SYMBOLS = (
    ("&", " and "),
    ("→", " to "),
    ("->", " to "),
    ("±", " plus or minus "),
    ("…", "."),
)

_COMPASS_PATTERN = re.compile(
    r"\b(" + "|".join(sorted(_SPEAK_COMPASS, key=len, reverse=True)) + r")\b"
)


# Brand name — the SentencePiece tokenizer garbles "SENSEI" into some other
# word, so it's rewritten to phonetic spelling before synthesis. Preserves
# the possessive ("SENSEI's" → "sen say's").
_SENSEI_PATTERN = re.compile(r"\bSENSEI(?:'S)?\b", re.IGNORECASE)


def _speak_sensei(m: re.Match[str]) -> str:
    return "sen say's" if "'" in m.group(0) else "sen say"


def _normalize_speech_text(text: str) -> str:
    """Rewrite units/symbols/abbreviations into plain spoken words.

    PocketTTS reads raw text through a SentencePiece tokenizer with no
    phonemiser, so "26.2°C" or "15.1 km/h WNW" come out garbled. This
    rewrites them to what a human would say ("26.2 degrees celsius",
    "15.1 kilometers per hour west northwest") so the voice sounds
    natural and correct. Idempotent and cheap — safe to call on every
    utterance.
    """
    if not text:
        return text
    t = text
    # Brand name first — before any unit/compass rules, so "sen say" is
    # never mangled by a later rewrite. Requires the full 6-letter word,
    # so "sense", "senses", "sensitive" etc. are untouched.
    t = _SENSEI_PATTERN.sub(_speak_sensei, t)
    # Compound units — case-insensitive ("Mbps" == "mbps"), but only when
    # directly after a digit ("5 MB", "2.4 GHz"). A bare substring match
    # would corrupt ordinary words: "MB" inside "umbrella" or "December"
    # must never become "megabytes".
    for src, dst in _SPEAK_COMPOUND_UNITS:
        t = re.sub(
            rf"(\d)\s*{re.escape(src)}\b", rf"\1 {dst}", t,
            flags=re.IGNORECASE,
        )
    # Latin abbreviations FIRST — plain string replace is safe here (a
    # dotted token like "e.g." never appears inside a real word) and it
    # must run before the single-letter unit rules, or the "g" in "e.g."
    # would be rewritten to "grams".
    for src, dst in _SPEAK_LATIN:
        if src.endswith("."):
            t = t.replace(src, dst)
        else:
            # Bare "vs" (no period) still needs a word boundary.
            t = re.sub(rf"\b{re.escape(src)}\b", dst, t)
    # Degrees — °C/°F first (longest), then a bare degree sign.
    t = t.replace("°C", " degrees celsius")
    t = t.replace("°F", " degrees fahrenheit")
    t = t.replace("°", " degrees")
    # Percent, attached to a number or standalone.
    t = re.sub(r"(?<=\d)\s*%", " percent", t)
    t = t.replace("%", " percent")
    # Whole-word simple units, only when directly after a digit ("5 km",
    # "2 kg") — never inside words ("I'm" must not become "I'meters").
    # Multi-letter units are case-insensitive ("5 KM" ok); single letters
    # m/g are lowercase-only so "5M shares" and "5G network" stay intact.
    for unit, spoken in _SPEAK_UNIT_WORDS.items():
        flags = re.IGNORECASE if len(unit) > 1 else 0
        t = re.sub(
            rf"(\d)\s*{re.escape(unit)}\b", rf"\1 {spoken}", t, flags=flags
        )
    # Symbols.
    for src, dst in _SPEAK_SYMBOLS:
        t = t.replace(src, dst)
    # Standalone compass points (uppercase only — "W" alone, not "w").
    t = _COMPASS_PATTERN.sub(lambda m: _SPEAK_COMPASS[m.group(1)], t)
    return t


# ---------------------------------------------------------------------------
# Sentence splitting (streaming LLM text → speakable chunks)
# ---------------------------------------------------------------------------

_SENTENCE_ABBREVS = {
    "mr", "mrs", "ms", "dr", "st", "vs", "etc", "e.g", "i.e", "no", "jr",
    "sr", "prof", "inc", "ltd", "corp", "co", "u.s", "u.k", "a.m", "p.m",
}


def _is_sentence_end(text: str, match: re.Match[str]) -> bool:
    """True if the punctuation at ``match`` really ends a sentence.

    Rejects common abbreviations ("Mr.", "Dr.", "U.S.", "No.") and
    single-letter initials so they don't create jarring mid-stream splits.
    """
    words = text[: match.start()].split()
    word = words[-1].strip().lower() if words else ""
    if not word:
        return True
    return len(word) >= 2 and word not in _SENTENCE_ABBREVS


def _pop_complete_sentence(text: str) -> tuple[str | None, str]:
    """Split the first completed sentence off ``text``.

    Returns ``(None, text)`` while no sentence has ended yet. Sentence
    endings are ``. ! ? …`` followed by whitespace or end-of-text.
    """
    for match in re.finditer(r"[.!?…](\s+|$)", text):
        if _is_sentence_end(text, match):
            end = match.end()
            return text[:end].strip(), text[end:]
    return None, text


_STREAM_SENTENCE_MAX_CHARS = 100


def _iter_sentences(
    text_chunks: Iterable[str],
    max_chars: int = _STREAM_SENTENCE_MAX_CHARS,
) -> Iterator[str]:
    """Yield speech-ready sentences from a streaming text source.

    Yields each completed sentence as soon as it arrives, and also flushes
    buffers that grow past ``max_chars`` without a sentence boundary — LLM
    text streams in word-sized chunks, and waiting for a full stop would
    delay the first audio by seconds.
    """
    buffer = ""
    for chunk in text_chunks:
        if not chunk:
            continue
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


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

class _PlaybackError(RuntimeError):
    """Speakers unavailable — audio should be routed to a WAV file instead."""


class PocketTTSEngine:
    """Local, offline text-to-speech via Kyutai Pocket TTS.

    Parameters
    ----------
    voice:
        Pre-made voice name ("fantine", "jane", "cosette", …), a local
        ``.wav``/``.mp3`` to clone, a ``hf://`` / ``https://`` audio URL, or
        a previously cached ``.safetensors`` file. Defaults to
        ``SENSEI_POCKET_VOICE`` or ``"fantine"``.
    quantize:
        Load the model in int8 (halves its footprint). Defaults to
        ``SENSEI_POCKET_QUANTIZE`` or ``True``.
    language:
        Built-in language config (see ``TTSModel.load_model``). Defaults to
        ``SENSEI_POCKET_LANGUAGE`` or ``"english"``.
    cache_dir:
        Where voice ``.safetensors`` caches live. Defaults to
        ``SENSEI_POCKET_CACHE_DIR`` or ``models/pocket``.
    temp:
        Sampling temperature — lower (e.g. 0.5) sounds steadier/more
        neutral, higher is more expressive. Defaults to
        ``SENSEI_POCKET_TEMP`` or 0.7.
    eos_threshold:
        End-of-speech threshold — raise (e.g. -2.0) to end utterances
        sooner (less trailing audio, less CPU). Defaults to
        ``SENSEI_POCKET_EOS_THRESHOLD`` or -4.0.
    noise_clamp:
        Optional noise ceiling; leave None unless you hear artifacts.

    The engine is single-threaded by design: synthesis is CPU-bound and
    calls are blocking. ``speak()``/``stream_llm_response()`` are safe to
    call from a single conversation loop; don't drive them from multiple
    threads at once.
    """

    def __init__(
        self,
        *,
        voice: str | None = None,
        quantize: bool | None = None,
        language: str | None = None,
        cache_dir: str | Path | None = None,
        temp: float | None = None,
        eos_threshold: float | None = None,
        noise_clamp: float | None = None,
    ) -> None:
        self._voice = voice or _env_str("SENSEI_POCKET_VOICE", _DEFAULT_VOICE)
        self._quantize = _env_bool("SENSEI_POCKET_QUANTIZE", _DEFAULT_QUANTIZE) if quantize is None else quantize
        self._language = language or _env_str("SENSEI_POCKET_LANGUAGE", _DEFAULT_LANGUAGE)
        self._cache_dir = Path(
            cache_dir or _env_str("SENSEI_POCKET_CACHE_DIR", str(_DEFAULT_CACHE_DIR))
        )
        self._temp = (
            _env_float("SENSEI_POCKET_TEMP", _DEFAULT_TEMP) if temp is None else temp
        )
        self._eos_threshold = (
            _env_float("SENSEI_POCKET_EOS_THRESHOLD", -4.0)
            if eos_threshold is None
            else eos_threshold
        )
        self._noise_clamp = noise_clamp  # no env default — leave model default
        self._lock = threading.Lock()
        self._model: Any | None = None      # TTSModel (lazy, once)
        self._voice_state: dict | None = None  # cached KV state for `voice`

    # -- public state ------------------------------------------------------

    @property
    def voice(self) -> str:
        """The selected voice (name or audio/cache path)."""
        return self._voice

    @property
    def quantize(self) -> bool:
        return self._quantize

    @property
    def language(self) -> str:
        return self._language

    @property
    def sample_rate(self) -> int:
        """Output sample rate (24 kHz for Pocket TTS)."""
        self._ensure_loaded()
        return int(self._model.sample_rate)

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    @staticmethod
    def available_voices() -> tuple[str, ...]:
        """Pre-made English voices, female voices first."""
        return FEMALE_VOICES + tuple(v for v in ALL_VOICES if v not in FEMALE_VOICES)

    # -- lifecycle ----------------------------------------------------------

    def load(self) -> "PocketTTSEngine":
        """Load the model + voice state (idempotent, thread-safe).

        Call this at startup so the heavy work happens before the first
        utterance. First run downloads the model and voice sample (~400 MB,
        one-time); afterwards it's fully offline. The model stays resident
        until :meth:`close`; the voice state is (re)loaded from its
        safetensors cache whenever it's missing or the voice changed, which
        is cheap — so :meth:`set_voice` can just call this again.
        """
        with self._lock:
            if self._model is None:
                model = _load_model(
                    language=self._language,
                    quantize=self._quantize,
                    temp=self._temp,
                    eos_threshold=self._eos_threshold,
                    noise_clamp=self._noise_clamp,
                )
                self._model = model
            if self._voice_state is None:
                # Only (re)load the voice state when it's missing — or the
                # voice changed (set_voice clears it to force a reload).
                self._voice_state = _load_voice_state(
                    self._model, self._voice, self._cache_dir
                )
            logger.info(
                "PocketTTS ready — voice=%r language=%r quantize=%s @ %d Hz "
                "(≈%d MB model resident)",
                self._voice, self._language, self._quantize,
                self._model.sample_rate, _model_estimate_mb(self._quantize),
            )
            return self

    def set_voice(self, voice: str) -> None:
        """Switch voices at runtime — cached safetensors states reload fast.

        Accepts the same inputs as the constructor ``voice`` argument: a
        pre-made name ("jane", "fantine", "cosette", …), a local
        ``.wav``/``.mp3`` to clone, or a ``.safetensors`` file. The model
        stays loaded; only the (cached) voice state is swapped.
        """
        voice = (voice or "").strip()
        if not voice:
            raise ValueError("voice must not be empty")
        if voice == self._voice and self._voice_state is not None:
            return
        old_voice, old_state = self._voice, self._voice_state
        self._voice = voice
        self._voice_state = None
        try:
            self.load()
        except Exception:
            # Roll back so a bad voice name never strands the engine.
            self._voice, self._voice_state = old_voice, old_state
            raise
        logger.info("PocketTTS voice switched to %r", voice)

    def close(self) -> None:
        """Release the model and voice state (frees RAM; reload on next use)."""
        with self._lock:
            self._model = None
            self._voice_state = None

    def _ensure_loaded(self) -> None:
        if self._model is None:
            self.load()

    # -- synthesis ----------------------------------------------------------

    def synthesize(self, text: str) -> "Any":
        """Synthesize ``text`` → full mono float32 PCM (numpy array, 24 kHz).

        Convenience for saving to WAV or feeding other tools. For live
        playback prefer :meth:`synthesize_stream` + :meth:`play` or just
        :meth:`speak`.
        """
        import numpy as np  # lazy — kept out of the module's import path

        text = _normalize_speech_text(text)
        self._ensure_loaded()
        # copy_state=True (default) copies the KV state per call so
        # `_voice_state` stays reusable for every utterance — don't set it
        # to False or only the first sentence will speak.
        audio = self._model.generate_audio(self._voice_state, text)
        # Zero-copy view: CPU tensor → numpy (no extra allocation).
        return np.asarray(audio, dtype=np.float32)

    def synthesize_stream(self, text: str) -> Iterator["Any"]:
        """Synthesize ``text``, yielding mono float32 PCM chunks as generated.

        Playback can start on the first chunk (~200 ms) while the rest of
        the utterance is still being produced.
        """
        import numpy as np  # lazy

        text = _normalize_speech_text(text)
        self._ensure_loaded()
        # Same copy_state note as synthesize() — keep the default so the
        # voice state survives every streaming call.
        for chunk in self._model.generate_audio_stream(self._voice_state, text):
            yield np.asarray(chunk, dtype=np.float32)

    # -- playback -----------------------------------------------------------

    def play(self, audio_chunks: Iterable["Any"]) -> None:
        """Play an iterable of float32 PCM chunks through the default speakers.

        **Pipelined anti-stutter design.** The ``audio_chunks`` generator
        (CPU-bound model decode) runs in a background thread while playback
        proceeds in the caller. A bounded queue lets synthesis run ahead by
        up to ``_PIPELINE_QUEUE_DEPTH`` chunks, so on a slow local CPU the
        next sentence decodes *while* the current one plays instead of
        after — the reason it used to stammer. ~250 ms of audio is held
        before the first write (``SENSEI_POCKET_PREBUFFER_MS``) and the
        ring buffer is deep (``SENSEI_POCKET_LATENCY_MS``); raise both if
        the CPU still can't keep up.

        Raises :class:`_PlaybackError` if sounddevice is missing or no audio
        device can be opened — callers (e.g. :meth:`speak`) can then fall
        back to writing a WAV file instead of crashing the loop. Errors from
        the ``audio_chunks`` generator itself (synthesis failures) are *not*
        wrapped — they propagate as-is so they're never mistaken for a
        speaker problem.

        Windows note: if the default device uses the MME host API, PortAudio
        may ignore ``latency`` below the API's floor (~200 ms) — that's
        normal and only means a slightly larger playback delay, not stutter.
        """
        import queue as _queue

        import numpy as np  # lazy

        try:
            import sounddevice as sd
        except ImportError as exc:  # pragma: no cover — env dependent
            raise _PlaybackError(
                "sounddevice is not installed — run 'pip install sounddevice'"
            ) from exc

        prebuffer_samples = int(
            _env_float("SENSEI_POCKET_PREBUFFER_MS", _DEFAULT_PREBUFFER_MS)
            / 1000.0
            * self.sample_rate
        )

        # ── Pipeline: decode in a background thread, play in this one. ──
        q: _queue.Queue = _queue.Queue(maxsize=_PIPELINE_QUEUE_DEPTH)
        stop = threading.Event()
        errors: list[BaseException] = []

        def _produce() -> None:
            try:
                for chunk in audio_chunks:
                    if stop.is_set():
                        return
                    q.put(np.asarray(chunk, dtype=np.float32))
            except BaseException as exc:  # synthesis failure → sentinel
                errors.append(exc)
                q.put(None)
            else:
                q.put(None)  # end-of-stream sentinel

        producer = threading.Thread(
            target=_produce, name="pocket-tts-synth", daemon=True
        )
        producer.start()

        try:
            # ── Prebuffer: hold ~250 ms so playback never starts dry. ──
            held: list[np.ndarray] = []
            held_samples = 0
            finished = False  # True if the EOS sentinel was already consumed
            while held_samples < prebuffer_samples:
                item = q.get()
                if item is None:
                    finished = True  # short utterance — nothing more
                    break
                held.append(item)
                held_samples += item.size
            if errors:  # synthesis failed before any audio — surface it
                raise errors[0]

            # ── Open the stream, dump the buffer, then stream it. ────────
            try:
                out = sd.OutputStream(
                    samplerate=self.sample_rate,
                    channels=1,
                    dtype="float32",
                    blocksize=_PLAYBACK_BLOCKSIZE,
                    latency=_env_float("SENSEI_POCKET_LATENCY_MS", _DEFAULT_LATENCY_MS)
                    / 1000.0,
                )
            except Exception as exc:
                raise _PlaybackError(
                    f"could not open audio output: {exc}"
                ) from exc

            def _write(data: np.ndarray) -> None:
                """Write one chunk; device errors abort the pipeline."""
                try:
                    out.write(data)
                except Exception as exc:
                    raise _PlaybackError(str(exc)) from exc

            with out:
                if held:
                    _write(np.concatenate(held).reshape(-1, 1))
                if not finished:  # EOS already consumed by the prebuffer
                    while True:
                        item = q.get()
                        if item is None:
                            break
                        _write(item.reshape(-1, 1))
        finally:
            # Every exit path — normal end, device error, Ctrl+C, even an
            # unexpected exception — stops the worker and joins it. The
            # get_nowait() frees one slot so a producer blocked on the
            # full queue wakes, sees `stop`, and exits.
            stop.set()
            try:
                q.get_nowait()
            except _queue.Empty:
                pass
            producer.join(timeout=2)

        if errors:  # synthesis failed mid-playback — surface it after the
            raise errors[0]  # already-heard audio finishes

    def speak(self, text: str) -> None:
        """Synthesize ``text`` and play it back immediately.

        Streams synthesis→playback (first audio ≈ 200 ms). If the speakers
        are unavailable the utterance is written to a WAV file under
        ``voice_samples/`` and a warning is logged, so a missing audio
        device never kills the conversation loop.
        """
        text = text.strip()
        if not text:
            return
        self._ensure_loaded()
        try:
            self.play(self.synthesize_stream(text))
        except _PlaybackError as exc:
            fallback = _DEFAULT_OUT_DIR / "tts_fallback.wav"
            path = self.save_wav(text, fallback)
            logger.warning(
                "Playback unavailable (%s) — saved to %s instead", exc, path
            )

    def stream_llm_response(self, text_chunks: Iterable[str]) -> None:
        """Speak a streaming LLM reply, sentence by sentence.

        ``text_chunks`` is any iterable of text fragments — the token
        stream from an LLM/API. Fragments are buffered to sentence
        boundaries and each completed sentence is synthesised + played
        immediately, so speech starts while the rest of the reply is still
        being generated (sentence-level streaming; Pocket TTS itself is
        not a text-streaming model).

        The whole reply is played through **one** audio stream — no
        per-sentence open/close gaps (which also sounded like stutter). If
        playback fails, the full reply is written to a WAV file instead.

        Tip: if your LLM client buffers aggressively, pull it in a
        background thread feeding an ``asyncio.Queue``/``queue.Queue`` and
        pass the consumer side here — then the network keeps streaming
        ahead while we speak.
        """
        self._ensure_loaded()
        # Completed sentences, captured for the WAV fallback below. Note:
        # if the LLM stream dies mid-sentence, the trailing partial inside
        # `_iter_sentences` isn't recoverable here — the fallback file ends
        # at the last completed sentence, which is acceptable.
        parts: list[str] = []

        def _chunks():
            for sentence in _iter_sentences(text_chunks):
                parts.append(sentence)
                yield from self.synthesize_stream(sentence)

        try:
            self.play(_chunks())
        except _PlaybackError as exc:
            full = " ".join(p for p in parts if p.strip())
            if full.strip():
                path = self.save_wav(full, _DEFAULT_OUT_DIR / "tts_fallback.wav")
                logger.warning(
                    "Playback unavailable (%s) — saved reply to %s", exc, path
                )
            else:
                raise

    # -- file output --------------------------------------------------------

    def save_wav(self, text: str, path: str | Path | None = None) -> Path:
        """Synthesize ``text`` and write a 16-bit mono WAV file.

        Defaults to ``voice_samples/tts_<timestamp>.wav`` (gitignored).
        """
        import numpy as np  # lazy
        import soundfile as sf  # already a SENSEI dependency

        self._ensure_loaded()
        out = (
            Path(path)
            if path
            else _DEFAULT_OUT_DIR / f"tts_{time.time_ns() // 1_000_000}.wav"
        )
        out.parent.mkdir(parents=True, exist_ok=True)
        audio = self.synthesize(text)
        sf.write(out, np.asarray(audio, dtype=np.float32), self.sample_rate, subtype="PCM_16")
        logger.info("Saved WAV: %s", out)
        return out


# ---------------------------------------------------------------------------
# Model / voice helpers
# ---------------------------------------------------------------------------

def _load_model(
    *,
    language: str,
    quantize: bool,
    temp: float = 0.7,
    eos_threshold: float = -4.0,
    noise_clamp: float | None = None,
) -> Any:
    """Load the Pocket TTS model (first run downloads weights once)."""
    try:
        from pocket_tts import TTSModel
    except ImportError as exc:
        raise RuntimeError(
            "pocket-tts is not installed. Run:\n"
            "    pip install pocket-tts\n"
            "On Linux, also keep PyTorch CPU-only:\n"
            "    pip install torch --index-url https://download.pytorch.org/whl/cpu"
        ) from exc

    logger.info(
        "Loading PocketTTS model (language=%r, int8=%s, temp=%s) — "
        "first run downloads ~400 MB to the HF cache …",
        language, quantize, temp,
    )
    kwargs: dict[str, Any] = {"language": language, "quantize": quantize}
    if temp is not None:
        kwargs["temp"] = temp
    if eos_threshold is not None:
        kwargs["eos_threshold"] = eos_threshold
    if noise_clamp is not None:
        kwargs["noise_clamp"] = noise_clamp
    model = TTSModel.load_model(**kwargs)
    logger.info("PocketTTS loaded on %s @ %d Hz", model.device, model.sample_rate)
    return model


def _slug(value: str) -> str:
    """'fantine' → 'fantine'; 'hf://…/jane.wav' → 'jane_wav' (safe filename)."""
    return re.sub(r"[^\w\-]+", "_", value).strip("_").lower() or "voice"


def _load_voice_state(model: Any, voice: str, cache_dir: Path) -> dict:
    """Encode the voice once, then cache it as .safetensors for fast reloads.

    First run: ``get_state_for_audio_prompt(voice)`` encodes the voice
    (downloads the sample if needed), then ``export_model_state`` writes a
    small KV-cache file. Later startups load the cache file directly — no
    audio re-encoding, no network, well under a second.
    """
    from pocket_tts import export_model_state

    cache_file = cache_dir / f"{_slug(voice)}.safetensors"

    if cache_file.exists():
        state = model.get_state_for_audio_prompt(str(cache_file))
        logger.info("Voice state loaded from cache: %s", cache_file)
        return state

    logger.info("Encoding voice %r (one-time) …", voice)
    try:
        state = model.get_state_for_audio_prompt(voice)
    except Exception as exc:
        raise RuntimeError(
            f"Could not prepare voice {voice!r} ({exc}).\n"
            f"Pre-made English voices: {', '.join(ALL_VOICES)}\n"
            "Or pass any local .wav/.mp3 to clone a voice."
        ) from exc

    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        export_model_state(state, str(cache_file))
        logger.info("Voice state cached to %s", cache_file)
    except Exception as exc:  # caching is an optimisation — never fatal
        logger.warning("Could not cache voice state to %s: %s", cache_file, exc)
    return state


_MODEL_PARAM_COUNT = 100_000_000  # Pocket TTS is a 100M-parameter model


def _model_estimate_mb(quantize: bool) -> int:
    """Best-effort resident size: 100M params × 1 byte (int8) / 4 (fp32)."""
    return round(_MODEL_PARAM_COUNT * (1 if quantize else 4) / (1024 * 1024))


# ---------------------------------------------------------------------------
# Process-wide singleton — load once, reuse everywhere
# ---------------------------------------------------------------------------

_engine: PocketTTSEngine | None = None
_engine_lock = threading.Lock()


def get_engine(**kwargs: Any) -> PocketTTSEngine:
    """Return the process-wide :class:`PocketTTSEngine`, creating it once.

    The engine (model + voice state) is shared across the whole process so
    the ≈1 GB stays resident and is never duplicated. First call with
    keyword arguments wins; later calls ignore ``kwargs``.
    """
    global _engine
    with _engine_lock:
        if _engine is None:
            _engine = PocketTTSEngine(**kwargs)
        return _engine

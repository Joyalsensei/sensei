"""Ambient proactive voice — SENSEI speaks from the standby process itself.

During a session all speech flows through LiveKit. In *ambient* there is no
agent, so the standby needs its own tiny speaker path for nudges ("Boss,
reminder: ...") — the FRIDAY "Sir, the Mark II is ready" moments.

Path: edge-tts (her usual cloud voice) → mp3 bytes → soundfile decode →
sounddevice playback. If the network/edge is down, it falls back to SAPI5
(pyttsx3 — the same voice the main voice ladder uses as its last resort).
Pure local playback — no LiveKit room needed.

Deliberately small: the standby must stay light (~1% CPU) between nudges, so
nothing here runs except when a nudge actually fires.
"""

from __future__ import annotations

import logging
import os
import tempfile

logger = logging.getLogger(__name__)


def speak(text: str, voice: str | None = None) -> bool:
    """Speak *text* through the default output device. Returns True on success.

    ``voice`` defaults to ``SENSEI_EDGE_VOICE`` (the same override the main
    voice ladder honors) or en-US-AriaNeural. Never raises — every failure
    path logs and returns False so the caller can decide what to do.
    """
    if not text or not text.strip():
        return False
    tmp: str | None = None
    try:
        import asyncio

        import sounddevice as sd
        import soundfile as sf
        from edge_tts import Communicate

        voice = voice or os.environ.get("SENSEI_EDGE_VOICE", "") or "en-US-AriaNeural"

        async def _synth() -> None:
            handle = tempfile.NamedTemporaryFile(suffix=".mp3", delete=False)
            nonlocal tmp
            tmp = handle.name
            handle.close()
            await Communicate(text, voice).save(tmp)

        asyncio.run(_synth())
        data, sr = sf.read(tmp, dtype="float32", always_2d=False)
        sd.play(data, sr)
        sd.wait()
        logger.info("Ambient speak OK (%d chars, edge-tts %s)", len(text), voice)
        return True
    except Exception as exc:
        logger.warning("Ambient speak via edge-tts failed (%s) — trying SAPI5", exc)
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    try:
        import pyttsx3

        engine = pyttsx3.init()
        engine.say(text)
        engine.runAndWait()
        engine.stop()
        logger.info("Ambient speak OK via SAPI5")
        return True
    except Exception as exc:
        logger.warning("Ambient speak via SAPI5 failed: %s", exc)
    return False

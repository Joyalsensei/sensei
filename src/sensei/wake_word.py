"""Wake-word detection — openWakeWord "SENSEI" listener on the mic (FRIDAY 1+2).

Fully local and free: a small ONNX model runs on 16 kHz mono audio captured
with ``sounddevice`` (already a dependency). The custom-trained "SENSEI" model
(openWakeWord Colab — https://github.com/dscripka/openWakeWord) lives at
``models/sensei.onnx`` by default (see ``SENSEI_WAKE_MODEL``). Until a model
file exists the listener reports ``available=False`` and the standby simply
skips wake-by-name — it never crashes, and Caps Lock still works.

Design notes (see FRIDAY_STEPS_1_2_DESIGN.md):

* ~80 ms frames (1280 samples @ 16 kHz), like the reference implementation.
* The mic stream is only open while the standby is listening. ``stop()``
  closes it — this is the mic handoff the agent needs, because the voice
  agent grabs the microphone exclusively while a session runs.
* Detections are cooldown-gated so one "SENSEI" never triggers twice.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)

_SAMPLE_RATE = 16000
_BLOCK_SIZE = 1280  # 80 ms
_DEFAULT_COOLDOWN_S = 2.0


class WakeWordListener:
    """Open the mic, run the wake model, fire ``on_detected`` on a hit."""

    def __init__(
        self,
        model_path: str | Path | None,
        threshold: float = 0.5,
        device: str | int | None = None,
        on_detected: Callable[[], None] | None = None,
    ) -> None:
        self._model_path = Path(model_path) if model_path else None
        self._threshold = threshold
        self._device = device
        self._on_detected = on_detected
        self._model = None  # openwakeword.Model — loaded lazily on start()
        self._stream = None  # sounddevice.InputStream
        self._running = False
        self._last_detected_at = 0.0
        self._restart_failures = 0  # consecutive reopen attempts (backoff)
        self._lock = threading.Lock()

    # ── Status ─────────────────────────────────────────────────────────

    @property
    def available(self) -> bool:
        """True when a wake model file exists (wake-by-name is possible)."""
        return self._model_path is not None and self._model_path.exists()

    @property
    def running(self) -> bool:
        return self._running

    @property
    def model_name(self) -> str:
        """The wake word the model was trained on (file stem, e.g. ``sensei``)."""
        if self._model_path is None:
            return ""
        return self._model_path.stem.lower()

    # ── Lifecycle — start() opens the mic, stop() releases it ─────────

    def start(self) -> bool:
        """Open the mic and begin listening. Returns False if unavailable."""
        if self._running:
            return True
        if not self.available:
            logger.warning(
                "No wake-word model at %s — wake-by-name disabled "
                "(train one at the openWakeWord Colab, or set SENSEI_WAKE_MODEL)",
                self._model_path,
            )
            return False
        try:
            self._load_model()
        except Exception as exc:
            self._model = None
            logger.warning("Wake-word model load failed: %s", exc)
            return False
        # Declare intent BEFORE opening: _open_stream()'s race guard keeps the
        # mic off if stop()/quiet wins mid-open, so a fresh start must already
        # count as "wanted". A failed open resets _running to False itself.
        with self._lock:
            self._running = True
        if not self._open_stream():
            return False
        self._restart_failures = 0
        # Monitor the stream in the background: if the device dies (headphone
        # / Bluetooth swap, audio-stack hiccup) the stream goes inactive with
        # no event — the watcher reopens it so wake-by-name survives instead
        # of silently going deaf.
        threading.Thread(
            target=self._watch_stream,
            daemon=True,
            name="sensei-wake-monitor",
        ).start()
        return True

    def _load_model(self) -> None:
        """Load (once) the openWakeWord model — idempotent."""
        if self._model is not None:
            return
        from openwakeword import Model

        self._model = Model(
            wakeword_models=[str(self._model_path)],
            inference_framework="onnx",
        )
        logger.info(
            "Wake-word model loaded: '%s' (threshold %.2f)",
            self.model_name,
            self._threshold,
        )

    def _device_label(self, sd, device) -> str:
        """Human-readable name of the mic actually in use (for the log)."""
        try:
            if device not in (None, ""):
                return str(sd.query_devices(device)["name"])
            default = sd.default.device
            if isinstance(default, tuple):
                default = default[0]
            return str(sd.query_devices(default)["name"])
        except Exception:
            return str(device) if device else "system default"

    def _open_stream(self) -> bool:
        """(Re)open the mic input stream and start capture.

        Shared by ``start()`` and the monitor's auto-reopen. Never leaves a
        half-open stream behind: on failure (or if ``stop()``/quiet won the
        race mid-open) the stream is closed and ``_running`` stays False.
        """
        import sounddevice as sd

        kwargs = {
            "samplerate": _SAMPLE_RATE,
            "channels": 1,
            "dtype": "float32",
            "blocksize": _BLOCK_SIZE,
        }
        device_arg = self._device if self._device not in (None, "") else None
        if device_arg is not None:
            kwargs["device"] = device_arg
        try:
            stream = sd.InputStream(callback=self._on_audio, **kwargs)
            stream.start()
        except Exception as exc:
            with self._lock:
                self._stream = None
                self._running = False
            logger.warning("Wake-word listener failed to open mic: %s", exc)
            return False
        label = self._device_label(sd, device_arg)
        with self._lock:
            if not self._running:
                # stop()/quiet won the race — never re-arm a released mic.
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass
                return False
            self._stream = stream
        logger.info(
            "Wake-word listener started (%s) — mic device: %s",
            self.model_name,
            label,
        )
        return True

    _WATCH_INTERVAL_S = 3.0
    _WATCH_MAX_BACKOFF_S = 60.0

    def _watch_stream(self) -> None:
        """Reopen the mic stream if it dies while we're meant to be listening.

        sounddevice gives no reliable "device unplugged" event — the stream
        simply goes inactive after a headphone/Bluetooth swap. This daemon
        thread checks ``stream.active`` every few seconds and reopens with
        exponential backoff (3 s → 6 s → … capped at 60 s), so the wake
        listener recovers on its own when the device comes back.
        """
        delay = self._WATCH_INTERVAL_S
        with self._lock:
            watched = self._stream
        while True:
            time.sleep(delay)
            with self._lock:
                if not self._running:
                    return
                stream = self._stream
                if stream is not watched:
                    # The stream was replaced (new start()/reopen) — that
                    # opener runs its own monitor; this one stands down.
                    return
                healthy = stream is not None and bool(
                    getattr(stream, "active", False)
                )
            if healthy:
                self._restart_failures = 0
                delay = self._WATCH_INTERVAL_S
                continue
            logger.warning(
                "Wake-word mic stream lost — reopening (attempt %d)",
                self._restart_failures + 1,
            )
            if self._open_stream():
                self._restart_failures = 0
                delay = self._WATCH_INTERVAL_S
                logger.info("Wake-word mic stream reopened")
            else:
                self._restart_failures += 1
                delay = min(
                    self._WATCH_INTERVAL_S * (2 ** self._restart_failures),
                    self._WATCH_MAX_BACKOFF_S,
                )

    def stop(self) -> None:
        """Close the mic stream (release it for the voice agent)."""
        with self._lock:
            self._running = False
            stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        logger.debug("Wake-word listener stopped (mic released)")

    # ── Audio path ─────────────────────────────────────────────────────

    def _on_audio(self, indata, frames: int, time_info, status) -> None:
        # Called on sounddevice's audio thread — keep it light. The model's
        # predict() is a few ms on CPU; the user callback is dispatched to a
        # thread so audio capture never blocks on it.
        if not self._running or self._model is None:
            return
        try:
            clip = indata[:, 0]  # mono float32
            scores = self._model.predict(clip)
            score = float(scores.get(self.model_name, 0.0))
        except Exception:
            return  # never let the audio thread die on a model hiccup
        if score < self._threshold:
            return
        now = time.monotonic()
        if now - self._last_detected_at < _DEFAULT_COOLDOWN_S:
            return
        self._last_detected_at = now
        logger.info("Wake word '%s' detected (score %.2f)", self.model_name, score)
        if self._on_detected is not None:
            threading.Thread(target=self._on_detected, daemon=True).start()

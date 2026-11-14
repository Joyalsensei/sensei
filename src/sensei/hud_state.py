"""Live HUD state — one tiny JSON file + an in-process event bus shared by
SENSEI and the HUD.

The voice agent publishes what it's doing right now (idle / listening /
thinking / speaking — whatever LiveKit reports via ``agent_state_changed``)
through :func:`publish_event`. Two delivery paths:

* **File** — every state change is mirrored to a small JSON file so a
  *separate-process* HUD (standalone ``sensei-agent dashboard`` or the
  Windows autostart) can pick it up. The file is deleted when the session
  ends, so a leftover HUD shows "offline" instead of a wrong color.
* **In-process bus** — subscribers (the dashboard's WebSocket endpoint)
  receive every event immediately, which is how the orb reacts *live* in
  ``console`` mode instead of polling.

Path: ``Documents/sensei_notes/sensei_hud_state.json`` — same folder as the
memory database, so everything SENSEI persists lives in one place. Writes
are atomic (write-then-rename) so the HUD can never read a half-written file.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

_STORE_DIR = Path.home() / "Documents" / "sensei_notes"
_STATE_FILE = _STORE_DIR / "sensei_hud_state.json"

_lock = threading.Lock()

# In-process subscribers — callables taking one ``dict`` (the event). Fed from
# any thread (the voice agent's loop), read by the HUD's WebSocket endpoint.
_subscribers: set[Callable[[dict], None]] = set()

# Optional command handler — registered by the voice agent when a session is
# live (console mode) so the HUD page can control SENSEI (mute / mic / end
# session). ``None`` when no agent is running (standalone dashboard) — the
# page then disables its controls.
_command_handler: Callable[[str, dict], dict] | None = None


def register_command_handler(fn: Callable[[str, dict], dict]) -> None:
    """Register the live agent's command handler (console mode only)."""
    global _command_handler
    _command_handler = fn


def unregister_command_handler() -> None:
    """Clear the handler (agent session ended)."""
    global _command_handler
    _command_handler = None


def execute_command(action: str, payload: dict | None = None) -> dict:
    """Run a control command (mic/speak/end) against the live agent.

    Returns ``{"ok": False, "error": ...}`` when SENSEI isn't running (the
    standalone dashboard case) or the handler raised. Never raises itself —
    the HUD must never be able to break SENSEI.
    """
    handler = _command_handler
    if handler is None:
        return {"ok": False, "error": "SENSEI isn't running — start the console to wake her"}
    try:
        result = handler(action, payload or {})
        return result if isinstance(result, dict) else {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def write_state(state: str) -> None:
    """Record the agent's current state (idle/listening/thinking/speaking/...)."""
    try:
        _STORE_DIR.mkdir(parents=True, exist_ok=True)
        payload = {"state": state, "ts": time.time()}
        tmp = _STATE_FILE.with_suffix(".tmp")
        with _lock, open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp, _STATE_FILE)
    except Exception:
        logger.debug("HUD state write failed", exc_info=True)


def subscribe(fn: Callable[[dict], None]) -> None:
    """Register ``fn`` to receive every published HUD event (live, in-process)."""
    with _lock:
        _subscribers.add(fn)


def unsubscribe(fn: Callable[[dict], None]) -> None:
    """Remove a previously registered subscriber."""
    with _lock:
        _subscribers.discard(fn)


def _fan_out(event: dict) -> None:
    """Deliver one event to every in-process subscriber. Never raises."""
    with _lock:
        subs = list(_subscribers)
    for fn in subs:
        try:
            fn(event)
        except Exception:
            logger.debug("HUD subscriber failed", exc_info=True)


def publish_event(event_type: str, payload: dict[str, Any] | None = None) -> None:
    """Publish one HUD event: ``{"type": ..., **payload, "ts": ...}``.

    ``state`` events are also mirrored to the state file (the cross-process
    path for standalone HUDs); all events are fanned out to in-process
    subscribers (the live WebSocket path). Never raises — the HUD must not
    be able to break SENSEI.
    """
    if event_type == "state":
        write_state(str((payload or {}).get("state", "idle")))
    elif event_type == "pipeline":
        write_pipeline((payload or {}).get("stages") or {})
    event: dict[str, Any] = {"type": event_type, "ts": time.time()}
    if payload:
        event.update(payload)
    _fan_out(event)


def read_state() -> dict:
    """The current state dict, or ``{}`` when SENSEI isn't running."""
    try:
        with _lock, open(_STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except Exception:
        logger.debug("HUD state read failed", exc_info=True)
        return {}


def clear_state() -> None:
    """Delete the state file (session ended) so the HUD shows offline.

    Also notifies in-process subscribers immediately — a live HUD shouldn't
    wait for its slow fallback poll to notice the session ended.
    """
    try:
        with _lock:
            _STATE_FILE.unlink(missing_ok=True)
    except Exception:
        logger.debug("HUD state clear failed", exc_info=True)
    _fan_out({"type": "state", "state": "offline", "ts": time.time()})


# ---------------------------------------------------------------------------
# Voice pipeline timings — last turn's per-stage latency, mirrored to a file so
# a standalone HUD (separate process, no in-process bus) still shows the real
# numbers instead of blanks.
# ---------------------------------------------------------------------------
_PIPELINE_FILE = _STORE_DIR / "sensei_pipeline.json"


def write_pipeline(stages: dict[str, Any]) -> None:
    """Record per-stage latency for the latest turn (ms), e.g. ``{"stt": 420}``."""
    try:
        _STORE_DIR.mkdir(parents=True, exist_ok=True)
        clean: dict[str, int] = {}
        for key, value in (stages or {}).items():
            try:
                clean[str(key)] = int(value)
            except (TypeError, ValueError):
                continue
        payload = {"stages": clean, "ts": time.time()}
        tmp = _PIPELINE_FILE.with_suffix(".tmp")
        with _lock, open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp, _PIPELINE_FILE)
    except Exception:
        logger.debug("Pipeline write failed", exc_info=True)


def read_pipeline() -> dict:
    """The latest per-stage timings, or ``{"stages": {}}`` when none yet."""
    try:
        with _lock, open(_PIPELINE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except FileNotFoundError:
        pass
    except Exception:
        logger.debug("Pipeline read failed", exc_info=True)
    return {"stages": {}}


# ---------------------------------------------------------------------------
# Session-end request — how SENSEI tells the standby WHY a session ended.
# ---------------------------------------------------------------------------
# The voice agent writes this tiny file right before it stops itself (voice
# "goodbye, boss" / "goodnight, SENSEI"). The standby reads it when the agent
# process exits and picks the next mode: "quiet" → mic off; anything else →
# back to ambient (wake-listening). Stored next to the state file in
# Documents/sensei_notes/, deleted by whoever consumed it (the standby) and
# cleared at every agent spawn so a stale reason can never misfire.
_END_REQ_FILE = _STORE_DIR / "sensei_end_request.json"


def write_end_request(reason: str) -> None:
    """Record why the agent is ending the session ("goodbye" / "quiet")."""
    try:
        _STORE_DIR.mkdir(parents=True, exist_ok=True)
        payload = {"reason": reason, "ts": time.time()}
        tmp = _END_REQ_FILE.with_suffix(".tmp")
        with _lock, open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp, _END_REQ_FILE)
    except Exception:
        logger.debug("End-request write failed", exc_info=True)


def read_end_request() -> str | None:
    """The requested end reason, or ``None`` when no request is pending."""
    try:
        with _lock, open(_END_REQ_FILE, encoding="utf-8") as f:
            return str(json.load(f).get("reason", "") or "") or None
    except FileNotFoundError:
        return None
    except Exception:
        logger.debug("End-request read failed", exc_info=True)
        return None


def clear_end_request() -> None:
    """Delete a pending end request (consumed by the standby, or stale)."""
    try:
        with _lock:
            _END_REQ_FILE.unlink(missing_ok=True)
    except Exception:
        logger.debug("End-request clear failed", exc_info=True)

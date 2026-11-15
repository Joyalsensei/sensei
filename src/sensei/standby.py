"""SENSEI standby — the always-on background process (FRIDAY Steps 1+2).

Runs headless at login via the autostart VBS (``pythonw -m sensei standby``,
no window). It hosts the HUD, listens for the wake word ("SENSEI" — when a
custom openWakeWord model is installed), hooks Caps Lock as the talk toggle
(the key's LED is the "listening" indicator), and spawns the full voice agent
in a hidden process on wake. The mic is released while the agent runs and
re-acquired when it ends.

Modes (see FRIDAY_STEPS_1_2_DESIGN.md for the full interaction model):

* **ambient** — wake listener + Caps Lock active; orb dim violet (default).
* **session** — the full voice agent is running in its own hidden process;
  the orb follows the agent's live state (via the state file watcher).
* **quiet** — microphone fully off, no wake word, no accidents; only Caps
  Lock can wake her.

Triggers: the wake word, a Caps Lock tap (ambient↔session), or a ~2 s Caps
Lock hold (quiet on/off). No double-wake: while the agent process is alive a
second trigger is a no-op.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from sensei import hud_state
from sensei.config import cfg
from sensei.wake_word import WakeWordListener

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


class Standby:
    """Background standby: HUD host + wake listener + Caps Lock + agent spawn."""

    def __init__(
        self,
        *,
        idle_minutes: float | None = None,
        no_hud: bool = False,
        agent_command: list[str] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._stop = threading.Event()

        # Mode state machine — "ambient" | "session" | "quiet"
        self._mode = "ambient"

        # Full agent process (spawned on wake; None when not running)
        self._agent_proc: subprocess.Popen | None = None

        # Caps Lock bookkeeping
        self._caps_held = False
        self._caps_down_at = 0.0
        self._led_guard_until = 0.0  # ignore our own keybd_event feedback
        self._kb_listener = None

        # Ambient proactive voice — she speaks up in standby when a reminder
        # is due (SENSEI_AMBIENT_ANNOUNCE=0 disables). Timestamp-gated so one
        # due reminder can't re-announce every poll.
        self._announce_enabled = (
            os.environ.get("SENSEI_AMBIENT_ANNOUNCE", "1").strip() != "0"
        )
        self._ambient_cooldown_until = 0.0

        self._idle_minutes = (
            cfg.sensei_session_idle_minutes if idle_minutes is None else idle_minutes
        )
        self._no_hud = no_hud
        # Overridable for tests / debugging: what `-m sensei serve` normally is.
        # `serve` registers a real LiveKit worker so a room token can dispatch
        # SENSEI; `console` would only use a local mock room the phone can't see.
        if agent_command is None:
            py = Path(sys.executable)
            pythonw = py.with_name("pythonw.exe")
            self._agent_command = [str(pythonw if pythonw.exists() else py), "-m", "sensei", "serve"]
        else:
            self._agent_command = list(agent_command)

        self._wake = WakeWordListener(
            model_path=cfg.sensei_wake_model,
            threshold=cfg.sensei_wake_threshold,
            device=cfg.sensei_wake_device or None,
            on_detected=self._on_wake_detected,
        )

    # ── Mode transitions (thread-safe; mic handoff lives here) ─────────

    def _enter_ambient(self) -> None:
        with self._lock:
            if self._mode == "session":
                # Safety: never leave a live agent behind while calling this
                # "ambient" — the watcher normally handles session end.
                self._end_session()
            self._mode = "ambient"
            self._set_caps_lock(False)
            hud_state.write_state("ambient")
            self._wake.start()  # re-acquire the mic
            logger.info("Standby → ambient")

    def _enter_quiet(self) -> None:
        with self._lock:
            if self._mode == "session":
                self._end_session()
            self._mode = "quiet"
            self._wake.stop()  # mic fully off — hears nothing
            self._set_caps_lock(False)
            hud_state.write_state("quiet")
            logger.info("Standby → quiet (mic off)")

    def _start_session(self) -> None:
        with self._lock:
            if self._mode == "session":
                return  # no double-wake
            if self._agent_proc is not None and self._agent_proc.poll() is None:
                return  # agent already live
            if self._mode == "quiet":
                self._mode = "ambient"
            self._wake.stop()  # release the mic for the agent (exclusive)
            self._mode = "session"
            self._set_caps_lock(True)
            hud_state.write_state("initializing")
            self._spawn_agent()

    def _end_session(self) -> None:
        proc = self._agent_proc
        if proc is not None and proc.poll() is None:
            logger.info("Ending session (exit code request)…")
            try:
                proc.terminate()
            except Exception:
                pass
        # Cleanup (mode → ambient, mic re-acquire) happens in _watch_agent.

    def _on_wake_detected(self) -> None:
        logger.info("Wake word heard — starting session")
        self._start_session()

    # ── Caps Lock: tap = talk toggle, hold ~2 s = quiet ────────────────

    def _on_caps_press(self, key) -> None:
        try:
            if str(getattr(key, "name", "")) != "caps_lock":
                return
            if time.monotonic() < self._led_guard_until:
                return  # our own keybd_event injection
            self._caps_held = True
            self._caps_down_at = time.monotonic()
        except Exception:
            pass

    def _on_caps_release(self, key) -> None:
        try:
            if str(getattr(key, "name", "")) != "caps_lock":
                return
            if time.monotonic() < self._led_guard_until:
                return
            if not self._caps_held:
                return
            self._caps_held = False
            held = time.monotonic() - self._caps_down_at
            if held >= cfg.sensei_quiet_hold_seconds:
                self._toggle_quiet()
            else:
                self._caps_tap()
        except Exception:
            pass

    def _caps_tap(self) -> None:
        with self._lock:
            mode = self._mode
        if mode == "quiet":
            self._enter_ambient()
        elif mode == "ambient":
            self._start_session()
        else:  # session — stop talking
            self._end_session()

    def _toggle_quiet(self) -> None:
        with self._lock:
            mode = self._mode
        if mode == "quiet":
            self._enter_ambient()
        else:
            self._enter_quiet()

    # ── Agent process ──────────────────────────────────────────────────

    # A session that dies this fast after spawning was a crash, not a natural
    # end — surface it on the orb instead of silently returning to ambient.
    _CRASH_WINDOW_S = 20.0
    _CRASH_CLEAR_S = 10.0

    def _spawn_agent(self) -> None:
        env = dict(os.environ)
        env["SENSEI_NO_HUD"] = "1"  # standby already hosts the HUD
        if self._idle_minutes and self._idle_minutes > 0:
            env["SENSEI_SESSION_IDLE_MINUTES"] = str(self._idle_minutes)
        flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
        # Capture the agent's output to a log file (rotated) instead of
        # devnull, so a crash is diagnosable — the agent runs headless with
        # no console to read.
        try:
            from sensei.hud_state import _STORE_DIR

            self._agent_log = _STORE_DIR / "sensei_agent.log"
            if self._agent_log.exists() and self._agent_log.stat().st_size > 1_000_000:
                self._agent_log.unlink()
            self._agent_log_fh = open(self._agent_log, "ab")
        except Exception:
            self._agent_log = None
            self._agent_log_fh = None
        # Drop any stale end-request from a previous run (e.g. a console-mode
        # goodbye with no standby around) so it can never misfire now.
        hud_state.clear_end_request()
        try:
            self._agent_proc = subprocess.Popen(
                self._agent_command,
                cwd=str(_PROJECT_ROOT),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=self._agent_log_fh or subprocess.DEVNULL,
                stderr=subprocess.STDOUT,
                creationflags=flags,
            )
            self._spawned_at = time.monotonic()
            logger.info("Agent spawned (pid %s) — session mode", self._agent_proc.pid)
        except Exception as exc:
            logger.error("Failed to spawn agent: %s", exc)
            self._agent_proc = None
            self._session_cleanup()
            return
        threading.Thread(target=self._watch_agent, daemon=True).start()

    def _watch_agent(self) -> None:
        proc = self._agent_proc
        if proc is None:
            return
        proc.wait()
        elapsed = time.monotonic() - getattr(self, "_spawned_at", time.monotonic())
        if self._agent_log_fh is not None:
            try:
                self._agent_log_fh.close()
            except Exception:
                pass
            self._agent_log_fh = None
        # Did SENSEI end the session HERSELF (voice "goodbye" / "goodnight")?
        # The agent writes the reason just before exiting; read it before the
        # cleanup below so the next mode honors the request (quiet = mic off,
        # otherwise back to ambient wake-listening).
        end_reason = hud_state.read_end_request()
        hud_state.clear_end_request()
        if proc.returncode != 0 and elapsed < self._CRASH_WINDOW_S:
            logger.error(
                "Agent crashed (exit %s after %.0fs) — orb shows error; log: %s",
                proc.returncode, elapsed, self._agent_log,
            )
            tail = self._log_tail()
            if tail:
                logger.error("Agent crash log tail:\n%s", tail)
            self._crash_cleanup()
        elif end_reason == "quiet":
            # "goodnight, SENSEI" — end the session AND go quiet: the mic
            # stays off (no re-acquire), wake word disabled. Caps Lock or the
            # quiet toggle brings her back.
            with self._lock:
                self._agent_proc = None
                self._mode = "quiet"
                self._set_caps_lock(False)
                hud_state.write_state("quiet")
                # NB: _wake.stop() is a no-op on an already-stopped listener;
                # the mic simply is NOT re-acquired — quiet keeps it off.
                self._wake.stop()
            logger.info(
                "Agent session ended (requested quiet) — mic off, standing by"
            )
        else:
            logger.info(
                "Agent session ended (exit %s) — returning to ambient",
                proc.returncode,
            )
            self._session_cleanup()

    def _log_tail(self) -> str:
        if not self._agent_log or not self._agent_log.exists():
            return ""
        try:
            size = self._agent_log.stat().st_size
            with open(self._agent_log, "rb") as f:
                f.seek(max(0, size - 1500))
                return f.read().decode(errors="replace")[-1500:]
        except Exception:
            return ""

    def _crash_cleanup(self) -> None:
        """Agent died abnormally: show the error state briefly, then ambient."""
        with self._lock:
            self._agent_proc = None
            self._mode = "ambient"
            self._set_caps_lock(False)
            hud_state.write_state("error")
            self._wake.start()  # re-acquire the mic either way
        threading.Timer(self._CRASH_CLEAR_S, self._clear_error).start()

    def _clear_error(self) -> None:
        with self._lock:
            # Only clear if we're still idle and nothing new started.
            if self._mode == "ambient" and self._agent_proc is None:
                hud_state.write_state("ambient")

    def _session_cleanup(self) -> None:
        with self._lock:
            self._agent_proc = None
            if self._mode == "session":
                self._mode = "ambient"
            self._set_caps_lock(False)
            if self._mode == "ambient":
                hud_state.write_state("ambient")
                self._wake.start()  # re-acquire the mic for the wake listener
            # quiet stays quiet — the mic must stay off

    # ── Ambient proactive voice ────────────────────────────────────────
    # FUTURE_PLANS: in standby she used to only GLOW when something mattered.
    # Now, while ambient, the standby itself speaks: due reminders (always —
    # the user asked for those), plus watchlist moves and memory-review
    # nudges in daylight hours. All speech funnels through _speak_ambient():
    # one speaker, one shared cooldown, mic handed off while she talks so she
    # can never wake on her own voice.
    _ANNOUNCE_INTERVAL_S = 8.0     # poll cadence
    _SPEAK_COOLDOWN_S = 45.0       # min gap between ANY two ambient lines
    _NUDGE_INTERVAL_S = 300.0      # watchlist/memory checks (every 5 min)

    def _ambient_announcer(self) -> None:
        """Background poller: reminders every tick, nudges on the slower clock."""
        last_nudge_at = 0.0
        while not self._stop.is_set():
            time.sleep(self._ANNOUNCE_INTERVAL_S)
            try:
                self._announce_due_reminders()
            except Exception:
                logger.debug("Ambient announce error", exc_info=True)
            now = time.monotonic()
            if now - last_nudge_at >= self._NUDGE_INTERVAL_S:
                last_nudge_at = now
                try:
                    self._announce_ambient_nudges()
                except Exception:
                    logger.debug("Ambient nudge error", exc_info=True)

    def _speak_ambient(self, spoken: str, alert_text: str | None = None) -> bool:
        """Speak one ambient line with the mic handed off. True when delivered.

        Never speaks over a session or in quiet mode; enforces the shared
        cooldown; publishes an alert line so the hosted HUD shows it too.
        """
        with self._lock:
            if self._mode != "ambient" or self._agent_proc is not None:
                return False
            if time.monotonic() < self._ambient_cooldown_until:
                return False
        with self._lock:
            self._wake.stop()  # she can't wake on her own voice
        with self._lock:
            still_ambient = self._mode == "ambient" and self._agent_proc is None
        if not still_ambient:
            # A session or quiet started mid-handoff — don't talk over it.
            with self._lock:
                if self._mode == "ambient" and self._agent_proc is None:
                    self._wake.start()
                self._ambient_cooldown_until = time.monotonic() + self._SPEAK_COOLDOWN_S
            return False
        try:
            from sensei import hud_state

            hud_state.publish_event(
                "alert", {"text": alert_text if alert_text is not None else spoken}
            )
        except Exception:
            pass  # HUD optional
        ok = False
        try:
            from sensei import ambient_voice

            ok = ambient_voice.speak(spoken)
        except Exception as exc:
            logger.warning("Ambient speak unavailable: %s", exc)
        with self._lock:
            if self._mode == "ambient" and self._agent_proc is None:
                self._wake.start()  # re-arm the wake listener
            self._ambient_cooldown_until = time.monotonic() + self._SPEAK_COOLDOWN_S
        return ok

    def _announce_due_reminders(self) -> None:
        """Speak the earliest due reminder; remove it only when delivered."""
        try:
            from sensei.reminder_store import get_pending_reminders

            due = get_pending_reminders()
        except Exception:
            return
        if not due:
            return
        due.sort(key=lambda r: r.datetime_iso)  # earliest first
        reminder = due[0]
        ok = self._speak_ambient(
            f"Boss, reminder: {reminder.text}.",
            alert_text=f"Reminder due: {reminder.text}",
        )
        if ok:
            # Delivered — clear it (same rule as the in-session proactive
            # agent: a failed TTS must never silently drop a reminder).
            try:
                from sensei.reminder_store import remove_reminder

                remove_reminder(reminder.id)
                logger.info("Ambient reminder delivered: %s", reminder.text)
            except Exception:
                pass

    def _announce_ambient_nudges(self) -> None:
        """Watchlist moves + memory review + upcoming calendar events — daylight
        hours only (no 2 AM nagging)."""
        try:
            from datetime import datetime

            hour = datetime.now().hour
        except Exception:
            hour = 12
        if hour >= 23 or hour < 7:
            return
        try:
            from sensei import ambient_nudges

            for line in ambient_nudges.watchlist_lines():
                spoken = f"Boss, heads-up: {line}"
                if self._speak_ambient(spoken, alert_text=line):
                    break  # one nudge per cycle — the rest wait for the next check
        except Exception:
            logger.debug("Watchlist nudge unavailable", exc_info=True)
        try:
            from sensei import ambient_nudges

            msg = ambient_nudges.memory_review_line()
            if msg and self._speak_ambient(msg):
                ambient_nudges.mark_memory_review_done()
        except Exception:
            logger.debug("Memory-review nudge unavailable", exc_info=True)
        try:
            from sensei import ambient_nudges

            for candidate in ambient_nudges.upcoming_events():
                spoken = f"Boss, {candidate['text']}"
                if self._speak_ambient(spoken, alert_text=candidate["text"]):
                    # Delivered — never repeat it (same rule as the others).
                    ambient_nudges.mark_calendar_announced(candidate["id"], candidate["start_iso"])
                    break  # one nudge per cycle — the rest wait for the next check
        except Exception:
            logger.debug("Calendar nudge unavailable", exc_info=True)

    # ── Caps Lock LED (Windows): light on = she's listening ────────────

    def _set_caps_lock(self, on: bool) -> None:
        """Force Caps Lock state so the key LED reflects the session state.

        The native caps toggle is left alone on the physical press (pynput
        can't suppress it); we counter-toggle with an injected key event until
        the state matches. The guard timestamp swallows the feedback events
        our own injection generates in the hook.
        """
        if sys.platform != "win32":
            return
        self._led_guard_until = time.monotonic() + 0.4
        try:
            import ctypes

            user32 = ctypes.windll.user32
            vk = 0x14  # VK_CAPITAL
            for _ in range(3):
                if bool(user32.GetKeyState(vk) & 1) == on:
                    return
                user32.keybd_event(vk, 0, 0x0001, 0)  # KEYEVENTF_EXTENDEDKEY
                user32.keybd_event(vk, 0, 0x0001 | 0x0002, 0)  # + KEYUP
                time.sleep(0.05)
        except Exception:
            pass

    # ── State watcher: agent writes the state file (separate process) ──

    def _state_watcher(self) -> None:
        last: str | None = None
        while not self._stop.wait(1.0):
            try:
                state = hud_state.read_state().get("state")
            except Exception:
                state = None
            if state == last:
                continue
            last = state
            # Re-publish through the in-process bus so the standby-hosted HUD
            # page updates its orb live (~1 s), even though the agent is a
            # separate process writing the same state file.
            hud_state.publish_event("state", {"state": state or "offline"})

    # ── Lifecycle ──────────────────────────────────────────────────────

    def run(self) -> None:
        logger.info("SENSEI standby starting (mode=ambient)")
        if not self._no_hud:
            try:
                from sensei.dashboard import start_in_thread

                # Open the control room at login: the standby used to host the
                # HUD silently, so SENSEI booted with a voice but no page to
                # look at. Reused HUDs (one already serving 8090) are opened
                # too, so the tab appears either way.
                open_tab = os.environ.get("SENSEI_BOOT_HUD_TAB", "1").strip() != "0"
                start_in_thread(open_browser=open_tab)
                logger.info("HUD hosting on http://127.0.0.1:8090")
            except Exception as exc:
                logger.warning("HUD failed to start: %s", exc)
        hud_state.write_state("ambient")
        threading.Thread(target=self._state_watcher, daemon=True, name="standby-state-watcher").start()

        if not self._wake.start():
            logger.warning("Wake-by-name unavailable — Caps Lock still works")
        self._start_caps_hook()
        if self._announce_enabled:
            threading.Thread(
                target=self._ambient_announcer,
                daemon=True,
                name="standby-announcer",
            ).start()

        wake_name = self._wake.model_name or "SENSEI"
        logger.info(
            "Standby ready — say '%s' or tap Caps Lock%s",
            wake_name,
            " (ambient voice on)" if self._announce_enabled else "",
        )
        try:
            while not self._stop.wait(1.0):
                pass
        except KeyboardInterrupt:
            pass
        finally:
            self.shutdown()

    def _start_caps_hook(self) -> None:
        try:
            from pynput import keyboard as kb

            self._kb_listener = kb.Listener(
                on_press=self._on_caps_press, on_release=self._on_caps_release
            )
            self._kb_listener.daemon = True
            self._kb_listener.start()
            logger.info("Caps Lock hook active (LED = listening indicator)")
        except Exception as exc:
            logger.warning("Caps Lock hook unavailable: %s", exc)

    def shutdown(self) -> None:
        self._stop.set()
        self._wake.stop()
        if self._kb_listener is not None:
            try:
                self._kb_listener.stop()
            except Exception:
                pass
        proc = self._agent_proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        hud_state.clear_state()
        logger.info("Standby stopped")


def _acquire_singleton_lock() -> bool:
    """Ensure only ONE standby runs (a second instance exits immediately).

    The HUD port check stops a double HUD, but a ``--no-hud`` standby (or one
    that starts while the other is mid-boot) could still double-spawn agents
    on wake. A pid file with an exclusive create closes that: if the file
    exists AND its process is alive, this instance bows out; a stale file
    (crashed process) is taken over.
    """
    try:
        from sensei.hud_state import _STORE_DIR as _notes_dir
    except Exception:
        return True  # can't lock — don't block standby on a filesystem quirk
    lock_path = _notes_dir / "sensei_standby.lock"
    try:
        _notes_dir.mkdir(parents=True, exist_ok=True)
        if lock_path.exists():
            try:
                old_pid = int(lock_path.read_text().strip() or "0")
            except Exception:
                old_pid = 0
            if old_pid:
                try:
                    import psutil

                    if psutil.pid_exists(old_pid):
                        logger.warning(
                            "Standby already running (pid %s) — this instance exits",
                            old_pid,
                        )
                        return False
                except Exception:
                    pass  # can't tell — treat stale and take over
        lock_path.write_text(str(os.getpid()))
    except Exception as exc:
        logger.warning("Singleton lock unavailable (%s) — continuing anyway", exc)
    # Release the lock when this process exits.
    import atexit

    def _release() -> None:
        try:
            if lock_path.exists() and lock_path.read_text().strip() == str(os.getpid()):
                lock_path.unlink(missing_ok=True)
        except Exception:
            pass

    atexit.register(_release)
    return True


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(prog="sensei standby", description="SENSEI background standby")
    parser.add_argument(
        "--idle-minutes",
        type=float,
        default=None,
        help="end a session after this many silent minutes (default: env/0=off)",
    )
    parser.add_argument(
        "--no-hud",
        action="store_true",
        help="do not host the HUD page (testing)",
    )
    args = parser.parse_args()

    if not _acquire_singleton_lock():
        return
    standby = Standby(idle_minutes=args.idle_minutes, no_hud=args.no_hud)
    standby.run()


if __name__ == "__main__":
    main()

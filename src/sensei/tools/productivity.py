"""Productivity tools — timers, notes, app launcher, network info."""

from __future__ import annotations

import os
import socket
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path

from sensei.tools.base import _fetch_json, _GEO_TIMEOUT

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_NOTES_DIR = Path.home() / "Documents" / "sensei_notes"


def save_note(text: str, when: datetime | None = None) -> Path:
    """Write one note as a timestamped text file, and return the path.

    The single place notes are written, so a note dictated to the phone and a
    note saved by voice on the laptop end up as the same kind of file and show
    up in the same `read_notes` listing.

    The filename comes from the note's own time, which also makes a retried
    sync idempotent: the same note re-sent lands on the same name instead of
    piling up. A genuine second note from the same second keeps the millis in
    its name rather than overwriting the first.
    """
    _NOTES_DIR.mkdir(parents=True, exist_ok=True)
    stamp = (when or datetime.now()).strftime("%Y-%m-%d_%H-%M-%S")
    path = _NOTES_DIR / f"note_{stamp}.txt"
    body = text.strip()
    if path.exists():
        try:
            if path.read_text(encoding="utf-8", errors="replace").strip() == body:
                return path
        except Exception:
            pass
        path = _NOTES_DIR / f"note_{stamp}_{int((when or datetime.now()).timestamp() * 1000) % 1000:03d}.txt"
    path.write_text(body, encoding="utf-8")
    return path

_APP_MAP = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "paint": "mspaint.exe",
    "cmd": "cmd.exe",
    "command prompt": "cmd.exe",
    "powershell": "powershell.exe",
    "terminal": "powershell.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "chrome": "chrome.exe",
    "google chrome": "chrome.exe",
    "edge": "msedge.exe",
    "microsoft edge": "msedge.exe",
    "firefox": "firefox.exe",
    "firefox browser": "firefox.exe",
    "spotify": "spotify.exe",
    "vscode": "code.exe",
    "visual studio code": "code.exe",
    "word": "WINWORD.EXE",
    "excel": "EXCEL.EXE",
    "powerpoint": "POWERPNT.EXE",
    "outlook": "OUTLOOK.EXE",
}


def register(mcp):
    @mcp.tool()
    def set_timer(minutes: float, label: str = "Timer") -> str:
        """Set a countdown timer. When time is up, it will speak aloud.

        Parameters:
            minutes: Duration in minutes (e.g. 5 for 5 minutes).
            label: What to call this timer (e.g. 'pasta', 'meeting').

        Uses pyttsx3 to announce completion.
        """
        if minutes <= 0 or minutes > 180:
            return "Timer duration must be between 1 minute and 3 hours."

        seconds = minutes * 60

        def _on_timer_done():
            try:
                import pyttsx3
                engine = pyttsx3.init()
                engine.say(f"Time is up for {label}! {minutes} minutes have passed.")
                engine.runAndWait()
            except Exception:
                pass

        timer = threading.Timer(seconds, _on_timer_done)
        timer.daemon = True
        timer.start()

        return f"Timer set for {minutes} minute(s) — '{label}'. I'll alert you when it's done."

    @mcp.tool()
    def take_note(text: str) -> str:
        """Save a note with a timestamp.

        Notes are saved to Documents/sensei_notes/ as text files.
        """
        try:
            path = save_note(text)
            return f"Note saved: {path.name}"
        except Exception as exc:
            return f"Could not save note: {exc}"

    @mcp.tool()
    def read_notes(count: int = 5) -> str:
        """Read your most recent saved notes.

        Parameters:
            count: How many recent notes to show (default 5, max 20).
        """
        try:
            if not _NOTES_DIR.exists():
                return "No notes found. Save a note first using take_note."
            # Only .txt note files — the folder also holds reminders.json
            files = sorted(
                (f for f in _NOTES_DIR.iterdir() if f.suffix.lower() == ".txt"),
                reverse=True,
            )[:min(count, 20)]
            if not files:
                return "No notes found."
            parts = [f"Your recent notes ({len(files)}):"]
            for f in files:
                content = f.read_text(encoding="utf-8").strip()[:100]
                if len(content) > 100:
                    content += "…"
                parts.append(f"• {f.stem.replace('note_', '')}: {content}")
            return "\n".join(parts)
        except Exception as exc:
            return f"Could not read notes: {exc}"

    @mcp.tool()
    def open_application(name: str) -> str:
        """Open an application on your computer.

        Known apps: notepad, calculator, paint, cmd, powershell, explorer,
        chrome, edge, firefox, spotify, vscode, word, excel, outlook.
        For other apps, provide the .exe name.
        """
        exe = _APP_MAP.get(name.lower().strip(), name)
        try:
            if os.name == "nt":  # Windows
                os.startfile(exe)
            else:
                subprocess.Popen([exe])
            return f"Opened {name}."
        except Exception as exc:
            return f"Could not open '{name}': {exc}. Try providing the full .exe name."

    @mcp.tool()
    def get_network_info() -> str:
        """Get your network information — local IP, external IP, and hostname.

        Uses stdlib (socket) for local info and auto-detected public IP via geo service.
        """
        hostname = socket.gethostname()
        local_ip = "unknown"
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            local_ip = s.getsockname()[0]
            s.close()
        except Exception:
            pass

        ext_ip = "unknown"
        try:
            ip_data = _fetch_json(
                "https://ip-api.com/json/",
                timeout=_GEO_TIMEOUT
            )
            if ip_data.get("status") == "success":
                ext_ip = ip_data.get("query", "unknown")
        except Exception:
            pass

        return (
            f"Hostname: {hostname}. "
            f"Local IP: {local_ip}. "
            f"Public IP: {ext_ip}."
        )

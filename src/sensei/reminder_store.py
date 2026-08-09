"""Persistent reminder store — saves/loads reminders from a JSON file.

All reminders are stored in ``Documents/sensei_notes/reminders.json`` and
persist across SENSEI sessions.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# ── Store path ───────────────────────────────────────────────────────────────
_STORE_DIR = Path.home() / "Documents" / "sensei_notes"
_STORE_PATH = _STORE_DIR / "reminders.json"

# Schema version for future migrations
_SCHEMA_VERSION = 1


# ── Reminder type ────────────────────────────────────────────────────────────


class Reminder:
    """A single reminder with a time and message."""

    __slots__ = ("id", "text", "datetime_iso", "created_at")

    def __init__(
        self,
        text: str,
        datetime_iso: str,
        id: str | None = None,
        created_at: str | None = None,
    ) -> None:
        self.id = id or uuid.uuid4().hex[:12]
        self.text = text
        self.datetime_iso = datetime_iso
        self.created_at = created_at or datetime.now().isoformat(timespec="seconds")

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Reminder":
        return cls(
            id=d.get("id"),
            text=d["text"],
            datetime_iso=d["datetime_iso"],
            created_at=d.get("created_at"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "text": self.text,
            "datetime_iso": self.datetime_iso,
            "created_at": self.created_at,
        }

    def __repr__(self) -> str:
        return f"Reminder(id={self.id}, text={self.text!r}, at={self.datetime_iso})"


# ── Store operations ─────────────────────────────────────────────────────────


def _load_all() -> list[dict[str, Any]]:
    """Load raw reminder dicts from disk."""
    if not _STORE_PATH.exists():
        return []
    try:
        raw = _STORE_PATH.read_text(encoding="utf-8")
        data = json.loads(raw)
        if isinstance(data, dict) and "reminders" in data:
            return data["reminders"]
        if isinstance(data, list):
            return data
        return []
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Could not load reminders: %s", exc)
        return []


def _save_all(reminders: list[dict[str, Any]]) -> None:
    """Save reminder dicts to disk."""
    try:
        _STORE_DIR.mkdir(parents=True, exist_ok=True)
        data = {
            "version": _SCHEMA_VERSION,
            "reminders": reminders,
        }
        _STORE_PATH.write_text(
            json.dumps(data, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError as exc:
        logger.error("Could not save reminders: %s", exc)


# ── Public API ───────────────────────────────────────────────────────────────


def add_reminder(text: str, datetime_iso: str) -> Reminder:
    """Add a new reminder and persist to disk.

    Parameters
    ----------
    text : str
        The reminder message (e.g. "Call John").
    datetime_iso : str
        ISO-8601 datetime string for when to fire.

    Returns
    -------
    Reminder
        The newly created reminder.
    """
    reminder = Reminder(text=text, datetime_iso=datetime_iso)
    reminders = _load_all()
    reminders.append(reminder.to_dict())
    _save_all(reminders)
    logger.info("Reminder saved: %s", reminder)
    return reminder


def list_reminders() -> list[Reminder]:
    """Return all stored reminders as ``Reminder`` objects."""
    return [Reminder.from_dict(d) for d in _load_all()]


def _parse_when(datetime_iso: str) -> datetime | None:
    """Parse a reminder time into an aware local ``datetime``.

    Naive strings (e.g. ``2026-08-02T15:00:00``) are interpreted as local
    time; timezone-aware strings (e.g. ``...+05:30``) are converted to local.
    Returns ``None`` if the string can't be parsed.
    """
    try:
        when = datetime.fromisoformat(datetime_iso)
    except (ValueError, TypeError):
        return None
    if when.tzinfo is None:
        return when.astimezone()  # naive → assume local time
    return when.astimezone()


def get_pending_reminders() -> list[Reminder]:
    """Return reminders whose time has passed (or is now) and are due.

    These are the reminders that the proactive agent should fire.
    Unparseable reminders are skipped (never treated as pending).
    """
    reminders = list_reminders()
    if not reminders:
        return []

    now = datetime.now().astimezone()
    pending: list[Reminder] = []
    for r in reminders:
        when = _parse_when(r.datetime_iso)
        if when is not None and when <= now:
            pending.append(r)
    return pending


def remove_reminder(reminder_id: str) -> bool:
    """Delete a reminder by its id.  Returns ``True`` if found and removed."""
    reminders = _load_all()
    before = len(reminders)
    reminders = [r for r in reminders if r.get("id") != reminder_id]
    if len(reminders) == before:
        return False
    _save_all(reminders)
    logger.info("Reminder removed: %s", reminder_id)
    return True


def clear_fired_reminders() -> int:
    """Remove all reminders whose time has passed.

    Returns the number of reminders cleared.
    Unparseable reminders are kept (never destroy user data we can't read).
    """
    reminders = _load_all()
    now = datetime.now().astimezone()
    kept: list[dict[str, Any]] = []
    cleared = 0
    for r in reminders:
        when = _parse_when(r.get("datetime_iso", ""))
        if when is None or when <= now:
            if when is not None:
                cleared += 1
            else:
                kept.append(r)  # unparseable — keep it
        else:
            kept.append(r)
    if cleared:
        _save_all(kept)
        logger.info("Cleared %d fired reminder(s)", cleared)
    return cleared


def clear_all_reminders() -> int:
    """Remove every reminder.  Returns how many were removed."""
    reminders = _load_all()
    count = len(reminders)
    if count:
        _save_all([])
        logger.info("Cleared all %d reminder(s)", count)
    return count

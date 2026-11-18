"""Scheduler — recurring spoken tasks (cron / interval / once).

Reminders fire once. Real use is repetitive: "brief me at 8 every weekday",
"check the markets every hour", "remind me about the report every Monday".
This module stores those as tasks in
``Documents/sensei_notes/schedules.json`` and answers one question —
"what is due right now?" — which the proactive agent already polls.

The cron support is a small hand-rolled 5-field parser (``minute hour
day-of-month month day-of-week``) supporting ``*``, ``*/n``, ``a-b``,
``a-b/n`` and comma lists. Sensei's tooling is deliberately stdlib-only, and
a parser for those five fields is a page of code — cheaper to own than to
add a dependency for.

Times are local wall-clock, like the rest of SENSEI (reminders, greetings).
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_STORE_DIR = Path.home() / "Documents" / "sensei_notes"
_STORE_PATH = _STORE_DIR / "schedules.json"
_SCHEMA_VERSION = 1

SCHEDULE_TYPES = ("cron", "interval", "once")

# How far ahead a cron expression is searched for its next hit. A leap-year
# expression (Feb 29) needs ~4 years; capping at 5 keeps a typo'd expression
# from hanging the caller.
_MAX_CRON_LOOKAHEAD = timedelta(days=366 * 5)


# ---------------------------------------------------------------------------
# Cron parsing
# ---------------------------------------------------------------------------

# (name, low, high) for each of the five fields
_CRON_FIELDS = (
    ("minute", 0, 59),
    ("hour", 0, 23),
    ("day-of-month", 1, 31),
    ("month", 1, 12),
    # 0 = Sunday. 7 is accepted as an alias and normalised to 0 after
    # parsing — the range has to admit it here, or "0 9 * * 7" parses to an
    # empty set and the task silently never fires.
    ("day-of-week", 0, 7),
)


class CronError(ValueError):
    """Raised when a cron expression can't be parsed."""


def _parse_cron_field(field: str, low: int, high: int, name: str) -> set[int]:
    """Expand one cron field into the set of values it matches."""
    values: set[int] = set()
    for part in field.split(","):
        part = part.strip()
        if not part:
            raise CronError(f"Empty {name} field")
        step = 1
        if "/" in part:
            part, _, raw_step = part.partition("/")
            try:
                step = int(raw_step)
            except ValueError as exc:
                raise CronError(f"Bad step in {name}: {raw_step!r}") from exc
            if step <= 0:
                raise CronError(f"Step must be positive in {name}")
        if part in ("*", "?"):
            start, end = low, high
        elif "-" in part:
            raw_start, _, raw_end = part.partition("-")
            try:
                start, end = int(raw_start), int(raw_end)
            except ValueError as exc:
                raise CronError(f"Bad range in {name}: {part!r}") from exc
        else:
            try:
                start = int(part)
            except ValueError as exc:
                raise CronError(f"Bad value in {name}: {part!r}") from exc
            end = high if step > 1 else start
        if start > end:
            raise CronError(f"Range start after end in {name}: {part!r}")
        values.update(v for v in range(start, end + 1, step) if low <= v <= high)
    if not values:
        raise CronError(f"{name} field matches nothing")
    return values


def _parse_cron(expr: str) -> tuple[set[int], set[int], set[int], set[int], set[int]]:
    """Parse a 5-field cron expression into per-field value sets."""
    fields = (expr or "").split()
    if len(fields) != 5:
        raise CronError(
            f"Cron expression needs 5 fields (minute hour day month weekday), "
            f"got {len(fields)}"
        )
    parsed = tuple(
        _parse_cron_field(field, low, high, name)
        for field, (name, low, high) in zip(fields, _CRON_FIELDS)
    )
    minutes, hours, doms, months, dows = parsed
    # Both 0 and 7 mean Sunday in the wild; the matcher only knows 0.
    if 7 in dows:
        dows = {0 if value == 7 else value for value in dows}
    return minutes, hours, doms, months, dows


def _cron_matches(expr: str, when: datetime) -> bool:
    """True when *when* (minute precision) matches the cron expression."""
    try:
        minutes, hours, doms, months, dows = _parse_cron(expr)
    except CronError:
        return False
    if when.minute not in minutes or when.hour not in hours:
        return False
    if when.month not in months:
        return False

    dom_match = when.day in doms
    dow_match = (when.weekday() + 1) % 7 in dows  # Python Mon=0 → cron Sun=0
    star_fields = (expr or "").split()
    dom_restricted = len(star_fields) > 2 and star_fields[2] not in ("*", "?")
    dow_restricted = len(star_fields) > 4 and star_fields[4] not in ("*", "?")
    if dom_restricted and dow_restricted:
        # Standard cron: when both day fields are restricted, either may match.
        return dom_match or dow_match
    return dom_match and dow_match


def next_cron_time(expr: str, after: datetime) -> datetime | None:
    """The first minute after *after* that matches *expr* (``None`` if never)."""
    try:
        _parse_cron(expr)
    except CronError:
        return None
    # Start at the next whole minute — a task created at 08:00:37 for 08:00
    # should fire tomorrow, not immediately.
    candidate = (after + timedelta(minutes=1)).replace(second=0, microsecond=0)
    limit = after + _MAX_CRON_LOOKAHEAD
    while candidate <= limit:
        if _cron_matches(expr, candidate):
            return candidate
        candidate += timedelta(minutes=1)
    return None


# ---------------------------------------------------------------------------
# Task
# ---------------------------------------------------------------------------


class Task:
    """One scheduled spoken task."""

    __slots__ = (
        "id",
        "text",
        "schedule_type",
        "schedule_value",
        "created_at",
        "last_run",
        "next_run",
        "enabled",
    )

    def __init__(
        self,
        text: str,
        schedule_type: str,
        schedule_value: str,
        *,
        id: str | None = None,
        created_at: str | None = None,
        last_run: str | None = None,
        next_run: str | None = None,
        enabled: bool = True,
    ) -> None:
        self.id = id or uuid.uuid4().hex[:12]
        self.text = text
        self.schedule_type = schedule_type
        self.schedule_value = schedule_value
        self.created_at = created_at or datetime.now().isoformat(timespec="seconds")
        self.last_run = last_run
        self.next_run = next_run
        self.enabled = enabled

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Task":
        return cls(
            text=d.get("text", ""),
            schedule_type=d.get("schedule_type", "once"),
            schedule_value=str(d.get("schedule_value", "")),
            id=d.get("id"),
            created_at=d.get("created_at"),
            last_run=d.get("last_run"),
            next_run=d.get("next_run"),
            enabled=bool(d.get("enabled", True)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "text": self.text,
            "schedule_type": self.schedule_type,
            "schedule_value": self.schedule_value,
            "created_at": self.created_at,
            "last_run": self.last_run,
            "next_run": self.next_run,
            "enabled": self.enabled,
        }

    def describe(self) -> str:
        """Short human/voice-friendly description of the cadence."""
        if self.schedule_type == "once":
            return f"once at {self.schedule_value}"
        if self.schedule_type == "interval":
            return f"every {self.schedule_value}s"
        return f"cron '{self.schedule_value}'"

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Task(id={self.id}, text={self.text!r}, {self.describe()})"


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


def _load_all() -> list[dict[str, Any]]:
    if not _STORE_PATH.exists():
        return []
    try:
        data = json.loads(_STORE_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Could not load schedules: %s", exc)
        return []
    if isinstance(data, dict) and isinstance(data.get("tasks"), list):
        return data["tasks"]
    if isinstance(data, list):
        return data
    return []


def _save_all(tasks: list[dict[str, Any]]) -> None:
    try:
        _STORE_DIR.mkdir(parents=True, exist_ok=True)
        _STORE_PATH.write_text(
            json.dumps(
                {"version": _SCHEMA_VERSION, "tasks": tasks},
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    except OSError as exc:
        logger.error("Could not save schedules: %s", exc)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _compute_next(task: Task, now: datetime) -> str | None:
    """Next fire time for *task* as an ISO string (``None`` = never again)."""
    if task.schedule_type == "once":
        return task.schedule_value
    if task.schedule_type == "interval":
        try:
            seconds = int(task.schedule_value)
        except (TypeError, ValueError):
            return None
        if seconds <= 0:
            return None
        # Anchor to the last run when there is one, so a scheduler that
        # missed a few cycles doesn't fire a burst to "catch up".
        base = now
        if task.last_run:
            try:
                base = datetime.fromisoformat(task.last_run)
            except ValueError:
                base = now
            candidate = base + timedelta(seconds=seconds)
            while candidate <= now:
                candidate += timedelta(seconds=seconds)
            return candidate.isoformat(timespec="seconds")
        return (base + timedelta(seconds=seconds)).isoformat(timespec="seconds")
    if task.schedule_type == "cron":
        nxt = next_cron_time(task.schedule_value, now)
        return nxt.isoformat(timespec="seconds") if nxt else None
    return None


def add_task(
    text: str,
    schedule_type: str,
    schedule_value: str,
    *,
    now: datetime | None = None,
) -> Task:
    """Create and persist a scheduled task.

    Raises ``ValueError`` for an unknown type or an unusable schedule value —
    callers surface that to the user rather than storing a dead task.
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("A scheduled task needs text to say")
    schedule_type = (schedule_type or "").strip().lower()
    if schedule_type not in SCHEDULE_TYPES:
        raise ValueError(
            f"schedule_type must be one of {', '.join(SCHEDULE_TYPES)}"
        )
    schedule_value = str(schedule_value or "").strip()
    if not schedule_value:
        raise ValueError("A scheduled task needs a schedule value")

    now = now or datetime.now()

    if schedule_type == "once":
        try:
            when = datetime.fromisoformat(schedule_value)
        except ValueError as exc:
            raise ValueError(
                "For 'once', schedule_value must be an ISO datetime "
                "(e.g. 2026-08-02T15:00:00)"
            ) from exc
        value = when.isoformat(timespec="seconds")
    elif schedule_type == "interval":
        try:
            seconds = int(float(schedule_value))
        except ValueError as exc:
            raise ValueError(
                "For 'interval', schedule_value must be a number of seconds"
            ) from exc
        if seconds < 1:
            raise ValueError("Interval must be at least 1 second")
        value = str(seconds)
    else:  # cron
        try:
            _parse_cron(schedule_value)
        except CronError as exc:
            raise ValueError(str(exc)) from exc
        value = schedule_value

    task = Task(text=text, schedule_type=schedule_type, schedule_value=value)
    task.next_run = _compute_next(task, now)

    tasks = _load_all()
    tasks.append(task.to_dict())
    _save_all(tasks)
    logger.info("Scheduled task saved: %s", task)
    return task


def list_tasks(include_disabled: bool = True) -> list[Task]:
    """All scheduled tasks, oldest first."""
    tasks = [Task.from_dict(d) for d in _load_all()]
    if not include_disabled:
        tasks = [t for t in tasks if t.enabled]
    return tasks


def remove_task(task_id: str) -> bool:
    """Delete a task by id. Returns ``True`` when something was removed."""
    tasks = _load_all()
    kept = [t for t in tasks if t.get("id") != task_id]
    if len(kept) == len(tasks):
        return False
    _save_all(kept)
    logger.info("Scheduled task removed: %s", task_id)
    return True


def get_due_tasks(now: datetime | None = None) -> list[Task]:
    """Tasks whose ``next_run`` has arrived, oldest first.

    Unparseable or disabled tasks are never due. A task with no ``next_run``
    yet (fresh interval task) gets one computed on the fly.
    """
    now = now or datetime.now()
    due: list[Task] = []
    for task in list_tasks(include_disabled=False):
        if not task.next_run:
            computed = _compute_next(task, now)
            if computed is None:
                continue
            task.next_run = computed
        try:
            when = datetime.fromisoformat(task.next_run)
        except ValueError:
            continue
        if when <= now:
            due.append(task)
    due.sort(key=lambda t: t.next_run or "")
    return due


def mark_run(task_id: str, *, now: datetime | None = None) -> bool:
    """Record that a task fired and compute its next occurrence.

    A ``once`` task is disabled instead of rescheduled. Returns ``True`` when
    the task was found.
    """
    now = now or datetime.now()
    tasks = _load_all()
    found = False
    for raw in tasks:
        if raw.get("id") != task_id:
            continue
        found = True
        task = Task.from_dict(raw)
        task.last_run = now.isoformat(timespec="seconds")
        if task.schedule_type == "once":
            task.enabled = False
            task.next_run = None
        else:
            task.next_run = _compute_next(task, now)
        raw.update(task.to_dict())
        break
    if found:
        _save_all(tasks)
    return found


def clear_all_tasks() -> int:
    """Remove every scheduled task. Returns how many were removed."""
    tasks = _load_all()
    if tasks:
        _save_all([])
        logger.info("Cleared %d scheduled task(s)", len(tasks))
    return len(tasks)


__all__ = [
    "CronError",
    "SCHEDULE_TYPES",
    "Task",
    "add_task",
    "clear_all_tasks",
    "get_due_tasks",
    "list_tasks",
    "mark_run",
    "next_cron_time",
    "remove_task",
]

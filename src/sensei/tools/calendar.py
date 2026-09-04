"""Google Calendar tools — upcoming events + event creation via OAuth.

Requires the one-time auth from ``sensei-agent calendar-auth`` (see
:mod:`sensei.calendar_client`). Until then every tool returns a friendly
\"calendar isn't connected\" line instead of crashing.

Outputs are short and speakable — SENSEI reads these aloud.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)


# ── Formatting (pure, unit-testable) ───────────────────────────────────────


def _parse_dt(iso: str) -> datetime | None:
    """Parse an RFC3339 datetime into aware local time, or None."""
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except (ValueError, TypeError, AttributeError):
        return None
    if dt.tzinfo is None:
        dt = dt.astimezone()  # naive → assume local time
    return dt.astimezone()


def _fmt_local(iso: str) -> str:
    """'2026-09-04T09:30:00+05:30' -> 'Friday, 9:30 AM' (local time)."""
    dt = _parse_dt(iso)
    if dt is None:
        return iso
    hour = dt.strftime("%I").lstrip("0")
    return f"{dt.strftime('%A')}, {hour}:{dt.strftime('%M %p')}"


def _fmt_local_plain(iso: str) -> str:
    """'2026-09-04T09:30:00+05:30' -> '9:30 AM' (local time)."""
    dt = _parse_dt(iso)
    if dt is None:
        return iso
    hour = dt.strftime("%I").lstrip("0")
    return f"{hour}:{dt.strftime('%M %p')}"


def _duration_text(start_iso: str, end_iso: str) -> str:
    """'1.5 hours' / '45 minutes' / '' when the end is missing or invalid."""
    start, end = _parse_dt(start_iso), _parse_dt(end_iso)
    if start is None or end is None:
        return ""
    minutes = int((end - start).total_seconds() // 60)
    if minutes <= 0:
        return ""
    if minutes < 60:
        return f"{minutes} min"
    hours = minutes / 60
    if hours == int(hours):
        return f"{int(hours)} hour" + ("s" if int(hours) != 1 else "")
    return f"{hours:.1f} hours"


def _event_line(event: dict) -> str:
    """One speakable line for a calendar event.

    Timed:   'Friday, 9:30 AM — Project review (1 hour, Room 2)'
    All-day: 'Friday — Team offsite (all day)'
    """
    summary = (event.get("summary") or "").strip() or "Untitled event"
    start = event.get("start") or {}
    when = start.get("dateTime")
    if not when and start.get("date"):  # all-day event — no clock time
        day = _parse_dt(start["date"] + "T00:00:00")
        day_text = day.strftime("%A, %d %B") if day else start["date"]
        return f"{day_text} — {summary} (all day)"
    if not when:
        return f"Unknown time — {summary}"
    do_when = _fmt_local(when)
    duration = _duration_text(when, (event.get("end") or {}).get("dateTime", ""))
    loc = (event.get("location") or "").strip()
    bits = [f"{do_when} — {summary}"]
    if duration:
        bits.append(duration)
    if loc:
        bits.append(loc[:40])
    return ", ".join(bits)


def _format_events(events: list[dict], days: int) -> str:
    if not events:
        return f"No upcoming events on your calendar in the next {days} day(s)."
    lines = [f"Upcoming events ({len(events)} in the next {days} day(s)):"]
    lines += [f"  • {_event_line(ev)}" for ev in events]
    return "\n".join(lines)


# ── Tool plumbing ───────────────────────────────────────────────────────────


def _service():
    """Lazy: the calendar service, or None when auth isn't ready."""
    from sensei import calendar_client

    return calendar_client.get_service()


def _not_connected(reason: str = "") -> str:
    msg = (
        "Your calendar isn't connected yet. One-time setup: put Google's "
        "credentials.json in the project root (or set GOOGLE_CLIENT_ID + "
        "GOOGLE_CLIENT_SECRET in .env), then run: sensei-agent calendar-auth"
    )
    return msg + (f" ({reason})" if reason else "") + "."


def _http_error_text(exc: Exception) -> str:
    """Pull a readable message out of googleapiclient HttpError."""
    msg = str(exc)
    try:
        detail = exc.error_details[0].get("message") if getattr(exc, "error_details", None) else None
        if detail:
            return f"{exc.status_code}: {detail}" if getattr(exc, "status_code", None) else detail
    except Exception:
        pass
    return msg[:200]


def register(mcp):
    @mcp.tool()
    def get_upcoming_events(days: int = 7, limit: int = 10) -> str:
        """List the user's upcoming Google Calendar events.

        Parameters:
            days: how many days ahead to look (1-60, default 7).
            limit: max events to return (1-20, default 10).

        Call this when the user asks what's on their calendar, what's coming
        up, or what their next meeting is. Returns a speakable summary.
        """
        days = max(1, min(int(days or 7), 60))
        limit = max(1, min(int(limit or 10), 20))
        service = _service()
        if service is None:
            return _not_connected()
        try:
            from datetime import datetime, timedelta, timezone

            now = datetime.now(timezone.utc)
            events = (
                service.events()
                .list(
                    calendarId="primary",
                    timeMin=now.isoformat(),
                    timeMax=(now + timedelta(days=days)).isoformat(),
                    maxResults=limit,
                    singleEvents=True,
                    orderBy="startTime",
                )
                .execute()
                .get("items", [])
            )
            return _format_events(events, days)
        except Exception as exc:
            logger.warning("Calendar read failed: %s", exc)
            return f"Could not read your calendar: {_http_error_text(exc)}"

    @mcp.tool()
    def create_calendar_event(
        summary: str,
        start_datetime: str,
        end_datetime: str = "",
        location: str = "",
        description: str = "",
    ) -> str:
        """Create an event on the user's primary Google Calendar.

        Parameters:
            summary: the event title (e.g. 'Dentist appointment').
            start_datetime: ISO-8601 start, e.g. '2026-09-10T15:00:00'
                (assumed local time) or with an offset like
                '2026-09-10T15:00:00+05:30'.
            end_datetime: optional ISO-8601 end; defaults to 1 hour after start.
            location: optional place name.
            description: optional notes.

        Call this when the user asks to schedule or book something on their
        calendar. Confirm the details with them first if any are unclear.
        """
        summary = (summary or "").strip()
        if not summary:
            return "Could not create the event: a title (summary) is required."
        start = _parse_dt(start_datetime)
        if start is None:
            return (
                f"Could not create the event: could not parse '{start_datetime}'. "
                "Use ISO format like '2026-09-10T15:00:00'."
            )
        end = _parse_dt(end_datetime) if end_datetime.strip() else start + timedelta(hours=1)
        if end <= start:
            return "Could not create the event: the end time must be after the start time."
        service = _service()
        if service is None:
            return _not_connected()
        body: dict = {
            "summary": summary,
            "start": {"dateTime": start.isoformat()},
            "end": {"dateTime": end.isoformat()},
        }
        if location.strip():
            body["location"] = location.strip()
        if description.strip():
            body["description"] = description.strip()
        try:
            created = service.events().insert(calendarId="primary", body=body).execute()
        except Exception as exc:
            logger.warning("Calendar create failed: %s", exc)
            return f"Could not create the event: {_http_error_text(exc)}"
        link = created.get("htmlLink", "")
        line = _event_line(created)
        if link:
            return f"Created: {line}. View it at {link}"
        return f"Created: {line}."
"""Ambient nudges — watchlist moves + memory review for the standby voice.

Companion to :mod:`sensei.ambient_voice` (which just speaks). This module
decides WHAT is worth saying while SENSEI is in ambient standby:

* **Watchlist** — poll the configured tickers (Yahoo, same free source as the
  finance tools). A stock that moves past ``SENSEI_AMBIENT_WATCHLIST_PCT``
  (default 2.0%) gets one spoken line. No-repeat state is persisted so a
  restart never re-announces the same move, but a *bigger* move or a sign
  flip later in the day is allowed to speak again.
* **Memory review** — when the fact count has grown by
  ``SENSEI_MEMORY_NUDGE_EVERY`` (default 25) since the last *ambient* nudge
  (separate from the in-session greeting nudge), she gently mentions it.

Both return ready-to-speak lines; the caller (standby) handles mic handoff,
quiet hours, delivery success (marking done only when actually spoken) and
the shared 45 s speaking cooldown.

Env knobs::

    SENSEI_AMBIENT_WATCHLIST=1            # 0 disables watchlist nudges
    SENSEI_AMBIENT_WATCHLIST_PCT=2.0      # |daily move %| that triggers a nudge
    SENSEI_STOCK_WATCHLIST=AAPL,GOOGL,... # which tickers (also used in-session)
    SENSEI_MEMORY_NUDGE_EVERY=25          # review nudge cadence (0 = off)
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

from sensei.tools.base import _fetch_json

logger = logging.getLogger(__name__)

_STORE_DIR = Path.home() / "Documents" / "sensei_notes"
_STATE_PATH = _STORE_DIR / "ambient_nudge_state.json"

# Re-announce a symbol when it moves this much further from the last nudged
# value (percentage points) — keeps big continued moves fresh, stops repeats.
_RE_NUDGE_DELTA_PCT = 1.5


# ── Persisted state ─────────────────────────────────────────────────────────


def _load_state() -> dict:
    try:
        return json.loads(_STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _save_state(state: dict) -> None:
    try:
        _STORE_DIR.mkdir(parents=True, exist_ok=True)
        _STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")
    except OSError:
        logger.debug("Could not persist ambient nudge state", exc_info=True)


def _day() -> str:
    return datetime.now().strftime("%Y-%m-%d")


# ── Watchlist ───────────────────────────────────────────────────────────────


def _configured_symbols() -> list[str]:
    raw = os.environ.get("SENSEI_STOCK_WATCHLIST", "AAPL,GOOGL,TSLA,MSFT")
    return [s.strip().upper() for s in raw.split(",") if s.strip()]


def _quote(symbol: str) -> dict | None:
    """Daily change info for one ticker, or None on any failure."""
    try:
        data = _fetch_json(
            f"https://query1.finance.yahoo.com/v8/finance/chart/"
            f"{urllib.parse.quote(symbol)}?interval=1d&range=1d",
            timeout=8,
        )
        result = data.get("chart", {}).get("result")
        if not result:
            return None
        meta = result[0].get("meta", {})
        price = meta.get("regularMarketPrice")
        # Yahoo omits ``previousClose`` on range=1d responses; it only sends
        # ``chartPreviousClose``. Fall back so moves still compute.
        prev = meta.get("previousClose") or meta.get("chartPreviousClose")
        name = (meta.get("shortName") or symbol).strip()
        if price is None or not prev:
            return None
        change_pct = (price - prev) / prev * 100.0
        return {"symbol": symbol, "name": name, "pct": round(change_pct, 2)}
    except Exception as exc:
        logger.debug("Watchlist quote failed for %s: %s", symbol, exc)
        return None


def _speakable_pct(pct: float) -> str:
    """'-2.35' -> 'down 2.35', '3.1' -> 'up 3.1' (speech-friendly, no '%')."""
    direction = "up" if pct >= 0 else "down"
    return f"{direction} {abs(pct):.1f}".replace(".0 ", " ")


def watchlist_lines() -> list[str]:
    """One spoken line per watchlist symbol with a NEW significant move.

    A move counts as new when it's the first big move of the day for that
    symbol, or it's at least ``_RE_NUDGE_DELTA_PCT`` percentage points
    beyond the last value we already announced (same or opposite sign).
    Persisted, so standby restarts never repeat a nudge.
    """
    if os.environ.get("SENSEI_AMBIENT_WATCHLIST", "1").strip() == "0":
        return []
    try:
        threshold = float(
            os.environ.get("SENSEI_AMBIENT_WATCHLIST_PCT", "2.0") or 2.0
        )
    except ValueError:
        threshold = 2.0
    if threshold <= 0:
        return []

    state = _load_state()
    watched = state.setdefault("watchlist", {})
    today = _day()
    lines: list[str] = []

    for symbol in _configured_symbols():
        quote = _quote(symbol)
        if quote is None:
            continue
        pct = quote["pct"]
        if abs(pct) < threshold:
            # Quiet day — keep whatever we know so a later big move still nudges.
            continue
        last = watched.get(symbol) or {}
        same_day = last.get("date") == today
        if same_day and last.get("pct") is not None:
            already = abs(pct) - abs(float(last["pct"])) < _RE_NUDGE_DELTA_PCT
            if already:
                continue  # same move we already announced
        # New / bigger / flipped move — announce and remember it.
        watched[symbol] = {"date": today, "pct": pct}
        lines.append(f"{quote['name']} is {_speakable_pct(pct)} percent today.")
        if len(lines) >= 2:
            break  # never drone on — the rest wait for the next check

    if lines:
        _save_state(state)
    return lines


# ── Memory review ───────────────────────────────────────────────────────────


def memory_review_line() -> str | None:
    """A gentle line when memory has grown since the last ambient nudge."""
    try:
        raw = os.environ.get("SENSEI_MEMORY_NUDGE_EVERY", "").strip()
        threshold = max(10, int(raw)) if raw else 25
        if threshold <= 0:
            return None
        from sensei.memory_store import ambient_nudge_due, count_facts

        if not ambient_nudge_due(threshold):
            return None
        count = count_facts()
        if count <= 0:
            return None
        return (
            f"By the way boss, my memory now holds {count} things you've told "
            "me. Say 'what do you remember' whenever you like."
        )
    except Exception:
        logger.debug("Memory review nudge unavailable", exc_info=True)
        return None


def mark_memory_review_done() -> None:
    """Record the delivery so the next memory nudge waits another threshold."""
    try:
        from sensei.memory_store import mark_ambient_nudge_done

        mark_ambient_nudge_done()
    except Exception:
        pass


# ── Upcoming calendar events ────────────────────────────────────────────────


def _calendar_window_minutes() -> int:
    try:
        return max(1, int(os.environ.get("SENSEI_AMBIENT_CALENDAR_WINDOW_MIN", "30") or 30))
    except ValueError:
        return 30


def upcoming_events() -> list[dict]:
    """Events starting within the nudge window that we haven't announced yet.

    Returns one dict per candidate: ``{'id', 'start_iso', 'text'}`` with the
    earliest event first. Empty when nudges are disabled or the calendar
    isn't connected (no setup nagging from standby). All-day events have no
    clock time to nudge around — skipped.

    The caller speaks the candidates one at a time and calls
    ``mark_calendar_announced()`` ONLY after a successful delivery, so a
    failed TTS never loses a nudge and a delivered nudge never repeats.

    Env:
        SENSEI_AMBIENT_CALENDAR=1          # 0 disables the nudge
        SENSEI_AMBIENT_CALENDAR_WINDOW_MIN=30  # nudge events starting within
    """
    if os.environ.get("SENSEI_AMBIENT_CALENDAR", "1").strip() == "0":
        return []
    from sensei import calendar_client

    service = calendar_client.get_service()
    if service is None:
        return []
    window = _calendar_window_minutes()
    try:
        from datetime import datetime, timedelta, timezone

        now = datetime.now(timezone.utc)
        items = (
            service.events()
            .list(
                calendarId="primary",
                timeMin=now.isoformat(),
                timeMax=(now + timedelta(minutes=window)).isoformat(),
                singleEvents=True,
                orderBy="startTime",
                maxResults=10,
            )
            .execute()
            .get("items", [])
        )
    except Exception as exc:
        logger.debug("Calendar nudge unavailable: %s", exc)
        return []
    if not items:
        return []

    state = _load_state()
    announced = state.setdefault("calendar", {})
    now_local = datetime.now().astimezone()
    # Prune keys from long ago so the state file never grows unbounded.
    for key in list(announced):
        try:
            start = datetime.fromisoformat(key.split(":", 1)[1].replace("Z", "+00:00"))
            if start.replace(tzinfo=start.tzinfo or now_local.tzinfo) < now_local - timedelta(hours=12):
                del announced[key]
        except (ValueError, IndexError, TypeError):
            del announced[key]

    candidates: list[dict] = []
    for ev in items:
        start = ev.get("start") or {}
        start_iso = start.get("dateTime")
        if not start_iso:
            continue  # all-day — no clock time to nudge
        try:
            start_dt = datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
            if start_dt.tzinfo is None:
                start_dt = start_dt.astimezone()
            else:
                start_dt = start_dt.astimezone()
        except (ValueError, TypeError):
            continue
        minutes = int((start_dt - now_local).total_seconds() // 60)
        if minutes < 0 or minutes > window:
            continue
        event_id = ev.get("id") or ""
        key = f"{event_id}:{start_iso}"
        if key in announced:
            continue
        summary = (ev.get("summary") or "Untitled event").strip()
        if minutes <= 1:
            text = f"{summary} is starting now."
        else:
            unit = "minute" if minutes == 1 else "minutes"
            text = f"{summary} starts in {minutes} {unit}."
        candidates.append({"id": event_id, "start_iso": start_iso, "text": text})
    candidates.sort(key=lambda c: c["start_iso"])
    return candidates


def mark_calendar_announced(event_id: str, start_iso: str) -> None:
    """Record a delivered calendar nudge so it never repeats."""
    state = _load_state()
    state.setdefault("calendar", {})[f"{event_id}:{start_iso}"] = True
    _save_state(state)

"""Proactive background agent — monitors conditions and speaks up unprompted.

SENSEI's proactive loop runs as a background asyncio task alongside the voice
agent.  It periodically checks for notable conditions and uses
``AgentSession.say()`` to interject when appropriate.

Monitored conditions
--------------------
- Battery level (warn when low and not charging)
- Morning greeting (once per session between 5–11 AM)
- Weather alerts (rain/snow/extreme temps — once per session)
- Stock price alerts (significant daily moves on watchlist)
- Scheduled tasks (cron / interval / once — see sensei/scheduler.py)
- Calendar-style reminders (lunch, afternoon wrap‑up)
- Custom voice reminders set with set_reminder()
"""

from __future__ import annotations

import asyncio
import json
import logging
import ssl
import time
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any

from livekit.agents import AgentSession

from sensei.config import cfg
from sensei.reminder_store import get_pending_reminders, remove_reminder

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# HTTP helpers (same pattern as mcp_server — no external deps)
# ---------------------------------------------------------------------------

_CTX = ssl.create_default_context()
_HEADERS = {"User-Agent": "sensei-agent/1.0"}
_TIMEOUT = 8
# Short timeout for geo-location so it fails fast on networks blocking geo APIs
_GEO_TIMEOUT = 3


def _fetch_json(url: str, timeout: int | None = None) -> dict[str, Any] | list[Any]:
    """GET *url*, return parsed JSON.  Accepts optional override timeout."""
    req = urllib.request.Request(url, headers=_HEADERS)
    with urllib.request.urlopen(req, context=_CTX, timeout=timeout or _TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _try_detect_location() -> dict[str, Any] | None:
    """Try multiple geo-IP services and return the first successful result.

    ipinfo.io is tried FIRST because ip-api.com is frequently blocked.
    Returns ``None`` if all services are unreachable.
    """
    services = [
        ("https://ipinfo.io/json", lambda d: "city" in d and d.get("ip")),
        ("https://ip-api.com/json/", lambda d: d.get("status") == "success"),
        ("https://ipapi.co/json/", lambda d: "city" in d and d.get("ip")),
    ]
    for url, validator in services:
        try:
            data = _fetch_json(url, timeout=_GEO_TIMEOUT)
            if validator(data):
                if "ip" in data and "status" not in data:
                    data = {
                        "status": "success",
                        "city": data.get("city", ""),
                        "regionName": data.get("region", ""),
                        "country": data.get("country", ""),
                        "timezone": data.get("timezone", ""),
                        "lat": float(data.get("latitude", 0) or data.get("loc", "0,0").split(",")[0]),
                        "lon": float(data.get("longitude", 0) or data.get("loc", "0,0").split(",")[1] if "," in data.get("loc", "") else 0),
                        "query": data.get("ip", ""),
                    }
                return data
        except Exception:
            logger.debug("ProactiveAgent: geo service %s failed, trying next…", url.split("/")[2])
            continue
    return None


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Default stock watchlist parsed from config
_STOCK_WATCHLIST = [s.strip().upper() for s in cfg.stock_watchlist.split(",") if s.strip()]
# Minimum absolute % change to trigger a stock alert
_STOCK_MOVE_THRESHOLD = 2.0
# How long to cache stock prices for (avoid re-alerting on same price)
_STOCK_CACHE_TTL = 600  # 10 minutes

# Calendar reminder time slots (hour, minute, message)
_REMINDERS: list[tuple[int, int, str]] = [
    (12, 0, "It's lunch time, boss. You should take a break and eat something."),
    (17, 0, "Just a heads up — it's 5 PM. Wrap up any loose ends if you can."),
    (21, 0, "It's getting late, boss. Consider winding down for the night."),
]


class ProactiveAgent:
    """Background monitor that proactively speaks when conditions are met.

    Parameters
    ----------
    session : AgentSession
        The active voice session — used to call ``say()``.
    cooldown_seconds : float
        Minimum time between proactive utterances (default 120 seconds).
    check_interval : float
        How often to run condition checks (default 30 seconds).
    """

    def __init__(
        self,
        session: AgentSession,
        cooldown_seconds: float = 120.0,
        check_interval: float = 30.0,
    ) -> None:
        self._session = session
        self._cooldown = cooldown_seconds
        self._interval = check_interval

        self._task: asyncio.Task[None] | None = None
        self._last_spoke: float = 0.0
        # Focus mode silences proactive speech without stopping the loop, so
        # nothing that comes due while paused is lost or marked delivered.
        self._paused: bool = False

        # ── One-shot flags (each condition fires at most once per session) ──
        self._said_morning_greeting = False
        self._said_weather_alert = False
        self._fired_reminders: set[int] = set()  # indices into _REMINDERS

        # ── Stock price cache  (ticker → (price, change_pct, timestamp)) ──
        self._stock_cache: dict[str, tuple[float, float, float]] = {}

        # ── Geo-location cache (so weather doesn't hammer ip-api every cycle) ──
        self._geo_cache: dict[str, Any] | None = None
        self._geo_failed: bool = False  # set True after first failure to skip future retries

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Begin the monitoring loop in a background task."""
        if self._task is not None and not self._task.done():
            logger.warning("ProactiveAgent is already running")
            return
        self._task = asyncio.create_task(
            self._run_loop(),
            name="sensei-proactive",
        )
        logger.info(
            "ProactiveAgent started (interval=%ss, cooldown=%ss, watchlist=%s)",
            self._interval,
            self._cooldown,
            _STOCK_WATCHLIST,
        )

    async def stop(self) -> None:
        """Cancel the monitoring loop."""
        if self._task is None or self._task.done():
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        logger.info("ProactiveAgent stopped")

    def set_paused(self, paused: bool) -> None:
        """Silence (or resume) proactive speech — the HUD's Focus scene.

        Pausing only gates :meth:`_check_conditions`; the loop keeps running and
        nothing is marked delivered while paused, so a reminder that comes due
        during focus mode is spoken when focus mode ends rather than eaten.
        """
        self._paused = bool(paused)
        logger.info("ProactiveAgent %s", "paused" if self._paused else "resumed")

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------

    async def _run_loop(self) -> None:
        """Check conditions every *check_interval* seconds."""
        await asyncio.sleep(120.0)  # let user have 2 minutes of quiet conversation before any proactive speech
        while True:
            try:
                await self._check_conditions()
                await asyncio.sleep(self._interval)
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("ProactiveAgent: unhandled error in check loop")

    async def _check_conditions(self) -> None:
        """Evaluate all monitored conditions — highest priority speaks first."""
        if self._paused:
            return  # focus mode — say nothing until it's lifted
        now = time.monotonic()
        if now - self._last_spoke < self._cooldown:
            return  # still in cooldown

        # ── 1. Battery — urgent (warns every time it's low) ─────────
        battery_msg = self._check_battery()
        if battery_msg:
            await self._speak(battery_msg)
            return

        # ── 2. Morning greeting — once per session ─────────────────
        greet_msg = self._check_greeting()
        if greet_msg:
            await self._speak(greet_msg)
            return

        # ── 3. Stock price alert — notable market moves ────────────
        stock_msgs = await self._check_stocks()
        if stock_msgs:
            await self._speak(stock_msgs)
            return

        # ── 4. Weather alert — once per session ───────────────────
        weather_msg = await self._check_weather()
        if weather_msg:
            await self._speak(weather_msg)
            return

        # ── 5. Calendar reminder — once per slot per session ──────
        reminder_msg = self._check_reminders()
        if reminder_msg:
            await self._speak(reminder_msg)
            return

        # ── 6. Scheduled tasks — cron / interval / once ────────────
        scheduled = self._check_scheduled_tasks()
        if scheduled:
            msg, task_id = scheduled
            # Like reminders: only mark it done once it was actually spoken,
            # so a dead TTS never silently eats a recurring task.
            if await self._speak(msg):
                try:
                    from sensei.scheduler import mark_run

                    mark_run(task_id)
                except Exception:
                    logger.debug(
                        "ProactiveAgent: could not mark task done", exc_info=True
                    )
            return

        # ── 7. Custom voice reminders — fire when time arrives ────
        custom = self._check_custom_reminders()
        if custom:
            msg, reminder_id = custom
            # Only delete AFTER it was actually spoken — never lose a
            # reminder because TTS was down.
            if await self._speak(msg):
                remove_reminder(reminder_id)
            return

    # ------------------------------------------------------------------
    # 1. Battery monitor
    # ------------------------------------------------------------------

    def _check_battery(self) -> str | None:
        """Return a message if battery is critically low, else ``None``."""
        try:
            import psutil

            battery = psutil.sensors_battery()
            if battery is None:
                return None  # desktop — no battery
            percent = battery.percent
            charging = battery.power_plugged

            if percent < 10 and not charging:
                return (
                    f"Boss, battery critically low at {percent:.0f}%! "
                    f"Plugging in recommended right now."
                )
            if percent < 20 and not charging:
                return (
                    f"Boss, your battery is at {percent:.0f}%. "
                    f"You might want to plug in soon."
                )
        except Exception:
            logger.debug("ProactiveAgent: battery check failed", exc_info=True)
        return None

    # ------------------------------------------------------------------
    # 2. Morning greeting (once per session)
    # ------------------------------------------------------------------

    def _check_greeting(self) -> str | None:
        if self._said_morning_greeting:
            return None
        now = datetime.now()
        if 5 <= now.hour <= 11:
            self._said_morning_greeting = True
            day_names = [
                "Monday", "Tuesday", "Wednesday",
                "Thursday", "Friday", "Saturday", "Sunday",
            ]
            day = day_names[now.weekday()]
            time_str = now.strftime("%I:%M").lstrip("0")
            am_pm = now.strftime("%p").lower()
            return (
                f"Good morning, boss. It's {time_str} {am_pm} on {day}. "
                f"Ready when you are."
            )
        return None

    # ------------------------------------------------------------------
    # 3. Stock price alerts
    # ------------------------------------------------------------------

    async def _check_stocks(self) -> str | None:
        """Check the watchlist for significant daily moves.

        Returns a short spoken alert if any stock moved more than
        the configured threshold and the price is not cached yet.
        HTTP calls are run via ``asyncio.to_thread`` to avoid blocking the event loop.
        """
        now = time.monotonic()
        alerts: list[str] = []

        for ticker in _STOCK_WATCHLIST:
            try:
                data = await asyncio.to_thread(
                    _fetch_json,
                    f"https://query1.finance.yahoo.com/v8/finance/chart/"
                    f"{ticker}?interval=1d&range=1d",
                )
                result = data.get("chart", {}).get("result")
                if not result:
                    continue

                meta = result[0].get("meta", {})
                price = meta.get("regularMarketPrice")
                prev_close = meta.get("previousClose", 0)
                if price is None or prev_close == 0:
                    continue

                change_pct = ((price - prev_close) / prev_close) * 100

                # Check cache — skip if we already alerted on a similar move
                cached = self._stock_cache.get(ticker)
                if cached is not None:
                    _, _, cache_time = cached
                    if now - cache_time < _STOCK_CACHE_TTL:
                        continue  # still fresh
                    # Same ticker — skip if the raw % change is within 0.5% of cached
                    _, cached_pct, _ = cached
                    if abs(change_pct - cached_pct) < 0.5:
                        continue

                # Significant move?
                if abs(change_pct) >= _STOCK_MOVE_THRESHOLD:
                    name = meta.get("shortName", ticker)
                    direction = "up" if change_pct > 0 else "down"
                    alerts.append(
                        f"{name} is {direction} {abs(change_pct):.1f}% today "
                        f"at ${price:.2f}"
                    )
                    self._stock_cache[ticker] = (price, change_pct, now)

            except Exception:
                logger.debug("ProactiveAgent: stock check failed for %s", ticker, exc_info=True)

        if not alerts:
            return None

        if len(alerts) == 1:
            return f"Boss, just a heads up — {alerts[0]}."
        return (
            f"Boss, a few notable market moves today: "
            f"{'; '.join(alerts)}."
        )

    # ------------------------------------------------------------------
    # 4. Weather alert (once per session)
    # ------------------------------------------------------------------

    async def _check_weather(self) -> str | None:
        """Check today's forecast for notable conditions.

        Will alert at most once per session if rain/snow/extreme temps
        are expected.  Caches geo-location so ip-api.com is only
        contacted once; after a failure, weather checks are skipped
        for the rest of the session.
        """
        if self._said_weather_alert:
            return None
        if not cfg.weather_alerts_enabled:
            return None

        # Auto-detect location (cached — only tries once per session)
        if self._geo_failed:
            return None

        if self._geo_cache is None:
            geo = await asyncio.to_thread(_try_detect_location)
            if geo is None:
                logger.warning(
                    "ProactiveAgent: geo-location failed (all services unreachable) — "
                    "disabling weather checks for this session."
                )
                self._geo_failed = True
                return None
            self._geo_cache = geo

        geo = self._geo_cache
        location = f"{geo.get('city', '')} {geo.get('regionName', '')}".strip()
        if not location:
            self._geo_failed = True
            return None

        # Fetch weather
        try:
            data = await asyncio.to_thread(
                _fetch_json,
                f"https://wttr.in/{urllib.parse.quote(location)}?format=j1",
            )
        except Exception:
            logger.debug("ProactiveAgent: weather fetch failed", exc_info=True)
            return None

        try:
            current = data.get("current_condition", [{}])[0]
            desc = (current.get("weatherDesc", [{}])[0] or {}).get("value", "")
            temp_c = float(current.get("temp_C", 25))
            feels_like = float(current.get("FeelsLikeC", 25))

            # Look at today's forecast for more detail
            forecast_today = data.get("weather", [{}])[0] if data.get("weather") else {}
            hourly = forecast_today.get("hourly", [])

            # Check for alerts
            alerts: list[str] = []
            desc_lower = desc.lower()

            # Rain/snow detection
            if any(w in desc_lower for w in ("rain", "drizzle", "thunder", "storm", "shower")):
                alerts.append("rain is expected today")
            elif any(w in desc_lower for w in ("snow", "sleet", "blizzard")):
                alerts.append("snow is expected today")

            # Extreme temps
            if temp_c > 40:
                alerts.append(f"extreme heat at {temp_c:.0f}°C — stay hydrated")
            elif temp_c < 0:
                alerts.append(f"freezing temperatures at {temp_c:.0f}°C — dress warm")
            elif temp_c > 35:
                alerts.append(f"very hot at {temp_c:.0f}°C — take it easy")
            elif feels_like - temp_c > 5:
                alerts.append(
                    f"it feels hotter than it is — {feels_like:.0f}°C feels‑like"
                )

            # Check hourly for rain probability
            rain_hours = []
            for h in hourly[:6]:  # next ~6 hours
                chance = h.get("chanceofrain", "0")
                if int(chance) >= 60:
                    hour_str = h.get("time", "0").zfill(4)
                    rain_hours.append(f"{hour_str[:2]}:00")

            if rain_hours and "rain is expected" not in alerts:
                alerts.append(f"high chance of rain around {', '.join(rain_hours)}")

            if not alerts:
                return None  # nothing notable

            self._said_weather_alert = True
            main = alerts[0]
            extra = f" Also, {' and '.join(alerts[1:])}." if len(alerts) > 1 else ""
            return (
                f"Quick weather note for {location}: {main}.{extra} "
                f"Current temperature is {temp_c:.0f}°C."
            )

        except (KeyError, IndexError, ValueError, TypeError) as exc:
            logger.debug("ProactiveAgent: weather parse failed: %s", exc)
            return None

    # ------------------------------------------------------------------
    # 5. Calendar / time-based reminders
    # ------------------------------------------------------------------

    def _check_reminders(self) -> str | None:
        """Return a reminder message if the current time matches a slot.

        Each slot fires at most once per session.
        """
        now = datetime.now()
        for idx, (hour, minute, message) in enumerate(_REMINDERS):
            if idx in self._fired_reminders:
                continue
            # Fire if we're within the 5-minute window of the slot
            mins_since_midnight = now.hour * 60 + now.minute
            target = hour * 60 + minute
            if target <= mins_since_midnight < target + 5:
                self._fired_reminders.add(idx)
                return message
        return None

    # ------------------------------------------------------------------
    # 6. Scheduled tasks (cron / interval / once)
    # ------------------------------------------------------------------

    def _check_scheduled_tasks(self) -> tuple[str, str] | None:
        """Return ``(message, task_id)`` for the next due scheduled task.

        Unlike reminders, these repeat — the caller marks the task as run
        (which computes its next occurrence) instead of deleting it. Disabled
        when ``SENSEI_SCHEDULER`` is off.
        """
        try:
            from sensei.config import cfg as _cfg

            if not _cfg.sensei_scheduler_enabled:
                return None
            from sensei.scheduler import get_due_tasks

            due = get_due_tasks()
            if not due:
                return None
            task = due[0]
            return (task.text, task.id)
        except Exception:
            logger.debug(
                "ProactiveAgent: scheduled task check failed", exc_info=True
            )
            return None

    # ------------------------------------------------------------------
    # 7. Custom voice reminders (user-set via voice)
    # ------------------------------------------------------------------

    def _check_custom_reminders(self) -> tuple[str, str] | None:
        """Return the next due reminder as ``(message, reminder_id)``.

        The reminder is NOT removed here — the caller deletes it only
        after it has been spoken successfully.
        """
        try:
            pending = get_pending_reminders()
            if not pending:
                return None

            # Sort so the oldest (most overdue) fires first
            pending.sort(key=lambda r: r.datetime_iso)
            reminder = pending[0]

            return (f"Reminder, boss: {reminder.text}", reminder.id)
        except Exception:
            logger.debug("ProactiveAgent: custom reminder check failed", exc_info=True)
            return None

    # ------------------------------------------------------------------
    # Speak helper
    # ------------------------------------------------------------------

    async def _speak(self, text: str) -> bool:
        """Call ``session.say()``; returns ``True`` if spoken successfully."""
        self._last_spoke = time.monotonic()
        logger.info("ProactiveAgent speaking: %s", text[:100])
        try:
            await self._session.say(text)
            return True
        except Exception:
            logger.exception("ProactiveAgent: session.say() failed")
            return False

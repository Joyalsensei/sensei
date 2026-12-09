"""SENSEI dashboard — the HUD orb + a small local web page.

Run it on demand (it is NOT a background service):::

    uv run sensei-agent dashboard          # standalone, or:
    uv run sensei-agent console            # console auto-starts the HUD too
    # then open http://127.0.0.1:8090 in a browser

What the page is — a control room, not just an orb:

* **The orb** — SENSEI's current state, pushed over a WebSocket the moment it
  changes (``console`` mode runs the HUD in-process with the voice agent, so
  ``state`` / ``tool`` events stream straight from SENSEI to the page). It
  pulses for idle/listening/thinking/speaking, dims for ambient/quiet and
  greys out when she isn't running. The five stages under it
  (mic -> STT -> LLM -> TTS -> speaker) light up as a turn moves through them
  and carry the real per-stage latency from LiveKit's per-message metrics;
  the trend strip below charts each recent turn's end-to-end time from the
  ``pipeline`` table in ``traces.db``.

* **NEXT UP / TODAY** — the soonest reminder or scheduled task, and how many
  tool calls SENSEI has made for you since midnight (from ``traces.db``).
  The socket re-reads both stores every 5 s, so a reminder added or fired
  shows up without a page reload.

* **YOUR DAY** — the next few reminders, scheduled tasks and Google
  Calendar events (calendar cached for a minute, skipped when not connected).

* **WHAT I DID** — the most recent tool calls, plus live tool events as they
  land.

* **SCENES** — handled by the voice agent's command handler: Focus toggles
  her voice and proactive nudges off/on, Study arms a 25-minute break
  reminder in the local reminder store, and Good night ends the session and
  leaves the microphone quiet (the same path as a spoken "goodnight"). Focus
  lifts itself after 25 minutes (or the minutes the page sends), restoring
  sound and proactive nudges. The panel echoes whatever the agent reports.

The page itself lives in ``static/control_room.html`` (served as-is, no build
step), so the markup stays editable without touching Python.

Event flow: ``hud_state.publish_event()`` (called by the voice agent and the
memory tools) → an in-process subscriber in the WebSocket endpoint → the
browser. No polling in the normal ``console`` mode. For a *standalone* HUD
watching a separate agent process, the page keeps a slow 5 s fallback poll of
``/api/state`` so it still sees file-based state changes.

Deliberately lightweight: FastAPI + uvicorn are already installed (transitive
deps of fastmcp). The HUD views read the memory DB through its own module, and
only three things may write: ``/phone/sync`` (facts merged from the phone) and
the two memory-review routes (edit / forget one fact), which accept a local
request only — or one carrying ``SENSEI_PHONE_TOKEN`` when the dashboard is
bound to the tailnet. For the same reason every route that shows or steers
SENSEI (``/api/state``, ``/api/memory``, ``/api/traces``, ``/api/pipeline``,
``/api/command`` and ``/ws``) answers this machine only, or a client carrying
that token: a dashboard bound to 0.0.0.0 is not "only on my machine" anymore.
Run with ``--port`` to change the port
(default 8090 — 8000 belongs to the FastMCP server) and ``--host`` to bind
elsewhere. The bind address defaults to 127.0.0.1 (local only) unless
``SENSEI_PHONE_TOKEN`` is set — then the phone is expected to connect over the
tailnet and the HUD binds 0.0.0.0 (``SENSEI_DASHBOARD_HOST`` overrides).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import secrets
import socket
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import psutil
from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import HTMLResponse

from sensei import hud_state, pairing, phone_tools
from sensei.memory_store import (
    _DB_PATH,
    add_fact,
    count_facts,
    delete_fact,
    list_facts,
    update_fact,
)

logger = logging.getLogger(__name__)

_DEFAULT_HOST = "127.0.0.1"
_DEFAULT_PORT = 8090
# Phone memory sync. The phone keeps its own SQLite memory plus an append-only
# outbox; on the tailnet it POSTs the outbox here and pulls the canonical fact
# list back. Everything under /phone needs this shared token, so a dashboard
# only ever reaches the phone when SENSEI_PHONE_TOKEN is set.
_PHONE_TOKEN_ENV = "SENSEI_PHONE_TOKEN"
_PHONE_MAX_PUSHES = 500
# After this long without a heartbeat the state file is treated as stale —
# covers a hard-killed console where the "session ended" cleanup never ran.
_STALE_AFTER_S = 120

app = FastAPI(title="SENSEI Dashboard", docs_url=None, redoc_url=None)


# ── Data ─────────────────────────────────────────────────────────────────────

def _read_db() -> sqlite3.Connection | None:
    """Open the memory DB read-only (None when it doesn't exist yet)."""
    path: Path = _DB_PATH
    if not path.exists():
        return None
    try:
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return None


def _recent_conversation(limit: int = 40) -> list[dict[str, Any]]:
    conn = _read_db()
    if conn is None:
        return []
    try:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT role, text, created_at FROM conversation_log "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in reversed(rows)]


def _facts(limit: int = 200) -> list[dict[str, Any]]:
    """Facts for the HUD, newest first, with the id the review view edits by.

    Read through ``memory_store.list_facts`` rather than the read-only
    connection: the review panel needs the same row shape the write routes
    return, and a second hand-written SELECT here is how the two drift apart.
    """
    try:
        facts = list_facts()
    except Exception:
        logger.debug("Could not read facts", exc_info=True)
        return []
    return list(reversed(facts))[:limit]


def _agent_state() -> str:
    """SENSEI's live state, or ``offline`` when she isn't running/stale."""
    raw = hud_state.read_state()
    ts = raw.get("ts")
    if not ts or time.time() - float(ts) > _STALE_AFTER_S:
        return "offline"
    state = str(raw.get("state", "offline"))
    return state if state in ("idle", "listening", "thinking", "speaking", "initializing", "ambient", "quiet") else "offline"


def _wake_model_present() -> bool:
    """True when a trained wake-word model file exists (wake-by-name on).

    Resolves SENSEI_WAKE_MODEL (env) or the default models/sensei.onnx next
    to the project. Deliberately env/file-based — importing ``cfg`` here
    would force LiveKit credentials even for the standalone offline HUD.
    """
    import os

    raw = os.environ.get("SENSEI_WAKE_MODEL", "").strip()
    if raw:
        return Path(raw).exists()
    return (Path(__file__).resolve().parent.parent.parent / "models" / "sensei.onnx").exists()


def _system_stats() -> dict[str, Any]:
    vm = psutil.virtual_memory()
    disk = psutil.disk_usage(str(Path.home().drive + "\\") if Path.home().drive else "/")
    stats: dict[str, Any] = {
        "cpu_percent": psutil.cpu_percent(interval=None),
        "ram_percent": vm.percent,
        "ram_used_gb": round(vm.used / 1e9, 1),
        "ram_total_gb": round(vm.total / 1e9, 1),
        "disk_percent": disk.percent,
    }
    try:
        battery = psutil.sensors_battery()
        if battery is not None:
            stats["battery_percent"] = int(battery.percent)
            stats["battery_charging"] = bool(battery.power_plugged)
    except Exception:
        pass  # desktop without a battery — chip just hides
    return stats


def _parse_local(raw: str) -> datetime | None:
    """Parse an ISO timestamp into an aware local datetime (None if bad)."""
    try:
        when = datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None
    return when if when.tzinfo is not None else when.astimezone()


def _today_count() -> int:
    """How many things SENSEI did for you since midnight (tool calls)."""
    try:
        from sensei import traces

        path: Path = traces._DB_PATH
    except Exception:
        return 0
    if not path.exists():
        return 0
    midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            row = conn.execute(
                "SELECT COUNT(*) FROM steps WHERE kind = 'tool' AND created_at >= ?",
                (midnight.isoformat(timespec="seconds"),),
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return 0
    return int((row or [0])[0] or 0)


def _recent_activity(limit: int = 8) -> list[dict[str, Any]]:
    """The last few tool calls ("what I did"), newest first."""
    try:
        from sensei import traces

        path: Path = traces._DB_PATH
    except Exception:
        return []
    if not path.exists():
        return []
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            rows = conn.execute(
                "SELECT name, status, created_at FROM steps WHERE kind = 'tool' "
                "ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    return [
        {"name": name or "", "status": status or "", "at": created_at}
        for name, status, created_at in rows
    ]


# Calendar reads go to Google over the network, so they're cached: the socket
# re-reads the agenda every 5 s, and this keeps that to one API call a minute.
_CALENDAR_TTL_S = 60.0
_CALENDAR_WINDOW_H = 12
_calendar_cache: dict[str, Any] = {"at": 0.0, "items": []}


def _calendar_events(limit: int = 4) -> list[dict[str, Any]]:
    """Upcoming Google Calendar events (next few hours), soonest first.

    Cached for a minute so a live dashboard can't hammer the API; an
    unconfigured or unauthorized calendar contributes nothing at all — it is
    never a setup nag and never a 500.
    """
    now = time.monotonic()
    if now - float(_calendar_cache["at"]) < _CALENDAR_TTL_S:
        return list(_calendar_cache["items"])
    events: list[dict[str, Any]] = []
    try:
        from sensei import calendar_client

        service = calendar_client.get_service()
        if service is not None:
            start = datetime.now().astimezone()
            end = start + timedelta(hours=_CALENDAR_WINDOW_H)
            raw_items = (
                service.events()
                .list(
                    calendarId="primary",
                    timeMin=start.isoformat(),
                    timeMax=end.isoformat(),
                    singleEvents=True,
                    orderBy="startTime",
                    maxResults=max(1, int(limit)),
                )
                .execute()
                .get("items", [])
            )
            for event in raw_items:
                when = _parse_local((event.get("start") or {}).get("dateTime") or "")
                if when is None:
                    continue  # all-day event — no clock time for the timeline
                events.append(
                    {
                        "kind": "calendar",
                        "text": (event.get("summary") or "Untitled event").strip(),
                        "when": when.isoformat(timespec="seconds"),
                    }
                )
    except Exception:
        logger.debug("Agenda: calendar unavailable", exc_info=True)
        events = []
    _calendar_cache["at"] = now
    _calendar_cache["items"] = events
    return list(events)


def _agenda(limit: int = 6) -> list[dict[str, Any]]:
    """Upcoming reminders + scheduled tasks, soonest first.

    Both stores are plain local JSON; a missing or broken file just means an
    empty list (never a 500).
    """
    now = datetime.now().astimezone()
    items: list[dict[str, Any]] = []

    try:
        from sensei import reminder_store

        for reminder in reminder_store.list_reminders():
            when = _parse_local(reminder.datetime_iso)
            if when is not None and when >= now:
                items.append(
                    {
                        "kind": "reminder",
                        "text": reminder.text,
                        "when": when.isoformat(timespec="seconds"),
                    }
                )
    except Exception:
        logger.debug("Agenda: reminders unavailable", exc_info=True)

    try:
        from sensei import scheduler

        for task in scheduler.list_tasks(include_disabled=False):
            when = _parse_local(task.next_run or "")
            if when is not None and when >= now:
                items.append(
                    {
                        "kind": task.schedule_type,
                        "text": task.text,
                        "when": when.isoformat(timespec="seconds"),
                    }
                )
    except Exception:
        logger.debug("Agenda: scheduled tasks unavailable", exc_info=True)

    try:
        items.extend(_calendar_events())
    except Exception:
        logger.debug("Agenda: calendar merge failed", exc_info=True)

    items.sort(key=lambda item: item["when"])
    return items[:limit]


# ── Who may call what ────────────────────────────────────────────────────────
# Setting SENSEI_PHONE_TOKEN binds the dashboard to 0.0.0.0 — that is how the
# phone reaches it — and "it is only on my machine" stops being true at that
# moment. So every route that shows or steers SENSEI is loopback-only, or must
# carry the same shared token /phone/* already uses. The page itself is served
# to this machine, so the normal HUD never notices the rule.
#
# The WebSocket also accepts the token as ``?token=…``, because a browser cannot
# set headers on a handshake. That is for scripts and the phone; the served page
# does not inject it.

_HUD_TOKEN_HEADER = "x-sensei-token"


def _is_loopback(host: str) -> bool:
    """Hosts that mean "the machine running SENSEI"."""
    return host in ("127.0.0.1", "::1", "localhost")


def _token_matches(received: str) -> bool:
    """Constant-time check against the configured phone token.

    An unset token matches nothing — the surface closes instead of opening —
    and ``compare_digest`` means a wrong token leaks neither its length nor a
    shared prefix to whoever is timing the answer.
    """
    expected = _phone_token()
    if not expected:
        return False
    return secrets.compare_digest(received.encode("utf-8"), expected.encode("utf-8"))


def _hud_allowed(host: str, carried: str) -> bool:
    """One rule for the HUD: this machine, or the phone's token."""
    return _is_loopback(host) or _token_matches(carried)


def _require_hud(request: Request) -> None:
    """Refuse a HUD read/control request from anywhere but this machine."""
    host = (request.client.host if request.client else "") or ""
    carried = request.headers.get(_HUD_TOKEN_HEADER, "").strip()
    if _hud_allowed(host, carried):
        return
    raise HTTPException(
        status_code=403,
        detail=(
            "The HUD answers only the machine running SENSEI, "
            "or a client carrying the phone token."
        ),
    )


def _state_snapshot() -> dict[str, Any]:
    """Everything the HUD shows, in one dict (shared by HTTP and the socket)."""
    return {
        "agent_state": _agent_state(),
        "system": _system_stats(),
        "conversation": _recent_conversation(),
        "facts": _facts(),
        "wake_word": _wake_model_present(),
        "today": _today_count(),
        "agenda": _agenda(),
        "activity": _recent_activity(),
        "pipeline": hud_state.read_pipeline(),
    }


@app.get("/api/state")
def api_state(request: Request) -> dict[str, Any]:
    _require_hud(request)
    return _state_snapshot()


# ── Memory review ────────────────────────────────────────────────────────────
# The HUD can show what SENSEI remembers and correct it. "Edit my memories"
# must never be a route a random tailnet peer can call, so writes take exactly
# the same loopback-or-token rule as the reads above.


def _require_memory_writer(request: Request) -> None:
    """Local, or carrying the phone token — see ``_require_hud``."""
    _require_hud(request)


async def _json_object(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        body = {}
    return body if isinstance(body, dict) else {}


@app.get("/api/memory")
def api_memory(request: Request) -> dict[str, Any]:
    """Everything SENSEI remembers, newest first — the review panel's source."""
    _require_hud(request)
    facts = _facts()
    return {"facts": facts, "count": len(facts)}


@app.put("/api/memory/{fact_id}")
async def api_memory_edit(fact_id: int, request: Request) -> dict[str, Any]:
    """Correct one fact in place, keeping its id, trust and usage counter.

    An edit is not a re-store: it must not run the near-duplicate rule and
    rewrite some other row, which is exactly what forgetting the user meant
    feels like.
    """
    _require_memory_writer(request)
    body = await _json_object(request)
    text = str(body.get("text") or "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="A memory needs some text.")
    if len(text) > 500:
        raise HTTPException(
            status_code=422,
            detail="That memory is too long — keep it under 500 characters.",
        )
    raw_category = body.get("category")
    category = None if raw_category is None else str(raw_category).strip()
    if category is not None and len(category) > 40:
        raise HTTPException(
            status_code=422, detail="A category is at most 40 characters."
        )
    updated = await asyncio.to_thread(update_fact, fact_id, text, category)
    if updated is None:
        raise HTTPException(status_code=404, detail="That memory is already gone.")
    hud_state.publish_event(
        "memory", {"text": updated["text"], "category": updated.get("category", "")}
    )
    return {"ok": True, "fact": updated}


@app.delete("/api/memory/{fact_id}")
async def api_memory_forget(fact_id: int, request: Request) -> dict[str, Any]:
    """Forget exactly one fact — the button behind the review panel."""
    _require_memory_writer(request)
    removed = await asyncio.to_thread(delete_fact, fact_id)
    if removed is None:
        raise HTTPException(status_code=404, detail="That memory is already gone.")
    hud_state.publish_event("memory_forget", {"text": removed["text"]})
    return {"ok": True, "forgotten": removed["text"]}


@app.get("/api/pipeline")
def api_pipeline(request: Request, limit: int = 40) -> dict[str, Any]:
    """Per-turn voice pipeline latency — the trend strip under the stages.

    Reads the same local trace store the agent writes (``pipeline`` table); a
    missing DB (fresh machine, tracing off) returns an empty trend rather than
    a 500, and never creates the database from the dashboard side.
    """
    _require_hud(request)
    empty = {"turns": [], "averages": {}, "count": 0}
    try:
        from sensei import traces

        if not traces._DB_PATH.exists():
            return empty
        return traces.pipeline_trend(limit=limit)
    except Exception:
        return empty


@app.get("/api/traces")
def api_traces(request: Request, limit: int = 20, days: int = 7) -> dict[str, Any]:
    """Local turn log — how the last few days actually went.

    Latency percentiles, per-turn model, and per-tool call/failure counts.
    Read-only and local; the trace store is optional, so a missing/broken DB
    returns empty structures rather than a 500.
    """
    _require_hud(request)
    try:
        from sensei import traces

        return {
            "summary": traces.summary(days=days),
            "recent": traces.recent_traces(limit=limit),
        }
    except Exception:
        return {"summary": {}, "recent": []}


@app.post("/api/command")
async def api_command(request: Request) -> dict[str, Any]:
    """Page controls → the live agent (console mode).

    Actions: ``mic`` / ``speak`` / ``status`` / ``end_session``. When SENSEI
    isn't running (standalone dashboard) the handler is absent and this
    returns ``{"ok": False, "error": ...}`` — the page disables its buttons.
    """
    _require_hud(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    return hud_state.execute_command(
        str(body.get("action", "")), body.get("payload") or {}
    )


# ── Phone memory sync ────────────────────────────────────────────────────────
# The phone is authoritative for nothing here: it just hands over what it saved
# and receives the laptop's canonical list. Merging goes through add_fact(), so
# the phone inherits the same dedupe/correction rules the voice agent gets —
# a fact saved on the phone and the same fact on the PC collapse into one.
# The fact store is a normal read-write connection here (unlike the read-only
# HUD views above), because this is the one place sync is allowed to write.

def _as_int(value: Any) -> int:
    """A number the phone may have sent as a string; 0 when it isn't one."""
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


_ENV_LOADED = False


def _phone_token() -> str:
    """Shared secret for the phone surface; empty means the surface is closed.

    ``console`` reaches here through ``sensei.config``, which loads .env, but a
    standalone ``sensei dashboard`` does not — so read .env the first time a
    token is needed, otherwise a configured token would look unset and the HUD
    would bind localhost only.
    """
    global _ENV_LOADED
    if not _ENV_LOADED:
        _ENV_LOADED = True
        try:
            from dotenv import load_dotenv

            load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env", override=True)
        except Exception:  # python-dotenv is a dependency, but never fatal here
            pass
    return os.environ.get(_PHONE_TOKEN_ENV, "").strip()


def _require_phone(request: Request) -> None:
    """Refuse the phone surface unless a token is configured and matched."""
    expected = _phone_token()
    if not expected:
        raise HTTPException(
            status_code=503,
            detail=f"Phone sync is off: set {_PHONE_TOKEN_ENV} in .env on the PC.",
        )
    if not _token_matches(request.headers.get(_HUD_TOKEN_HEADER, "").strip()):
        # No lengths, no "the first characters match": the old sentence was a
        # useful debug hint once, and a free oracle for everyone else. The
        # phone can pair with a one-time code instead of re-pasting a token.
        raise HTTPException(
            status_code=401,
            detail=(
                "Bad token — copy SENSEI_PHONE_TOKEN again from the laptop's "
                ".env, or pair with a one-time code (`sensei-agent pair-code`)."
            ),
        )


@app.post("/phone/pair")
async def phone_pair(request: Request) -> dict[str, Any]:
    """Trade a one-time code for the phone token.

    Deliberately the *only* phone endpoint without the token header: the phone
    has no token yet, which is the whole point. The code is what authorises
    this — six digits from ``sensei-agent pair-code``, five minutes, one use,
    and five wrong tries burn it. See ``sensei.pairing`` for why it lives in a
    file rather than in this process's memory.
    """
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail='Send {"code": "123456"}.')
    code = payload.get("code") if isinstance(payload, dict) else None
    try:
        token = pairing.redeem(str(code or ""))
    except pairing.PairError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    logger.info("Phone paired with a one-time code")
    return {"ok": True, "token": token, "facts": count_facts()}


@app.get("/phone/health")
def phone_health(request: Request) -> dict[str, Any]:
    """Tiny handshake so the phone can report "PC reachable" honestly."""
    _require_phone(request)
    return {"ok": True, "name": "PC", "facts": count_facts()}


@app.get("/phone/tools")
async def phone_tool_catalog(request: Request) -> dict[str, Any]:
    """The laptop's tool catalogue, so the phone can offer all of it.

    Built by registering the real tool modules against a recorder, which is why
    the phone can run the same tools the laptop's voice agent does instead of a
    hand-kept subset that drifts out of date. Import failures are logged and
    skipped in ``phone_tools``, so a broken optional module costs its own tools
    and nothing else.
    """
    _require_phone(request)
    try:
        tools = await asyncio.to_thread(phone_tools.catalog)
    except Exception as exc:  # never a 500 page: the phone shows this sentence
        logger.warning("Phone tool catalogue failed: %s", exc)
        raise HTTPException(status_code=503, detail=f"Couldn't read the laptop's tools: {exc}")
    return {"ok": True, "count": len(tools), "tools": tools}


@app.post("/phone/tool")
async def phone_tool(request: Request) -> dict[str, Any]:
    """Run one laptop tool for the phone — the relay's PC half.

    Body: ``{"tool": "get_local_time", "args": {...}}``. The phone names a tool
    from the catalogue above rather than sending a command, so this can't be
    turned into a remote shell; a leaked token buys a copy of SENSEI.
    """
    _require_phone(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    tool = str(body.get("tool") or "").strip()
    args = body.get("args")
    if not isinstance(args, dict):
        args = {}
    if not tool:
        raise HTTPException(status_code=422, detail="No tool named.")

    # webbrowser.open blocks (and pauses for mic feedback), so keep it off the
    # event loop that also serves the HUD socket.
    try:
        result = await asyncio.to_thread(phone_tools.run, tool, args)
    except phone_tools.UnknownTool as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except phone_tools.ToolError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    logger.info("Phone relay: %s -> %s", tool, result)
    return {"ok": True, "tool": tool, "result": result}


@app.post("/phone/turn")
async def phone_turn(request: Request) -> dict[str, Any]:
    """The phone reports a finished turn so the control room can show it.

    Body: ``{"user": ..., "reply": ..., "ms": ..., "model": ...,"tools": [..],
    "stages": {"llm": 900, ...}}``. The phone did the thinking and knows its own
    latency, so this is a report, not a request — nothing runs on the laptop.
    Best effort: a trace store that is off or broken must never fail a turn.
    """
    _require_phone(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    stages = body.get("stages")
    if not isinstance(stages, dict):
        stages = None
    tools = body.get("tools")
    if not isinstance(tools, list):
        tools = []
    try:
        from sensei import traces

        stored = await asyncio.to_thread(
            traces.record_remote_turn,
            str(body.get("user") or ""),
            str(body.get("reply") or ""),
            model=str(body.get("model") or ""),
            latency_ms=int(body.get("ms") or 0),
            tools=[str(t) for t in tools],
            stages=stages,
        )
    except Exception:
        logger.debug("Phone turn not stored", exc_info=True)
        stored = False
    return {"ok": True, "stored": stored}


@app.post("/phone/sync")
async def phone_sync(request: Request) -> dict[str, Any]:
    """Merge facts saved on the phone, then return the canonical list.

    Body: ``{"pushes": [{"text": ..., "created_at": ...}, ...]}``.
    A push that fails to merge is reported back rather than silently dropped,
    so the phone can keep it in its outbox and retry next time.
    """
    _require_phone(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    pushes = body.get("pushes") if isinstance(body, dict) else None
    if not isinstance(pushes, list):
        pushes = []

    accepted: list[str] = []
    rejected: list[str] = []
    notes_saved = 0
    for item in pushes[:_PHONE_MAX_PUSHES]:
        if isinstance(item, str):
            text, kind, created_ms = item.strip(), "memory", 0
        elif isinstance(item, dict):
            text = str(item.get("text") or "").strip()
            # Older phones never send a kind; everything they had was a fact.
            kind = str(item.get("kind") or "memory").strip().lower()
            created_ms = _as_int(item.get("created_at"))
        else:
            text, kind, created_ms = "", "memory", 0
        if not text:
            continue
        try:
            if kind == "note":
                # A note is a file, exactly like one saved on the laptop, so
                # read_notes lists both without knowing where they came from.
                from sensei.tools.productivity import save_note

                when = None
                if created_ms > 0:
                    when = datetime.fromtimestamp(created_ms / 1000)
                save_note(text, when=when)
                notes_saved += 1
            else:
                add_fact(text, trust="explicit")
                accepted.append(text)
        except Exception:
            logger.warning("Phone sync: couldn't merge %r", text[:80], exc_info=True)
            rejected.append(text)

    # `untrusted` facts are searchable here but deliberately kept out of
    # SENSEI's prompt — exporting them would sneak them past that guard, since
    # the phone puts every fact it holds straight into its system prompt.
    facts = [
        f["text"]
        for f in list_facts()
        if f.get("text") and f.get("trust") != "untrusted"
    ]
    if accepted:
        logger.info("Phone sync: merged %s fact(s) from the phone", len(accepted))
    return {
        "ok": True,
        "npushed": len(accepted),
        "nnotes": notes_saved,
        "rejected": rejected,
        "facts": facts,
    }
# Every connection gets an asyncio.Queue fed from the hud_state in-process
# event bus (published by the voice agent on any thread — hence
# call_soon_threadsafe). While nothing is happening the endpoint pushes a
# fresh system-stats event every 2 s, so the chips stay live with no polling.

_WS_SYSTEM_INTERVAL_S = 2.0
# Reminders and scheduled tasks live in local JSON, not on the event bus, so the
# socket re-reads them on this slower clock — fast enough to feel live, cheap
# enough to run next to a conversation.
_WS_AGENDA_INTERVAL_S = 5.0


@app.websocket("/ws")
async def ws_endpoint(websocket: WebSocket) -> None:
    # Refuse before accepting, so a peer that is not this machine never gets a
    # snapshot of the conversation, the facts or the agenda.
    host = (websocket.client.host if websocket.client else "") or ""
    carried = websocket.headers.get(_HUD_TOKEN_HEADER, "").strip()
    if not carried:
        carried = str(websocket.query_params.get("token", "")).strip()
    if not _hud_allowed(host, carried):
        await websocket.close(code=1008)  # policy violation, before any data
        return
    await websocket.accept()
    loop = asyncio.get_running_loop()
    q: asyncio.Queue[dict] = asyncio.Queue()

    def _push(event: dict) -> None:
        # Called from the voice agent's thread — hop onto this connection's
        # event loop to enqueue.
        try:
            loop.call_soon_threadsafe(q.put_nowait, event)
        except RuntimeError:
            pass  # loop closed (server shutting down)

    hud_state.subscribe(_push)
    try:
        logger.info("HUD WebSocket client connected")
        # Initial snapshot so the page doesn't need a separate fetch.
        await websocket.send_json({"type": "snapshot", "data": _state_snapshot()})

        async def _pump() -> None:
            # Push HUD events as they arrive; every 2 s of silence push a
            # fresh system-stats event, and every 5 s a fresh agenda (today's
            # count, upcoming reminders/tasks, last turn's stage timings) so
            # the page is live without polling.
            last_agenda = time.monotonic()
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), timeout=_WS_SYSTEM_INTERVAL_S)
                except asyncio.TimeoutError:
                    event = {"type": "system", "data": _system_stats()}
                    if time.monotonic() - last_agenda >= _WS_AGENDA_INTERVAL_S:
                        last_agenda = time.monotonic()
                        await websocket.send_json(event)
                        # sqlite + two JSON reads — keep them off the loop.
                        event = {
                            "type": "agenda",
                            "data": {
                                "today": await asyncio.to_thread(_today_count),
                                "agenda": await asyncio.to_thread(_agenda),
                                "pipeline": hud_state.read_pipeline(),
                            },
                        }
                await websocket.send_json(event)

        async def _watch() -> None:
            # The page never sends anything, but the endpoint MUST keep
            # consuming receive events: when the client drops the connection
            # (tab closed, RST, lost Wi-Fi...) uvicorn queues a disconnect
            # event here. Without this loop the pump would keep pushing into
            # the dead socket forever — asyncio swallows those writes and
            # logs `socket.send() raised exception.` every 2 s (the endless
            # warning spam seen when a browser connection dies). Consuming
            # receives means the pump is torn down the moment the client goes.
            while True:
                await websocket.receive_text()

        pump = asyncio.create_task(_pump())
        watch = asyncio.create_task(_watch())
        done, pending = await asyncio.wait(
            {pump, watch}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:  # client gone / send failed — stop the other side
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:  # retrieve exceptions so nothing is logged as unhandled
            try:
                task.exception()
            except Exception:
                pass
    except Exception:
        pass  # client disconnected / server shutting down
    finally:
        hud_state.unsubscribe(_push)


# ── Page ─────────────────────────────────────────────────────────────────────

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_PAGE_PATH = _STATIC_DIR / "control_room.html"
_page_cache: str | None = None


def _page() -> str:
    """The control-room page, read once from ``static/control_room.html``."""
    global _page_cache
    if _page_cache is None:
        try:
            _page_cache = _PAGE_PATH.read_text(encoding="utf-8")
        except OSError:
            logger.exception("Control room page missing at %s", _PAGE_PATH)
            _page_cache = (
                "<!DOCTYPE html><html><head><title>SENSEI Control Room</title></head>"
                "<body style='background:#050810;color:#E6EDF3;"
                "font-family:system-ui;padding:40px'>"
                "<h1>SENSEI</h1><p>Dashboard page missing: "
                "static/control_room.html</p></body></html>"
            )
    return _page_cache


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    # Force browser to reload — embed a unique version string so the
    # browser can never serve a stale cached copy.
    import time as _time
    _v = str(int(_time.time()))
    page = _page().replace("</head>", f'<meta http-equiv="Cache-Control" content="no-cache"><!--v{_v}--></head>')
    resp = HTMLResponse(page)
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    resp.headers["X-Version"] = _v
    return resp


# ── Running modes ────────────────────────────────────────────────────────────

def _port_free(host: str, port: int) -> bool:
    """True when nothing is already answering on ``host:port``.

    A plain ``bind()`` is not enough on Windows: SO_REUSEADDR lets a second
    socket bind a port another process already holds, so the check reports
    "free" while a live HUD is serving there. A second uvicorn then splits
    incoming connections with the first — the phone (and the browser) get an
    intermittent "not responding" / dead WebSocket instead of the page.
    Probe with a real TCP connect first; bind() stays as the fallback for
    platforms that do refuse a double bind.
    """
    probes = ["127.0.0.1"]
    if host not in ("", "0.0.0.0", "::", "127.0.0.1", "localhost"):
        probes.append(host)
    for target in probes:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.4)
            try:
                if probe.connect_ex((target, port)) == 0:
                    return False  # something is already listening
            except OSError:
                pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        # POSIX: SO_REUSEADDR only skips TIME_WAIT leftovers. On Windows it
        # is what masks a live listener, so leave it off there.
        if os.name != "nt":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def _standby_pid() -> int | None:
    """PID of the running standby (it hosts the HUD from login), if any."""
    try:
        from sensei.hud_state import _STORE_DIR

        pid = int((_STORE_DIR / "sensei_standby.lock").read_text().strip() or "0")
    except Exception:
        return None
    return pid or None


def _kill_stale_hud(host: str, port: int) -> bool:
    """Kill a stale process holding ``host:port`` so a fresh HUD can start.

    On Windows, uses ``netstat -ano`` + ``taskkill /PID``.  On other
    platforms, ``fuser -k`` (best-effort).  Returns True when the port
    became free (or was already free).
    """
    import platform
    import subprocess

    if platform.system() == "Windows":
        try:
            # netstat -ano lists PID in the last column for LISTENING TCP ports
            out = subprocess.check_output(
                ["netstat", "-ano"], text=True, stderr=subprocess.DEVNULL,
            )
            for line in out.splitlines():
                parts = line.split()
                # lines like:  TCP  127.0.0.1:8090  0.0.0.0:0  LISTENING  12345
                if (
                    len(parts) >= 5
                    and f":{port}" in parts[1]
                    and "LISTENING" in parts[3]
                ):
                    pid = int(parts[4])
                    # Don't kill our own process
                    if pid == os.getpid():
                        continue
                    if pid == _standby_pid():
                        # The standby owns this HUD and starts it at login.
                        # Killing it would also kill the wake word + Caps Lock
                        # hook, so reuse it: the page reads the same state file
                        # and the timing mirror, so it still follows the agent.
                        logger.info(
                            "HUD on port %s is hosted by the standby (PID %d) — reusing it",
                            port,
                            pid,
                        )
                        return False
                    logger.warning(
                        "Killing stale HUD process on port %s (PID %d)", port, pid,
                    )
                    subprocess.run(
                        ["taskkill", "/F", "/PID", str(pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    # Brief pause so the OS releases the socket
                    time.sleep(0.3)
                    return _port_free(host, port)
        except Exception:
            logger.debug("_kill_stale_hud: Windows netstat/taskkill failed", exc_info=True)
    else:
        # Best-effort on Linux/macOS
        try:
            subprocess.run(
                ["fuser", "-k", f"{port}/tcp"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            time.sleep(0.3)
            return _port_free(host, port)
        except Exception:
            logger.debug("_kill_stale_hud: fuser failed", exc_info=True)
    return _port_free(host, port)


def _browse_host(host: str) -> str:
    """0.0.0.0 is a bind address, not something a browser can open."""
    return "127.0.0.1" if host in ("0.0.0.0", "::", "") else host


def _open_browser(host: str, port: int) -> None:
    try:
        import webbrowser

        webbrowser.open(f"http://{_browse_host(host)}:{port}")
    except Exception:
        pass


def _open_browser_when_ready(host: str, port: int, timeout: float = 10.0) -> None:
    """Open the browser only once uvicorn is actually accepting connections.

    Polls with a short sleep instead of a fixed delay so the tab opens as
    soon as the server is ready — not after an arbitrary wait that may be
    too short on slow Windows machines or too long on fast ones.
    """
    import urllib.request
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(f"http://{_browse_host(host)}:{port}/api/state", timeout=1)
            break  # server responded — open now
        except Exception:
            time.sleep(0.2)
    _open_browser(host, port)


def default_host() -> str:
    """Bind address for a HUD started without an explicit host.

    A configured phone token means the phone is expected to reach this HUD
    over the tailnet, so bind every interface; otherwise stay on localhost.
    ``SENSEI_DASHBOARD_HOST`` overrides both.
    """
    explicit = os.environ.get("SENSEI_DASHBOARD_HOST", "").strip()
    if explicit:
        return explicit
    return _DEFAULT_HOST if not _phone_token() else "0.0.0.0"


def start_in_thread(
    host: str | None = None,
    port: int = _DEFAULT_PORT,
    open_browser: bool = True,
) -> bool:
    """Start the HUD in a background daemon thread — used by ``console``.

    The thread dies with the process, so SENSEI and her HUD start and stop
    together. When the port is already in use by a stale process (e.g. a
    previous session that didn't clean up), the stale process is killed and
    a fresh HUD is started. A standby-hosted HUD is never killed — it is
    reused — and any other live owner falls back to opening the existing page.
    """
    # Clear any stale state file left by a previous session that didn't
    # clean up properly (e.g. killed with taskkill).  Without this, the
    # HUD shows OFFLINE with a 120 s stale timestamp instead of the
    # live state that the voice agent is about to publish.
    try:
        hud_state.clear_state()
    except Exception:
        pass

    host = host or default_host()
    if not _port_free(host, port):
        # Port occupied — try to kill the stale process first
        if _kill_stale_hud(host, port):
            logger.info("Stale HUD killed — starting fresh HUD on %s:%s", host, port)
        else:
            # Couldn't free the port — fall back to opening the existing page
            logger.warning("HUD already running on %s:%s - opening existing page", host, port)
            if open_browser:
                _open_browser(host, port)
            return False
    import uvicorn

    config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, daemon=True, name="sensei-hud").start()
    if open_browser:
        threading.Thread(
            target=_open_browser_when_ready,
            args=(host, port),
            daemon=True,
            name="sensei-hud-browser",
        ).start()
    return True


def main() -> None:
    parser = argparse.ArgumentParser(prog="sensei-dashboard", description="SENSEI HUD")
    parser.add_argument("--host", default=None, help=f"bind address (default {_DEFAULT_HOST})")
    parser.add_argument("--port", type=int, default=_DEFAULT_PORT, help=f"port (default {_DEFAULT_PORT})")
    args = parser.parse_args()
    args.host = args.host or default_host()

    # If a HUD is already serving this port (e.g. the Windows autostart from
    # login), don't try to bind again. On Windows SO_REUSEADDR lets a second
    # uvicorn bind the same port, splitting incoming connections between two
    # servers — which shows up as dead WebSocket connections and endless
    # `socket.send() raised exception` warnings. Just open the existing page.
    if not _port_free(args.host, args.port):
        if sys.stdout is not None:
            print(f"SENSEI dashboard already running on http://{args.host}:{args.port} - opening it")
        _open_browser(args.host, args.port)
        return

    import uvicorn

    # ASCII-only on purpose: Windows cp1252 consoles can't encode emoji and
    # would crash the server before it starts. sys.stdout can be None when
    # launched headless via pythonw.exe (the Windows autostart), so guard it.
    if sys.stdout is not None:
        print(f"SENSEI dashboard: http://{args.host}:{args.port}")

    # Open the browser once the server is accepting connections.
    # _open_browser_when_ready polls /api/state so the tab opens as soon as
    # uvicorn is live — not after an arbitrary delay.
    threading.Thread(
        target=_open_browser_when_ready,
        args=(args.host, args.port),
        daemon=True,
        name="sensei-hud-browser",
    ).start()

    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

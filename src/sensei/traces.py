"""Traces — a local record of what SENSEI actually did on every turn.

The memory store keeps *what was said*. Traces keep *how it went*: which model
answered, how long the turn took, which tools ran, what failed. That is the
raw material for the two things a voice assistant can never improve without —
knowing which turns are slow, and knowing which tools keep breaking.

Layout (``Documents/sensei_notes/traces.db``, stdlib sqlite3, local only)::

    traces(id, started_at, finished_at, latency_ms, model, user_text,
           assistant_text, status)
    steps(id, trace_id, kind, name, status, duration_ms, detail, created_at)

A turn opens with :func:`begin_turn`, accumulates steps through
:func:`record_step` (tool calls, model rotations), and closes with
:func:`end_turn`, which stamps the latency. Every writer is wrapped: a broken
trace must never break a conversation, so failures log at debug level and the
turn carries on.

Traces are bounded on purpose — :func:`prune` drops rows older than N days and
runs from the same background thread that opens the store, so the file can't
grow forever on a machine that runs for months.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_DB_PATH = Path.home() / "Documents" / "sensei_notes" / "traces.db"

# Keep a month of history — enough to see a pattern, small enough to ignore.
_RETENTION_DAYS = 30

# Voice pipeline stages, in the order the control room draws them.
_PIPELINE_STAGES = ("mic", "stt", "llm", "tts", "speaker")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS traces (
    id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    latency_ms INTEGER,
    model TEXT,
    user_text TEXT,
    assistant_text TEXT,
    status TEXT NOT NULL DEFAULT 'open'
);
CREATE TABLE IF NOT EXISTS steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    name TEXT,
    status TEXT,
    duration_ms INTEGER,
    detail TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pipeline (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    mic_ms INTEGER,
    stt_ms INTEGER,
    llm_ms INTEGER,
    tts_ms INTEGER,
    speaker_ms INTEGER,
    total_ms INTEGER
);
CREATE INDEX IF NOT EXISTS idx_pipeline_created ON pipeline(created_at);
CREATE INDEX IF NOT EXISTS idx_traces_started ON traces(started_at);
CREATE INDEX IF NOT EXISTS idx_steps_trace ON steps(trace_id);
"""

_lock = threading.Lock()
# trace_id -> monotonic start time, for latency that survives the async hop
_open: dict[str, float] = {}
_enabled_cache: bool | None = None
_pruned = False


def _enabled() -> bool:
    """Whether tracing is on (``SENSEI_TRACES``, default on)."""
    global _enabled_cache
    if _enabled_cache is None:
        try:
            from sensei.config import cfg

            _enabled_cache = bool(cfg.sensei_traces_enabled)
        except Exception:
            _enabled_cache = False
    return _enabled_cache


def reset_state() -> None:
    """Clear in-process caches (tests / config reloads)."""
    global _enabled_cache, _pruned
    _enabled_cache = None
    _pruned = False
    _open.clear()


def _connect() -> sqlite3.Connection:
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(_DB_PATH, timeout=5.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(_SCHEMA)
    return conn


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _prune_once() -> None:
    """Drop old rows, once per process."""
    global _pruned
    if _pruned:
        return
    _pruned = True
    try:
        cutoff = (datetime.now() - timedelta(days=_RETENTION_DAYS)).isoformat(
            timespec="seconds"
        )
        with _lock:
            conn = _connect()
            try:
                conn.execute("DELETE FROM steps WHERE trace_id IN "
                             "(SELECT id FROM traces WHERE started_at < ?)", (cutoff,))
                conn.execute("DELETE FROM traces WHERE started_at < ?", (cutoff,))
                conn.execute("DELETE FROM pipeline WHERE created_at < ?", (cutoff,))
                conn.commit()
            finally:
                conn.close()
    except Exception:
        logger.debug("Trace prune skipped", exc_info=True)


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def begin_turn(user_text: str, *, model: str = "") -> str | None:
    """Open a trace for a user turn. Returns the trace id (``None`` if off)."""
    if not _enabled():
        return None
    text = (user_text or "").strip()
    if not text:
        return None
    trace_id = uuid.uuid4().hex[:12]
    _open[trace_id] = time.monotonic()
    _prune_once()
    try:
        with _lock:
            conn = _connect()
            try:
                conn.execute(
                    "INSERT INTO traces (id, started_at, model, user_text, status) "
                    "VALUES (?, ?, ?, ?, 'open')",
                    (trace_id, _now_iso(), model or "", text[:2000]),
                )
                conn.commit()
            finally:
                conn.close()
    except Exception:
        logger.debug("Could not open trace", exc_info=True)
        return None
    return trace_id


def record_step(
    trace_id: str | None,
    kind: str,
    name: str = "",
    *,
    status: str = "ok",
    duration_ms: int = 0,
    detail: str = "",
) -> None:
    """Append one step (tool call, model rotation, …) to a trace."""
    if not _enabled() or not trace_id:
        return
    try:
        with _lock:
            conn = _connect()
            try:
                conn.execute(
                    "INSERT INTO steps (trace_id, kind, name, status, duration_ms, "
                    "detail, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        trace_id,
                        (kind or "step")[:32],
                        (name or "")[:120],
                        (status or "ok")[:32],
                        int(duration_ms),
                        (detail or "")[:500],
                        _now_iso(),
                    ),
                )
                conn.commit()
            finally:
                conn.close()
    except Exception:
        logger.debug("Could not record trace step", exc_info=True)


def end_turn(
    trace_id: str | None,
    assistant_text: str = "",
    *,
    model: str = "",
    status: str = "ok",
) -> None:
    """Close a trace and stamp its latency."""
    if not _enabled() or not trace_id:
        return
    started = _open.pop(trace_id, None)
    latency_ms = int((time.monotonic() - started) * 1000) if started is not None else 0
    try:
        with _lock:
            conn = _connect()
            try:
                conn.execute(
                    "UPDATE traces SET finished_at = ?, latency_ms = ?, "
                    "assistant_text = ?, model = COALESCE(NULLIF(?, ''), model), "
                    "status = ? WHERE id = ?",
                    (
                        _now_iso(),
                        latency_ms,
                        (assistant_text or "")[:2000],
                        (model or "")[:80],
                        (status or "ok")[:32],
                        trace_id,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
    except Exception:
        logger.debug("Could not close trace", exc_info=True)


def record_remote_turn(
    user_text: str,
    assistant_text: str = "",
    *,
    model: str = "",
    latency_ms: int = 0,
    tools: list[str] | None = None,
    stages: dict[str, Any] | None = None,
) -> bool:
    """Store a turn that happened on the phone.

    The phone is the one thinking now, so the laptop cannot time it — the phone
    reports its own latency and the tools it ran, and the row is written already
    closed. Without this the control room only ever shows PC activity, which is
    a dashboard for a system that mostly isn't the one running.
    """
    if not _enabled():
        return False
    text = (user_text or "").strip()
    if not text:
        return False

    trace_id = uuid.uuid4().hex[:12]
    elapsed = max(int(latency_ms or 0), 0)
    finished = datetime.now()
    started = finished - timedelta(milliseconds=elapsed)
    try:
        with _lock:
            conn = _connect()
            try:
                conn.execute(
                    "INSERT INTO traces (id, started_at, finished_at, latency_ms, "
                    "model, user_text, assistant_text, status) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 'ok')",
                    (
                        trace_id,
                        started.isoformat(timespec="seconds"),
                        finished.isoformat(timespec="seconds"),
                        elapsed,
                        (model or "")[:80],
                        text[:2000],
                        (assistant_text or "")[:2000],
                    ),
                )
                for tool in (tools or [])[:20]:
                    conn.execute(
                        "INSERT INTO steps (trace_id, kind, name, status, "
                        "duration_ms, detail, created_at) "
                        "VALUES (?, 'tool', ?, 'ok', 0, '', ?)",
                        (trace_id, str(tool)[:120], finished.isoformat(timespec="seconds")),
                    )
                conn.commit()
            finally:
                conn.close()
    except Exception:
        logger.debug("Could not record phone turn", exc_info=True)
        return False

    if stages:
        record_pipeline(stages)
    return True


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def recent_traces(limit: int = 20) -> list[dict[str, Any]]:
    """Most recent traces, newest first, with their steps attached."""
    if not _enabled():
        return []
    try:
        with _lock:
            conn = _connect()
            try:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    "SELECT * FROM traces ORDER BY started_at DESC, rowid DESC "
                    "LIMIT ?",
                    (limit,),
                ).fetchall()
            finally:
                conn.close()
    except Exception:
        logger.debug("Could not read traces", exc_info=True)
        return []
    return [dict(r) for r in rows]


def summary(days: int = 7) -> dict[str, Any]:
    """Aggregate stats for the last *days*: counts, latency, tool health, errors."""
    empty: dict[str, Any] = {
        "turns": 0,
        "avg_latency_ms": 0,
        "p90_latency_ms": 0,
        "errors": 0,
        "top_tools": [],
        "tool_calls": 0,
        "tool_errors": 0,
        "tool_health": [],
    }
    if not _enabled():
        return empty
    cutoff = (datetime.now() - timedelta(days=max(1, days))).isoformat(
        timespec="seconds"
    )
    try:
        with _lock:
            conn = _connect()
            try:
                cur = conn.execute(
                    "SELECT COUNT(*), AVG(latency_ms), "
                    "SUM(CASE WHEN status != 'ok' AND status != 'open' THEN 1 ELSE 0 END) "
                    "FROM traces WHERE started_at >= ?",
                    (cutoff,),
                )
                turns, avg_latency, errors = cur.fetchone()
                latencies = [
                    r[0]
                    for r in conn.execute(
                        "SELECT latency_ms FROM traces WHERE started_at >= ? "
                        "AND latency_ms IS NOT NULL ORDER BY latency_ms",
                        (cutoff,),
                    ).fetchall()
                ]
                tools = conn.execute(
                    "SELECT name, COUNT(*) AS n FROM steps st "
                    "JOIN traces t ON t.id = st.trace_id "
                    "WHERE t.started_at >= ? AND st.kind = 'tool' "
                    "GROUP BY name ORDER BY n DESC LIMIT 5",
                    (cutoff,),
                ).fetchall()
                # Per-tool health for the HUD: total calls + how many failed.
                # Step statuses are `done` from the voice agent and `ok` from
                # tests, so anything else counts as a failure.
                health = conn.execute(
                    "SELECT COALESCE(st.name, '') AS name, COUNT(*) AS n, "
                    "SUM(CASE WHEN COALESCE(st.status, '') IN "
                    "('ok', 'done', 'started', 'running', 'open', '') "
                    "THEN 0 ELSE 1 END) AS errs "
                    "FROM steps st JOIN traces t ON t.id = st.trace_id "
                    "WHERE t.started_at >= ? AND st.kind = 'tool' "
                    "GROUP BY name ORDER BY errs DESC, n DESC LIMIT 8",
                    (cutoff,),
                ).fetchall()
                calls, failed = conn.execute(
                    "SELECT COUNT(*), SUM(CASE WHEN COALESCE(st.status, '') IN "
                    "('ok', 'done', 'started', 'running', 'open', '') "
                    "THEN 0 ELSE 1 END) "
                    "FROM steps st JOIN traces t ON t.id = st.trace_id "
                    "WHERE t.started_at >= ? AND st.kind = 'tool'",
                    (cutoff,),
                ).fetchone()
            finally:
                conn.close()
    except Exception:
        logger.debug("Could not summarise traces", exc_info=True)
        return empty

    p90 = 0
    if latencies:
        p90 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.9))]
    return {
        "turns": int(turns or 0),
        "avg_latency_ms": int(avg_latency or 0),
        "p90_latency_ms": int(p90),
        "errors": int(errors or 0),
        "top_tools": [{"name": name, "count": int(n)} for name, n in tools],
        "tool_calls": int(calls or 0),
        "tool_errors": int(failed or 0),
        "tool_health": [
            {"name": name, "count": int(n), "errors": int(errs or 0)}
            for name, n, errs in health
        ],
    }


def record_pipeline(stages: dict[str, Any]) -> None:
    """Store one turn's per-stage pipeline latency (ms) for the trend strip."""
    if not _enabled():
        return
    clean: dict[str, int | None] = {}
    for name in _PIPELINE_STAGES:
        try:
            clean[name] = int(stages.get(name))  # type: ignore[union-attr]
        except (AttributeError, TypeError, ValueError):
            clean[name] = None
    if all(value is None for value in clean.values()):
        return
    total = sum(v for v in clean.values() if v is not None)
    try:
        with _lock:
            conn = _connect()
            try:
                conn.execute(
                    "INSERT INTO pipeline (created_at, mic_ms, stt_ms, llm_ms, "
                    "tts_ms, speaker_ms, total_ms) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        _now_iso(),
                        clean["mic"],
                        clean["stt"],
                        clean["llm"],
                        clean["tts"],
                        clean["speaker"],
                        total,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
    except Exception:
        logger.debug("Could not record pipeline timings", exc_info=True)


def pipeline_trend(limit: int = 40) -> dict[str, Any]:
    """Recent per-turn pipeline timings (newest first) + per-stage averages."""
    empty: dict[str, Any] = {"turns": [], "averages": {}, "count": 0}
    if not _enabled():
        return empty
    try:
        with _lock:
            conn = _connect()
            try:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    "SELECT created_at, mic_ms, stt_ms, llm_ms, tts_ms, speaker_ms, "
                    "total_ms FROM pipeline ORDER BY id DESC LIMIT ?",
                    (max(1, int(limit)),),
                ).fetchall()
                avgs = conn.execute(
                    "SELECT AVG(mic_ms), AVG(stt_ms), AVG(llm_ms), AVG(tts_ms), "
                    "AVG(speaker_ms), AVG(total_ms), COUNT(*) FROM pipeline"
                ).fetchone()
            finally:
                conn.close()
    except Exception:
        logger.debug("Could not read the pipeline trend", exc_info=True)
        return empty
    averages = {
        name: (int(value) if value is not None else None)
        for name, value in zip(_PIPELINE_STAGES + ("total",), avgs[:6])
    }
    return {
        "turns": [dict(r) for r in rows],
        "averages": averages,
        "count": int(avgs[6] or 0),
    }


def clear_traces() -> int:
    """Delete all traces and steps. Returns how many traces were removed."""
    try:
        with _lock:
            conn = _connect()
            try:
                count = int(conn.execute("SELECT COUNT(*) FROM traces").fetchone()[0])
                conn.execute("DELETE FROM steps")
                conn.execute("DELETE FROM traces")
                conn.commit()
            finally:
                conn.close()
        _open.clear()
        logger.info("Cleared %d trace(s)", count)
        return count
    except Exception:
        logger.debug("Could not clear traces", exc_info=True)
        return 0


__all__ = [
    "begin_turn",
    "clear_traces",
    "end_turn",
    "pipeline_trend",
    "recent_traces",
    "record_pipeline",
    "record_step",
    "reset_state",
    "summary",
]

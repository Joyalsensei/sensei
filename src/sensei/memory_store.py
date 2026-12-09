"""Persistent memory store — SQLite conversation log + durable facts.

Everything lives in one local file, ``Documents/sensei_notes/sensei_memory.db``
(the same folder as the reminders file) and never leaves the machine.

Two kinds of memory:

* **Conversation log** — every user/assistant turn, appended automatically.
  This is the "what did we talk about" recall.
* **Facts** — the durable, worth-remembering bits (preferences, decisions,
  project details) stored either by SENSEI via the ``store_memory()`` tool
  (``trust='explicit'``) or by the background extractor
  (:mod:`sensei.memory_extractor`, ``trust='auto'``). Searched by keyword
  overlap (milliseconds, no embedding model) and injected into the prompt at
  session start so recall happens just when needed.

Facts also carry a **trust level**. ``explicit`` (the user said it and SENSEI
chose to keep it) and ``auto`` (extracted from a normal exchange) are both
injected into the prompt. ``untrusted`` facts came out of text that looked
like a prompt-injection attempt or an external document, so they stay
searchable but are never fed back to the model automatically — memory is
persistent state, and persistent state is exactly what an injection would
want to reach.

Deliberately lightweight: stdlib ``sqlite3`` only, no new dependency, no
background indexing, no resident models. The DB is a few MB even after
thousands of turns.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# ── Store location ───────────────────────────────────────────────────────────
_STORE_DIR = Path.home() / "Documents" / "sensei_notes"
_DB_PATH = _STORE_DIR / "sensei_memory.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversation_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS facts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_used_at TEXT,
    times_used INTEGER NOT NULL DEFAULT 0,
    trust TEXT NOT NULL DEFAULT 'explicit'
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""

# SQLite connections aren't shared across threads — every operation opens a
# short-lived connection and serializes on this lock (writes are tiny).
_lock = threading.Lock()

# Common words that carry no recall signal for keyword search.
_STOPWORDS = {
    "the", "a", "an", "and", "or", "but", "if", "to", "of", "in", "on",
    "for", "with", "is", "are", "was", "were", "be", "been", "i", "you",
    "my", "your", "me", "it", "that", "this", "these", "those", "do",
    "does", "did", "what", "when", "where", "how", "why", "can", "could",
    "should", "would", "will", "want", "need", "please", "tell", "about",
    "from", "have", "has", "had", "not", "no", "yes", "sir", "boss", "like",
    "just", "really", "okay", "ok", "also", "then", "there", "here", "some",
    "thing", "things", "one", "get", "got", "going", "know",
}

# Facts whose token overlap is at least this are treated as duplicates.
_DUP_JACCARD = 0.7

# Trust levels. 'explicit' = SENSEI chose to store it, 'auto' = the background
# extractor pulled it out of a normal exchange, 'untrusted' = it came from text
# that looked like an injection attempt (searchable, but never auto-injected).
TRUST_EXPLICIT = "explicit"
TRUST_AUTO = "auto"
TRUST_UNTRUSTED = "untrusted"
_TRUST_LEVELS = (TRUST_EXPLICIT, TRUST_AUTO, TRUST_UNTRUSTED)
# Levels that are fed back into the system prompt.
_INJECTABLE_TRUST = (TRUST_EXPLICIT, TRUST_AUTO)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _connect() -> sqlite3.Connection:
    _STORE_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(_DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(_SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Bring an older DB up to the current schema, in place.

    ``CREATE TABLE IF NOT EXISTS`` only helps brand-new stores, so a column
    added later has to be handled explicitly. Every ALTER is idempotent: the
    duplicate-column error means the migration already ran.
    """
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(facts)")}
        if "trust" not in cols:
            conn.execute(
                "ALTER TABLE facts ADD COLUMN trust TEXT NOT NULL "
                "DEFAULT 'explicit'"
            )
            conn.commit()
            logger.info("Memory schema migrated — facts.trust added")
    except sqlite3.OperationalError:
        logger.debug("Memory schema migration skipped", exc_info=True)


# ── Token helpers ────────────────────────────────────────────────────────────

def _tokens(text: str) -> set[str]:
    """Lowercased content words — the recall signal for keyword search."""
    return set(re.findall(r"[a-z0-9']+", text.lower())) - _STOPWORDS


def _jaccard(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _fact_row(r: sqlite3.Row) -> dict[str, Any]:
    keys = r.keys()
    return {
        "id": r["id"],
        "text": r["text"],
        "category": r["category"],
        "created_at": r["created_at"],
        "last_used_at": r["last_used_at"],
        "times_used": r["times_used"],
        "trust": r["trust"] if "trust" in keys else TRUST_EXPLICIT,
    }


# ── Conversation log ─────────────────────────────────────────────────────────

def log_turn(role: str, text: str) -> None:
    """Append one conversation turn (``role`` in user/assistant)."""
    text = text.strip()
    if not text or role not in ("user", "assistant"):
        return
    with _lock:
        conn = _connect()
        try:
            conn.execute(
                "INSERT INTO conversation_log (role, text, created_at) VALUES (?, ?, ?)",
                (role, text, _now()),
            )
            conn.commit()
        finally:
            conn.close()


def recent_conversation(limit: int = 8) -> list[dict[str, Any]]:
    """The most recent turns, oldest-first (for prompt injection)."""
    with _lock:
        conn = _connect()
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


# ── Facts ────────────────────────────────────────────────────────────────────

def add_fact(
    text: str,
    category: str = "",
    trust: str = TRUST_EXPLICIT,
) -> int | None:
    """Store a durable fact, deduplicating near-duplicates.

    A near-verbatim repeat (identical text) is skipped and the existing fact
    id is returned. A *correction* — a near-duplicate whose text differs, e.g.
    a fixed spelling like "Joel" → "Joyal" — **updates the existing fact in
    place**, so the newest version always wins instead of being silently
    dropped. Unrelated text is stored as a new fact.

    ``trust`` is one of ``explicit`` (SENSEI stored it deliberately),
    ``auto`` (background extraction) or ``untrusted`` (looked like an
    injection attempt — searchable, never injected into the prompt). A
    correction can only *raise* an existing fact's trust, never lower it, so
    re-extracting an already-confirmed fact can't demote it.

    Returns the fact id (existing one on dedupe/update), or ``None`` if the
    text was empty.
    """
    text = text.strip()
    if not text:
        return None
    trust = (trust or TRUST_EXPLICIT).strip().lower()
    if trust not in _TRUST_LEVELS:
        trust = TRUST_EXPLICIT
    with _lock:
        conn = _connect()
        try:
            existing = conn.execute("SELECT id, text, trust FROM facts").fetchall()
            for fid, ftext, ftrust in existing:
                if _jaccard(text, ftext) >= _DUP_JACCARD:
                    if text == ftext:
                        logger.info("Duplicate fact (existing id=%s)", fid)
                    else:
                        # A correction/refinement of an existing memory —
                        # overwrite it so the newest version wins. Keep the
                        # original category unless the correction names one.
                        # Trust only ever goes up: an explicitly stored fact
                        # stays explicit even when auto-extraction repeats it
                        # with slightly different wording.
                        new_trust = _max_trust(ftrust or TRUST_EXPLICIT, trust)
                        if (category or "").strip():
                            conn.execute(
                                "UPDATE facts SET text = ?, category = ?, "
                                "trust = ? WHERE id = ?",
                                (text, (category or "").strip(), new_trust, fid),
                            )
                        else:
                            conn.execute(
                                "UPDATE facts SET text = ?, trust = ? WHERE id = ?",
                                (text, new_trust, fid),
                            )
                        conn.commit()
                        logger.info(
                            "Fact updated (existing id=%s): %r", fid, text
                        )
                    return fid
            cur = conn.execute(
                "INSERT INTO facts (text, category, created_at, trust) "
                "VALUES (?, ?, ?, ?)",
                (text, (category or "").strip(), _now(), trust),
            )
            conn.commit()
            logger.info("Fact stored (%s): %r", trust, text)
            return int(cur.lastrowid)
        finally:
            conn.close()


def _max_trust(a: str, b: str) -> str:
    """The stronger of two trust levels (untrusted < auto < explicit)."""
    order = {TRUST_UNTRUSTED: 0, TRUST_AUTO: 1, TRUST_EXPLICIT: 2}
    return a if order.get(a, 2) >= order.get(b, 2) else b


def search_facts(query: str, limit: int = 5) -> list[dict[str, Any]]:
    """Facts relevant to ``query``, by keyword overlap (fast, no embeddings).

    Facts with no keyword overlap are excluded; hits are ordered by match
    strength then recency, and their usage counter is bumped.
    """
    q_tokens = _tokens(query)
    with _lock:
        conn = _connect()
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT id, text, category, created_at, last_used_at, "
                "times_used, trust FROM facts"
            ).fetchall()
        finally:
            conn.close()

    if not q_tokens:
        return [_fact_row(r) for r in rows[:limit]]

    scored: list[tuple[int, sqlite3.Row]] = []
    for r in rows:
        overlap = len(q_tokens & _tokens(r["text"]))
        if overlap:
            scored.append((overlap, r))
    scored.sort(key=lambda x: (-x[0], x[1]["created_at"]))
    hits = [_fact_row(r) for _, r in scored[:limit]]

    if hits:
        with _lock:
            conn = _connect()
            try:
                conn.executemany(
                    "UPDATE facts SET times_used = times_used + 1, "
                    "last_used_at = ? WHERE id = ?",
                    [(_now(), h["id"]) for h in hits],
                )
                conn.commit()
            finally:
                conn.close()
    return hits


def recent_facts(limit: int = 5) -> list[dict[str, Any]]:
    """The most recently stored facts."""
    with _lock:
        conn = _connect()
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT id, text, category, created_at, last_used_at, "
                "times_used, trust FROM facts ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        finally:
            conn.close()
    return [_fact_row(r) for r in rows]


def list_facts() -> list[dict[str, Any]]:
    """Every stored fact, oldest first."""
    with _lock:
        conn = _connect()
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT id, text, category, created_at, last_used_at, "
                "times_used, trust FROM facts ORDER BY id"
            ).fetchall()
        finally:
            conn.close()
    return [_fact_row(r) for r in rows]


def count_facts() -> int:
    with _lock:
        conn = _connect()
        try:
            return int(conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0])
        finally:
            conn.close()


def match_facts(query: str, limit: int = 3) -> list[dict[str, Any]]:
    """Facts that plausibly mean ``query``, best first — for forgetting one.

    Looser than :func:`search_facts` on purpose: a user says "forget the pasta
    thing", not the exact wording they gave weeks ago. Exact text scores 100, a
    substring 60, and each shared content word 10, so an exact match always
    outranks a fuzzy one and a two-word overlap outranks a one-word one.
    Scores are returned so the caller can tell a clear winner from a tie —
    deleting the wrong memory is worse than asking which one was meant.
    """
    text = (query or "").strip().lower()
    if not text:
        return []
    q_tokens = _tokens(text)
    with _lock:
        conn = _connect()
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT id, text, category, created_at, last_used_at, "
                "times_used, trust FROM facts"
            ).fetchall()
        finally:
            conn.close()

    scored: list[tuple[int, str, sqlite3.Row]] = []
    for r in rows:
        lowered = r["text"].lower()
        if lowered == text:
            score = 100
        elif text in lowered:
            score = 60
        else:
            score = len(q_tokens & _tokens(r["text"])) * 10
        if score > 0:
            scored.append((score, r["created_at"], r))
    # Highest score first; on a tie the newer fact wins.
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [{**_fact_row(r), "score": score} for score, _, r in scored[:limit]]


def update_fact(
    fact_id: int,
    text: str,
    category: str | None = None,
) -> dict[str, Any] | None:
    """Edit one fact in place, keeping its id, trust and usage history.

    Deliberately separate from :func:`add_fact`: storing a fact runs the
    near-duplicate rule and can rewrite a *different* row, which is wrong when
    the user is looking at one specific memory and correcting it. Returns the
    updated fact, or ``None`` when the id no longer exists.
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("A fact needs some text.")
    with _lock:
        conn = _connect()
        try:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT id, text, category, created_at, last_used_at, "
                "times_used, trust FROM facts WHERE id = ?",
                (fact_id,),
            ).fetchone()
            if row is None:
                return None
            if category is None:
                conn.execute(
                    "UPDATE facts SET text = ? WHERE id = ?", (text, fact_id)
                )
            else:
                conn.execute(
                    "UPDATE facts SET text = ?, category = ? WHERE id = ?",
                    (text, (category or "").strip(), fact_id),
                )
            conn.commit()
            updated = dict(row)
            updated["text"] = text
            updated["category"] = (
                row["category"] if category is None else (category or "").strip()
            )
        finally:
            conn.close()
    logger.info("Fact edited (id=%s): %r", fact_id, text)
    return updated


def delete_fact(fact_id: int) -> dict[str, Any] | None:
    """Delete exactly one fact by id. Returns the removed fact, or ``None``.

    Deletion by id rather than by text keeps the operation honest: the caller
    shows the user the fact it matched *before* it disappears.
    """
    with _lock:
        conn = _connect()
        try:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT id, text, category, created_at, last_used_at, "
                "times_used, trust FROM facts WHERE id = ?",
                (fact_id,),
            ).fetchone()
            if row is None:
                return None
            conn.execute("DELETE FROM facts WHERE id = ?", (fact_id,))
            conn.commit()
            removed = _fact_row(row)
        finally:
            conn.close()
    logger.info("Fact forgotten (id=%s): %r", fact_id, removed["text"])
    return removed


def clear_memory() -> dict[str, int]:
    """Delete everything (conversation log + facts). Returns counts removed."""
    with _lock:
        conn = _connect()
        try:
            facts = int(conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0])
            turns = int(conn.execute("SELECT COUNT(*) FROM conversation_log").fetchone()[0])
            conn.execute("DELETE FROM facts")
            conn.execute("DELETE FROM conversation_log")
            conn.execute("DELETE FROM meta WHERE key = 'last_nudge_count'")
            conn.commit()
        finally:
            conn.close()
    logger.info("Memory cleared (%d facts, %d turns)", facts, turns)
    return {"facts": facts, "turns": turns}


# ── Prompt context block ─────────────────────────────────────────────────────

def build_context_block(max_facts: int = 5, max_turns: int = 4) -> str:
    """A short memory digest for the system prompt.

    Only included when there is something worth saying, so an empty memory
    adds zero tokens. ``untrusted`` facts are never injected — they stay
    searchable through ``search_memory()`` but can't steer the model on their
    own, which is the whole point of keeping them out of the prompt.
    """
    parts: list[str] = []

    placeholders = ",".join("?" for _ in _INJECTABLE_TRUST)
    with _lock:
        conn = _connect()
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT id, text, category, created_at, last_used_at, "
                "times_used, trust FROM facts "
                f"WHERE trust IN ({placeholders}) ORDER BY id DESC LIMIT ?",
                (*_INJECTABLE_TRUST, max_facts),
            ).fetchall()
        finally:
            conn.close()

    facts = [_fact_row(r) for r in rows]
    if facts:
        lines = [f"- {f['text']}" for f in facts]
        parts.append("Things I know about the user:\n" + "\n".join(lines))

    turns = recent_conversation(max_turns)
    if turns:
        lines = []
        for t in turns:
            who = "User" if t["role"] == "user" else "SENSEI"
            lines.append(f"{who}: {t['text'][:160]}")
        parts.append("Recent conversation:\n" + "\n".join(lines))

    return "\n\n".join(parts)


# ── Review nudge (meta) ──────────────────────────────────────────────────────

def _get_meta(key: str) -> str:
    with _lock:
        conn = _connect()
        try:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            return row[0] if row else ""
        finally:
            conn.close()


def _set_meta(key: str, value: str) -> None:
    with _lock:
        conn = _connect()
        try:
            conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
            conn.commit()
        finally:
            conn.close()


def nudge_due(threshold: int) -> bool:
    """True when the fact count has grown by ``threshold`` since the last nudge.

    This is the gentle "your memory has grown — review it?" reminder. A
    threshold of 0 disables it.
    """
    if threshold <= 0:
        return False
    try:
        count = count_facts()
        if count < threshold:
            return False
        last = 0
        raw = _get_meta("last_nudge_count")
        if raw:
            last = int(raw)
        return (count - last) >= threshold
    except Exception:
        return False


def mark_nudge_done() -> None:
    """Record the current fact count so the next nudge waits another threshold."""
    _set_meta("last_nudge_count", str(count_facts()))


def ambient_nudge_due(threshold: int) -> bool:
    """True when memory has grown by ``threshold`` since the last AMBIENT nudge.

    Separate from ``nudge_due`` (the in-session greeting) — this one drives
    the standby's proactive voice, so a memory reminder spoken in standby
    never suppresses the greeting's own nudge and vice versa.
    """
    if threshold <= 0:
        return False
    try:
        count = count_facts()
        if count < threshold:
            return False
        raw = _get_meta("last_ambient_nudge_count")
        last = int(raw) if raw else 0
        return (count - last) >= threshold
    except Exception:
        return False


def mark_ambient_nudge_done() -> None:
    """Record the fact count after an ambient memory nudge was delivered."""
    _set_meta("last_ambient_nudge_count", str(count_facts()))


# ── Compaction ───────────────────────────────────────────────────────────────

# SQLite never returns freed pages to the file on its own, so a long-lived
# conversation log keeps growing even after deletes. Auto-VACUUM once the DB
# passes this size, at most once per day, in the background.
_COMPACT_THRESHOLD_BYTES = 4 * 1024 * 1024


def compact_memory() -> dict[str, int]:
    """VACUUM the store and report bytes freed."""
    before = _DB_PATH.stat().st_size if _DB_PATH.exists() else 0
    with _lock:
        conn = _connect()
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("VACUUM")
            # Record the date on the SAME connection — _set_meta would try to
            # re-acquire the (non-reentrant) module lock we already hold.
            conn.execute(
                "INSERT INTO meta (key, value) VALUES ('last_compact_date', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (datetime.now().strftime("%Y-%m-%d"),),
            )
            conn.commit()
        except sqlite3.OperationalError:
            logger.debug("Compact skipped — DB busy", exc_info=True)
            return {"before": before, "after": before, "freed": 0}
        finally:
            conn.close()
    after = _DB_PATH.stat().st_size if _DB_PATH.exists() else 0
    freed = max(0, before - after)
    if freed:
        logger.info("Memory DB compacted — freed %.1f MB", freed / 1e6)
    return {"before": before, "after": after, "freed": freed}


def _auto_compact_once() -> None:
    """Background compaction at import: only when big AND not done today.

    Runs on a daemon thread so module import never blocks on a VACUUM; every
    failure path just skips (the DB itself is never at risk).
    """
    try:
        if not _DB_PATH.exists() or _DB_PATH.stat().st_size < _COMPACT_THRESHOLD_BYTES:
            return
        if _get_meta("last_compact_date") == datetime.now().strftime("%Y-%m-%d"):
            return
        compact_memory()
    except Exception:
        logger.debug("Auto-compact check skipped", exc_info=True)


threading.Thread(
    target=_auto_compact_once, daemon=True, name="sensei-db-compact"
).start()

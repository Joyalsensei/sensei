"""Personality — the layer that makes her sound like SENSEI, not a support bot.

The base prompt in ``voice_agent.py`` fixes *who* she is. This module fixes
*how she is right now*: the same facts delivered briskly at 7 am, warmly at
8 pm, quietly at midnight. It also carries the rules that stop a capable
assistant from sounding like a chatbot — match the user's length, reuse the
words they actually used, never open with filler.

Everything here is pure and clock-injectable, so tone can be tested at any
hour without waiting for it. ``SENSEI_PERSONA=off`` silences the block and
leaves the base prompt exactly as it was.
"""

from __future__ import annotations

import os
from datetime import datetime

# Bands, in the order a day meets them. Hours are [start, end).
_BANDS: tuple[tuple[int, int, str], ...] = (
    (0, 5, "late night"),
    (5, 9, "early morning"),
    (9, 12, "morning"),
    (12, 17, "afternoon"),
    (17, 22, "evening"),
    (22, 24, "night"),
)

_GUIDANCE: dict[str, str] = {
    "late night": (
        "He's up late. One or two sentences, no small talk, and don't start "
        "anything that can wait until morning unless he asks for it."
    ),
    "early morning": (
        "He's just up. Be brisk and practical — what matters today, in the "
        "fewest words that still say it."
    ),
    "morning": (
        "The day is getting going. Lead with the answer; offer the next useful "
        "step only when it's obvious."
    ),
    "afternoon": (
        "Midday energy. Stay even and efficient, match his pace, and keep the "
        "dry asides rare."
    ),
    "evening": (
        "He's winding down. Warmer is allowed here — a little more room for a "
        "dry remark, and a shorter answer still."
    ),
    "night": (
        "He's heading to bed. Be quiet and brief, don't introduce new tasks, "
        "and if he says goodnight, let him go."
    ),
}

_RULES = (
    "How you sound, whatever the hour:\n"
    "• Match his length. A one-word question gets a sentence, not a paragraph.\n"
    "• Use his words back — the names, places and phrases he actually said. If "
    "he calls it \"the report\", don't call it \"your document\".\n"
    "• Dry humour at most once a turn, and never at his expense.\n"
    "• Never open with filler: no \"Great question\", no \"Certainly\", no "
    "\"I'd be happy to\". Start with the answer.\n"
    "• Never repeat a greeting you already used this session.\n"
    "• If he's short with you, get shorter. If he's chatty, you may be a "
    "little warmer — never the other way round."
)


def enabled() -> bool:
    """Is the personality block on? ``SENSEI_PERSONA=off`` disables it."""
    raw = os.environ.get("SENSEI_PERSONA", "").strip().lower()
    return raw not in ("0", "off", "false", "no")


def band_for(hour: int) -> str:
    """The name of the part of day ``hour`` falls in (0–23)."""
    for start, end, name in _BANDS:
        if start <= hour < end:
            return name
    return "morning"


def clock_label(now: datetime) -> str:
    """``11:05 pm`` — spoken-style, no leading zero."""
    hour = now.hour % 12 or 12
    suffix = "am" if now.hour < 12 else "pm"
    return f"{hour}:{now.minute:02d} {suffix}"


def persona_block(now: datetime | None = None) -> str:
    """The time-aware personality block, or ``""`` when disabled.

    Injected after the base prompt so identity stays fixed while delivery
    adapts. Kept short (~15 lines): every line here rides in every request.
    """
    if not enabled():
        return ""
    now = now or datetime.now()
    band = band_for(now.hour)
    guidance = _GUIDANCE.get(band, _GUIDANCE["morning"])
    return (
        "=== PERSONALITY (this hour) ===\n"
        f"It is {clock_label(now)} — {band}. {guidance}\n"
        "\n"
        f"{_RULES}"
    )

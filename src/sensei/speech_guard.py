"""Reply guard — stop tool-call artifacts from reaching the speaker.

SENSEI's spoken replies come straight from the LLM's text stream. The model
occasionally leaks tool-call noise into that text: function-call tags
(``<function=get_time>``), backticked identifiers (``get_time``), or
empty-paren invocations (``get_time()``). This module strips those
unambiguous artifacts before the text reaches TTS.

Deliberately conservative: it only removes text that could never be part of
natural speech. Narration like "Let me get the time" is a *model behaviour*
problem — that's handled by the system prompt (see voice_agent.py), not here,
because stripping whole sentences risks mangling legitimate replies.
"""

from __future__ import annotations

import re

# Function-call tags: <function=...> <tool=...> <call name="..."> etc.
_TAG_RE = re.compile(r"<[^>]*(?:function|tool|call|invoke)[^>]*>", re.IGNORECASE)
# Backtick-quoted identifiers: `get_time`
_BACKTICK_RE = re.compile(r"`[^`]+`")
# Empty-paren invocations: get_time()
_CALL_RE = re.compile(r"\b[\w.]+\s*\(\s*\)")
# Collapse any runs of spaces left behind after stripping.
_WS_RE = re.compile(r"[ \t]{2,}")


def sanitize_spoken_text(text: str) -> str:
    """Remove tool-call artifacts from a spoken reply. Never raises."""
    if not text:
        return text
    cleaned = _TAG_RE.sub("", text)
    cleaned = _BACKTICK_RE.sub("", cleaned)
    cleaned = _CALL_RE.sub("", cleaned)
    cleaned = _WS_RE.sub(" ", cleaned)
    return cleaned.strip()

"""Model-agnostic inference engines — local backends behind the LLM chain.

SENSEI's brain was cloud-only: Gemini first, then Groq / OpenRouter as
cross-provider fallbacks. Every one of those is a metered API, so when the
free tiers are exhausted the assistant has nothing left to think with.

This module adds the missing floor. Any server that speaks the OpenAI
chat-completions API can become an engine:

* **Ollama** — ``http://127.0.0.1:11434/v1`` (the default)
* **LM Studio** — ``http://127.0.0.1:1234/v1``
* **llama.cpp server**, **vLLM**, **LocalAI** — their ``/v1`` endpoints

Local engines are appended to the END of the rotation chain (see
``voice_agent.entrypoint``), so they cost nothing when the cloud is healthy
and answer instantly when it isn't. Nothing here imports a new dependency:
``livekit-plugins-openai`` (already installed) talks to every one of them, and
discovery is a single ``GET /v1/models`` with a short timeout so a machine
without a local server boots exactly as fast as before.

It also owns the shared *context-overflow* classification that ``llm_guard``
uses: a prompt that exceeds the served model's context window is a property
of the conversation, not of the model, so the guard must rotate past it
instead of parking a perfectly healthy engine.
"""

from __future__ import annotations

import json
import logging
import urllib.request
from typing import Any

logger = logging.getLogger(__name__)

# Discovery must never delay a session start — a machine with no local server
# is the common case, and a refused connection returns immediately anyway.
_PROBE_TIMEOUT = 1.5

# Substrings that identify an error body as a context-window overflow. Every
# marker is anchored on "context" on purpose: generic phrases ("too many
# tokens", "please reduce") also appear in unrelated 400 bodies (max_tokens
# validation, rate limiting) and would misclassify those as "conversation too
# long" — which would make the guard rotate through the whole chain for
# nothing.
CONTEXT_LENGTH_MARKERS = (
    "context length",
    "maximum context",
    "context window",
    "maximum_context",
    "context_length_exceeded",
    "input is too long",
    "prompt is too long",
)


# ---------------------------------------------------------------------------
# Error classification
# ---------------------------------------------------------------------------


def _error_text(exc: BaseException | None) -> str:
    """Flatten an exception (and its whole cause chain) into one lowercase string."""
    parts: list[str] = []
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        body = getattr(exc, "body", None)
        if isinstance(body, dict):
            body = str(body)
        for piece in (body, getattr(exc, "message", None), getattr(exc, "msg", None)):
            if piece:
                parts.append(str(piece))
        parts.append(str(exc))
        exc = exc.__cause__
    return " ".join(parts).lower()


def looks_like_context_overflow(text: str) -> bool:
    """True when *text* reads like a context-window overflow error."""
    low = (text or "").lower()
    return any(marker in low for marker in CONTEXT_LENGTH_MARKERS)


def is_context_overflow_error(exc: BaseException | None) -> bool:
    """True when ``exc`` (or anything in its cause chain) is a context overflow."""
    if exc is None:
        return False
    return looks_like_context_overflow(_error_text(exc))


# ---------------------------------------------------------------------------
# Local engine discovery
# ---------------------------------------------------------------------------


def probe_local_engine(
    base_url: str,
    *,
    timeout: float = _PROBE_TIMEOUT,
) -> list[str]:
    """Return the model ids a local OpenAI-compatible server advertises.

    ``GET {base_url}/models`` is the one endpoint every OpenAI-compatible
    server implements. Any failure (offline, not running, wrong port, HTML
    instead of JSON) returns an empty list — probing is best-effort and must
    never take the agent down.
    """
    url = base_url.rstrip("/") + "/models"
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:  # noqa: BLE001 — every failure means "not available"
        logger.debug("Local engine probe at %s failed: %s", url, exc)
        return []

    data = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(data, list):
        return []
    models: list[str] = []
    for item in data:
        if isinstance(item, dict):
            name = item.get("id") or item.get("name") or item.get("model")
        else:
            name = item
        if isinstance(name, str) and name.strip():
            models.append(name.strip())
    return models


def resolve_local_model(
    base_url: str,
    configured: str = "",
    *,
    timeout: float = _PROBE_TIMEOUT,
) -> tuple[str, list[str]]:
    """Pick the local model to serve: the configured one, else the first advertised.

    Returns ``(model, all_models)``. An empty ``model`` means the server is
    unreachable or has nothing pulled — the caller skips the engine entirely.
    A configured model is honoured even if the listing looks different (some
    servers list aliases only), but it is still verified when the list is
    non-empty so a stale ``.env`` value doesn't produce an engine that 404s
    on its first turn.
    """
    available = probe_local_engine(base_url, timeout=timeout)
    configured = (configured or "").strip()
    if configured:
        if not available or configured in available:
            return configured, available
        logger.warning(
            "Local engine model %r is not advertised by %s (has: %s) — using "
            "the first available model instead",
            configured,
            base_url,
            ", ".join(available) or "none",
        )
        return available[0], available
    return (available[0] if available else ""), available


def build_local_engines(
    *,
    mode: str,
    base_url: str,
    model: str = "",
    api_key: str = "local",
) -> list[Any]:
    """Build the local engine(s) to append to the LLM rotation chain.

    ``mode`` is the ``SENSEI_LOCAL_ENGINE`` setting:

    * ``off``  — never build anything (returns ``[]``)
    * ``auto`` — build only when the server answers (the default)
    * ``on``   — build even when the probe fails, so a server that starts a
      few seconds late still gets used; a dead engine just cools down like any
      other unhealthy model in the chain
    """
    mode = (mode or "").strip().lower()
    if mode in ("", "off", "none", "false", "0"):
        return []

    resolved, available = resolve_local_model(base_url, model)
    if not resolved:
        if mode in ("on", "require", "required", "true", "1"):
            logger.warning(
                "SENSEI_LOCAL_ENGINE=%s but no local model answered at %s — "
                "no local fallback this session",
                mode,
                base_url,
            )
        else:
            logger.debug("No local engine answering at %s — skipping", base_url)
        return []

    try:
        from livekit.plugins import openai as _openai_plugin
    except Exception:
        logger.warning("livekit-plugins-openai unavailable — no local engine")
        return []

    try:
        engine = _openai_plugin.LLM(
            model=resolved,
            api_key=api_key or "local",
            base_url=base_url,
        )
    except Exception:
        logger.warning(
            "Could not initialise local engine %s at %s", resolved, base_url,
            exc_info=True,
        )
        return []

    logger.info(
        "Local engine ready — %s at %s (server advertises: %s)",
        resolved,
        base_url,
        ", ".join(available) or "unknown",
    )
    return [engine]


__all__ = [
    "CONTEXT_LENGTH_MARKERS",
    "build_local_engines",
    "is_context_overflow_error",
    "looks_like_context_overflow",
    "probe_local_engine",
    "resolve_local_model",
]

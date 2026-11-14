"""Quota-aware LLM wrapper — automatic model rotation + graceful fallback.

The Gemini free tier allows roughly 5 requests/minute per model per project.
When the active model's budget runs out for the current minute, every
generation fails with HTTP 429 / RESOURCE_EXHAUSTED. Instead of letting the
turn go silent (or forcing the user to edit .env by hand), ``QuotaGuardLLM``:

1. automatically rotates to the next model in its chain and **retries the
   current turn** on that model, so the conversation keeps flowing;
2. tracks a per-model cooldown (~60s — the free-tier per-minute window) so
   an exhausted model is skipped *while cooling* but **comes back into the
   rotation once its clock resets**, instead of being abandoned for the
   whole session; and
3. permanently skips models that no longer exist (HTTP 404 — renamed or
   removed server-side), so a dead model can't stall a turn that would
   otherwise succeed on a later model; and
4. only when *every* model is cooling down does it speak one short
   in-character message through the normal voice pipeline.
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections.abc import Callable, Sequence
from typing import Any

from livekit.agents import llm as lk_llm
from livekit.agents.types import APIConnectOptions, DEFAULT_API_CONNECT_OPTIONS
from livekit.plugins import google

from sensei.engines import looks_like_context_overflow
from sensei.speech_guard import sanitize_spoken_text

logger = logging.getLogger(__name__)

# Spoken only when every model in the chain is quota-exhausted — keep it
# short and in character (FRIDAY). The user hears this via the voice ladder.
QUOTA_FALLBACK_TEXT = (
    "Boss, I've hit the rate limit on every model I have right now. "
    "Give me about a minute and I'll be back at full capacity."
)

# Free tier allows ~5 req/min per model, so a 429'd model should be left
# alone for a full minute before it's tried again.
_DEFAULT_COOLDOWN_SECONDS = 60.0
# Minimum cooldown even if the server says "retry in 10s" — the per-minute
# window means we shouldn't hammer a model any sooner than this.
_MIN_COOLDOWN_SECONDS = 30.0
# A model that 404s (removed/renamed server-side) is dead for the session.
_DEAD_MODEL_COOLDOWN = float("inf")

# Matches both Gemini's "Please retry in 20.8s" and Groq's "try again in 3s".
_RETRY_DELAY_RE = re.compile(r"(?:retry|try again) in ([\d.]+)s", re.IGNORECASE)


def _is_quota_error(exc: BaseException | None) -> bool:
    """True if ``exc`` (or anything in its cause chain) is a quota/429 error."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if getattr(exc, "status_code", None) == 429:
            return True
        body = getattr(exc, "body", None)
        if isinstance(body, dict):
            body = str(body)
        parts = [
            part
            for part in (
                body,
                getattr(exc, "message", None),
                getattr(exc, "msg", None),
            )
            if part
        ]
        text = " ".join(str(part) for part in parts) or str(exc)
        lowered = text.lower()
        if "RESOURCE_EXHAUSTED" in text:
            return True
        # Be precise about the word "quota" to avoid false positives.
        if "quota" in lowered and ("exceeded" in lowered or "limit" in lowered):
            return True
        exc = exc.__cause__
    return False


def _is_daily_quota_error(exc: BaseException | None) -> bool:
    """True if the quota error is a *daily* limit, not the per-minute one.

    The per-minute window resets in ~60s, so a 429'd model can come back — but
    a daily budget (quotaId ``GenerateRequestsPerDayPerProjectPerModel…``) is
    dead until tomorrow, so retrying it every minute just burns requests.
    """
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        body = getattr(exc, "body", None)
        if isinstance(body, dict):
            body = str(body)
        text = " ".join(
            str(part)
            for part in (body, getattr(exc, "message", None), getattr(exc, "msg", None))
            if part
        ).lower()
        if "perday" in text:
            return True
        exc = exc.__cause__
    return False


def _is_server_busy_error(exc: BaseException | None) -> bool:
    """True if the provider is transiently unavailable (503 / "high demand").

    Gemini free tier periodically answers 503 "Service Unavailable — high
    demand, try again later". That's neither a quota issue nor a dead model,
    but the model can't serve *right now* — the guard should rotate to the
    next model and let this one cool down briefly, exactly like a per-minute
    429. Without this, a 503 on a fallback model crashed the whole turn
    (seen live: 3.6-flash 429 -> rotated to 3.5-flash -> 503 -> turn died
    before the correction it was trying to store ever reached memory).
    """
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if getattr(exc, "status_code", None) == 503:
            return True
        body = getattr(exc, "body", None)
        if isinstance(body, dict):
            body = str(body)
        text = " ".join(
            str(part)
            for part in (body, getattr(exc, "message", None), getattr(exc, "msg", None))
            if part
        ).lower()
        if "unavailable" in text or "high demand" in text:
            return True
        exc = exc.__cause__
    return False


def _is_timeout_error(exc: BaseException | None) -> bool:
    """True if the request timed out (504 / DEADLINE_EXCEEDED).

    Gemini free tier periodically answers 504 "Deadline expired before
    operation could complete" when the model is overloaded. Like a 503,
    this is a transient server issue — the model isn't dead, it just
    can't serve *right now*. The guard should rotate and let it cool.
    """
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if getattr(exc, "status_code", None) == 504:
            return True
        body = getattr(exc, "body", None)
        if isinstance(body, dict):
            body = str(body)
        text = " ".join(
            str(part)
            for part in (body, getattr(exc, "message", None), getattr(exc, "msg", None))
            if part
        ).lower()
        if "deadline" in text or "timeout" in text:
            return True
        exc = exc.__cause__
    return False


def _is_thought_signature_error(exc: BaseException | None) -> bool:
    """True if Gemini rejected the request over a missing thought signature.

    Gemini 3 requires every function call replayed in conversation history to
    carry the ``thought_signature`` it was issued with; when one is missing the
    API returns a 400 with "Function call is missing a thought_signature ..."
    in the body. These errors are bound to the current turn's history, not a
    model fault — the guard treats them as "try the next model" rather than
    letting the turn crash.
    """
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        body = getattr(exc, "body", None)
        if isinstance(body, dict):
            body = str(body)
        text = " ".join(
            str(part)
            for part in (body, getattr(exc, "message", None), getattr(exc, "msg", None))
            if part
        )
        if "thought_signature" in text:
            return True
        exc = exc.__cause__
    return False


def _is_context_overflow_error(exc: BaseException | None) -> bool:
    """True if the provider rejected the prompt as too long for the model.

    A context overflow is a property of *this conversation*, not of the
    model: a healthy engine that simply serves a smaller window would be
    parked for a whole minute if this were treated as a normal failure, and
    the same history would overflow it again on the retry. Rotating without
    parking lets a bigger-window model finish the turn, which is exactly what
    the user needs when a long conversation hits the ceiling.
    """
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        body = getattr(exc, "body", None)
        if isinstance(body, dict):
            body = str(body)
        text = " ".join(
            str(part)
            for part in (body, getattr(exc, "message", None), getattr(exc, "msg", None))
            if part
        ) or str(exc)
        if looks_like_context_overflow(text):
            return True
        exc = exc.__cause__
    return False


def _is_dead_model_error(exc: BaseException | None) -> bool:
    """True if the model itself is gone (404 — removed/renamed server-side)."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if getattr(exc, "status_code", None) == 404:
            return True
        body = getattr(exc, "body", None)
        if isinstance(body, dict):
            body = str(body)
        text = " ".join(
            str(part)
            for part in (body, getattr(exc, "message", None), getattr(exc, "msg", None))
            if part
        ).lower()
        if "not found" in text or "404" in text:
            return True
        exc = exc.__cause__
    return False


def _cooldown_for_error(exc: BaseException | None) -> float:
    """Seconds to skip a model after a failure (dead models never return).

    Returns an infinite cooldown for models that are gone (404) *or* that
    exhausted their daily free-tier budget — both are dead for the session.
    """
    if _is_dead_model_error(exc) or _is_daily_quota_error(exc):
        return _DEAD_MODEL_COOLDOWN
    # Honour the server's suggested retry delay (e.g. "retry in 10s"), but
    # never sooner than the per-minute window floor.
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        body = getattr(exc, "body", None)
        if isinstance(body, dict):
            body = str(body)
        text = " ".join(
            str(part)
            for part in (body, getattr(exc, "message", None), getattr(exc, "msg", None))
            if part
        )
        match = _RETRY_DELAY_RE.search(text)
        if match:
            try:
                return max(float(match.group(1)), _MIN_COOLDOWN_SECONDS)
            except ValueError:
                pass
        exc = exc.__cause__
    return _DEFAULT_COOLDOWN_SECONDS


class _ThinkingGoogleLLM(google.LLM):
    """``google.LLM`` with Gemini-3 thinking, optionally capturing the reasoning.

    The plugin's own ``thinking_config`` path rebuilds the config into a bare
    ``{"thinking_level": ...}`` dict, which drops ``include_thoughts`` — so
    thinking (and, when asked, thought capture) is injected per-request via
    ``extra_kwargs`` instead. The plugin drops thought parts in
    ``google.LLMStream._parse_part`` (so they can never be spoken or pollute
    the conversation context); when a callback is set, ``chat()`` wraps that
    method on the returned stream instance to peek at the reasoning first and
    hand it to the callback — the only way it escapes, straight to the HUD's
    reasoning panel.
    """

    def __init__(
        self,
        *,
        thinking_level: str,
        on_thought: Callable[[str], None] | None = None,
        **kwargs: Any,
    ) -> None:
        self._thinking_level = thinking_level
        self._on_thought = on_thought
        super().__init__(**kwargs)

    def chat(
        self,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        extra = dict(kwargs.get("extra_kwargs") or {})
        cfg: dict[str, Any] = {"thinking_level": self._thinking_level}
        if self._on_thought is not None:
            cfg["include_thoughts"] = True
        extra["thinking_config"] = cfg
        kwargs["extra_kwargs"] = extra
        stream = super().chat(*args, **kwargs)
        if self._on_thought is not None:
            # Install the capture wrapper as an *instance* attribute: plain
            # functions on instances aren't descriptors, so the plugin's
            # ``self._parse_part(request_id, part)`` call lands on our
            # ``(id, part)`` signature without an extra self bind.
            stream._parse_part = _thought_capture(
                self._on_thought, stream._parse_part
            )
        return stream


def _thought_capture(
    on_thought: Callable[[str], None],
    delegate: Callable[..., Any],
) -> Callable[..., Any]:
    """Wrap an LLMStream._parse_part: capture thought text, then drop it."""

    def _wrapped(id: str, part: Any) -> Any:
        if getattr(part, "thought", False) and part.text:
            try:
                on_thought(part.text)
            except Exception:
                pass
        return delegate(id, part)

    return _wrapped


class _QuotaGuardStream:
    """Async-iterator + context manager wrapping an LLM stream.

    The default voice pipeline consumes LLM streams via ``async with ... as
    stream`` followed by ``async for chunk in stream`` (plus optional
    ``usage``/``label`` reads), so this wrapper implements both protocols and
    delegates the rest to the wrapped stream.

    On a quota/429 failure *before any audio was produced*, it asks the owner
    to rotate to the next model and transparently continues the same turn on
    that model. Only when every model is exhausted does it yield a single
    spoken fallback message instead of raising.
    """

    def __init__(
        self,
        inner: lk_llm.LLMStream,
        owner: "QuotaGuardLLM",
        chat_params: dict[str, Any],
    ) -> None:
        self._current = inner
        self._entered: list[lk_llm.LLMStream] = [inner]
        self._owner = owner
        self._chat_params = chat_params
        self._started = False
        self._fallback_sent = False

    def __aiter__(self) -> "_QuotaGuardStream":
        return self

    async def __anext__(self) -> lk_llm.ChatChunk:
        if self._fallback_sent:
            raise StopAsyncIteration
        try:
            chunk = await self._current.__anext__()
        except StopAsyncIteration:
            raise
        except Exception as exc:
            if not (
                _is_quota_error(exc)
                or _is_thought_signature_error(exc)
                or _is_server_busy_error(exc)
                or _is_timeout_error(exc)
                or _is_context_overflow_error(exc)
            ):
                raise
            if self._started:
                # Mid-stream failure — part of the reply already played;
                # don't restart the turn (or tack an apology) on top of it.
                raise
            # Try each remaining model in turn.
            while True:
                if _is_thought_signature_error(exc) or _is_context_overflow_error(exc):
                    # The engine couldn't serve THIS turn's context (Gemini 3
                    # requires every replayed function call to carry its thought
                    # signature; a smaller-window model rejects a long history).
                    # That's a property of this turn's context, not a fault of the
                    # model — move on without parking it.
                    if _is_context_overflow_error(exc):
                        logger.warning(
                            "Model %s rejected the prompt as too long — trying a "
                            "larger-window model",
                            self._owner.model,
                        )
                    next_llm = self._owner._next_available()
                else:
                    next_llm = self._owner._pick_available(exc)
                if next_llm is None:
                    logger.warning(
                        "All Gemini models cooling down — speaking fallback reply"
                    )
                    self._fallback_sent = True
                    return lk_llm.ChatChunk(
                        id=uuid.uuid4().hex[:12],
                        delta=lk_llm.ChoiceDelta(
                            role="assistant", content=self._owner._fallback_text
                        ),
                    )
                try:
                    new_stream = next_llm.chat(**self._chat_params)
                    await new_stream.__aenter__()
                except Exception as switch_exc:
                    # The switch itself failed (e.g. dead model) — mark it
                    # unavailable and move on to the next.
                    logger.warning(
                        "Model %s failed while switching: %s",
                        next_llm.model,
                        switch_exc,
                    )
                    self._owner._mark_current_unavailable(switch_exc)
                    continue
                logger.warning(
                    "Gemini model unavailable (quota/busy) — continuing turn on %s",
                    next_llm.model,
                )
                self._entered.append(new_stream)
                self._current = new_stream
                return await self.__anext__()
        self._started = True
        # Reply guard: strip tool-call artifacts (tags / backticks /
        # paren-calls) from the spoken text before it reaches TTS, so a
        # leaked function name like "get_time" can never be spoken aloud.
        try:
            if chunk.delta.content and not chunk.delta.tool_calls:
                chunk.delta.content = sanitize_spoken_text(chunk.delta.content)
        except Exception:
            pass
        return chunk

    async def __aenter__(self) -> "_QuotaGuardStream":
        await self._current.__aenter__()
        return self

    async def __aexit__(self, *args: Any) -> None:
        for stream in reversed(self._entered):
            await stream.__aexit__(*args)

    # -- delegate a few attributes the pipeline may touch -----------------

    @property
    def usage(self) -> Any:
        return getattr(self._current, "usage", None)

    @property
    def label(self) -> str:
        return getattr(self._current, "label", "")


class QuotaGuardLLM(google.LLM):
    """``google.LLM`` that auto-rotates models when the per-minute quota is hit.

    Supports **mixed-provider chains** -- Google Gemini models plus
    OpenAI-compatible providers (Groq, DeepSeek, etc.) in the same
    rotation.  Non-Google engines are passed via ``extra_engines``;
    the primary and ``fallback_models`` remain Gemini.

    Usage::

        llm = QuotaGuardLLM(
            model=cfg.gemini_model,
            api_key=cfg.gemini_api_key,
            fallback_models=cfg.gemini_fallback_models,
            extra_engines=[groq_engine],   # optional cross-provider fallback
        )

    ``fallback_models`` is an ordered chain tried in turn when the current
    model reports quota exhaustion. Rotation is **cyclic**: a model that 429s
    is parked for ~60s (the free-tier per-minute window) and then becomes
    eligible again, so a long conversation keeps cycling through the chain
    instead of permanently losing models. Models that return HTTP 404
    (removed/renamed server-side) are parked for the whole session.
    ``model`` reflects whichever model is currently active.
    """

    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        fallback_models: Sequence[str] = (),
        extra_engines: Sequence[lk_llm.LLM] = (),
        fallback_text: str = QUOTA_FALLBACK_TEXT,
        thinking_level: str | None = None,
        on_thought: Callable[[str], None] | None = None,
        **kwargs: Any,
    ) -> None:
        self._fallback_text = fallback_text
        self._gemini_api_key = api_key
        super().__init__(model=model, api_key=api_key, **kwargs)

        def _engine(m: str) -> google.LLM:
            # Internal scratchpad (Phase 4): enable Gemini's silent reasoning,
            # but ONLY for Gemini 3 models — the plugin raises ValueError for
            # ``thinking_level`` on earlier models (e.g. ``gemini-flash-latest``),
            # which would break a rotated turn. Gemini 2.5-class models think
            # by default anyway. ``on_thought`` (the HUD reasoning panel) adds
            # include_thoughts + a capture hook on those same engines.
            if thinking_level and "gemini-3" in m.lower():
                return _ThinkingGoogleLLM(
                    model=m,
                    api_key=api_key,
                    thinking_level=thinking_level,
                    on_thought=on_thought,
                    **kwargs,
                )
            return google.LLM(model=m, api_key=api_key, **kwargs)

        self._llms: list[lk_llm.LLM] = [_engine(model)]
        for extra in fallback_models:
            if extra and extra != model:
                self._llms.append(_engine(extra))
        # Cross-provider fallback engines (e.g. Groq Llama).  Appended
        # after all Gemini models so they're only tried when every Gemini
        # model is cooling down.
        for engine in extra_engines:
            if engine is not None:
                self._llms.append(engine)
        if thinking_level:
            _thinking_enabled = [
                e.model for e in self._llms if "gemini-3" in e.model.lower()
            ]
            logger.info(
                "Internal scratchpad ON (thinking_level=%s%s) for: %s",
                thinking_level,
                ", reasoning capture ON" if on_thought else "",
                ", ".join(_thinking_enabled) or "(none — no Gemini 3 models)",
            )
        # Gemini 3 requires every function call replayed in a conversation to
        # carry the "thought signature" the calling model attached to it. Each
        # google.LLM keeps its OWN signature store, so a model that takes over
        # a turn mid-conversation would have an empty store and Google would
        # reject the replayed history with "missing thought_signature" (the
        # exact 400 from the 2026-08-13 session). Share one store across all
        # *Google* engines so a signature captured on any model is available to
        # whichever model continues the turn.  Non-Google engines (Groq etc.)
        # don't use thought signatures — skip them.
        _shared_thought_signatures: dict[str, bytes] = {}
        for engine in self._llms:
            if isinstance(engine, google.LLM):
                engine._thought_signatures = _shared_thought_signatures

        self._model_index = 0
        # Per-model cooldowns (time.monotonic timestamps). A model is
        # eligible again once the clock passes its timestamp.
        self._cooldown_until: list[float] = [0.0] * len(self._llms)
        logger.info(
            "QuotaGuardLLM active — model chain: %s",
            " -> ".join(llm.model for llm in self._llms),
        )

    @property
    def model(self) -> str:
        """Current active model (rotates as quotas are exhausted)."""
        return self._llms[self._model_index].model

    @property
    def model_chain(self) -> tuple[str, ...]:
        """Every model in the rotation chain, in order."""
        return tuple(llm.model for llm in self._llms)

    def probe_availability(self) -> dict[str, str]:
        """Check every Gemini engine against the account's model list.

        ``models.list`` is a metadata call — it burns NO generation quota — so
        this can run at every boot. A model renamed/removed server-side (the
        gemini-2.5-flash → 404 case) is otherwise only discovered when a turn
        rotates onto it mid-conversation; the probe finds it up front and
        parks it dead for the session (the same cooldown a live 404 gets), so
        the chain never wastes a slot on it.

        Only Google engines are probed: cross-provider engines (Groq /
        OpenRouter) ride on OpenAI-compatible clients this guard doesn't own,
        and are left to runtime rotation.

        Returns ``{model: 'ok' | 'missing' | 'error'}``. An outright failure
        of the list call itself (offline, API hiccup) logs a warning and
        returns an empty dict — probing is best-effort and must never take
        the agent down.
        """
        results: dict[str, str] = {}
        if not self._gemini_api_key:
            return results
        try:
            from google import genai

            client = genai.Client(api_key=self._gemini_api_key)
            available = {
                m.name.removeprefix("models/") for m in client.models.list()
            }
        except Exception as exc:
            logger.warning(
                "Boot probe skipped — models.list unavailable: %s", exc
            )
            return results
        for idx, engine in enumerate(self._llms):
            if not isinstance(engine, google.LLM):
                continue  # cross-provider engine — runtime rotation handles it
            name = engine.model
            if name in available:
                results[name] = "ok"
                continue
            # Not in the account's model list — park it dead for the session,
            # exactly like a live 404 would. (Verified: even aliases like
            # ``gemini-flash-latest`` DO appear in models.list, so a miss is a
            # real removal/rename, not an alias.)
            results[name] = "missing"
            self._cooldown_until[idx] = float("inf")
            logger.warning(
                "Boot probe: model %s is NOT in your account's model list — "
                "parked for this session (likely renamed/removed server-side)",
                name,
            )
        ok = sum(1 for v in results.values() if v == "ok")
        bad = [k for k, v in results.items() if v != "ok"]
        logger.info(
            "Boot probe: %d/%d Gemini models verified; parked: %s",
            ok,
            len(results),
            ", ".join(bad) if bad else "none",
        )
        return results

    def _mark_current_unavailable(self, exc: BaseException | None) -> None:
        """Park the current model until its cooldown expires (or forever if dead).

        Monotonic: the cooldown only ever extends — a model already parked
        with an infinite cooldown (dead, 404) is never downgraded back to a
        finite one, even if a later re-park passes a quota error.
        """
        delay = _cooldown_for_error(exc)
        self._cooldown_until[self._model_index] = max(
            self._cooldown_until[self._model_index], time.monotonic() + delay
        )
        if delay == _DEAD_MODEL_COOLDOWN:
            model = self._llms[self._model_index].model
            if _is_dead_model_error(exc):
                logger.warning(
                    "Model %s no longer exists (404) — skipping for this session",
                    model,
                )
            elif _is_daily_quota_error(exc):
                logger.warning(
                    "Model %s hit its daily free-tier budget — skipping for the rest of the day",
                    model,
                )

    def _next_available(self) -> lk_llm.LLM | None:
        """Next eligible model, without parking the current one.

        Used when the current model failed for a reason specific to this turn
        (e.g. a Gemini 3 thought-signature rejection) rather than a quota or
        health issue — the model itself is fine for the next turn, so it is
        not given a cooldown.
        """
        now = time.monotonic()
        n = len(self._llms)
        for offset in range(1, n + 1):
            idx = (self._model_index + offset) % n
            if self._cooldown_until[idx] <= now:
                self._model_index = idx
                return self._llms[idx]
        return None

    def _pick_available(self, exc: BaseException | None = None) -> lk_llm.LLM | None:
        """Park the current model (if ``exc`` given), then return the next one.

        Scans the chain cyclically starting at the current index, skipping
        models still in cooldown. When ``exc`` is given the current model was
        just parked, so the scan naturally moves to the next eligible one;
        on a fresh turn it simply returns the current model when healthy and
        wraps back to earlier models as their windows reset. Returns ``None``
        when every model is currently cooling down.
        """
        if exc is not None:
            self._mark_current_unavailable(exc)
        now = time.monotonic()
        n = len(self._llms)
        for offset in range(n):
            idx = (self._model_index + offset) % n
            if self._cooldown_until[idx] <= now:
                self._model_index = idx
                return self._llms[idx]
        return None

    def chat(
        self,
        *,
        chat_ctx: lk_llm.ChatContext,
        tools: list[lk_llm.Tool] | None = None,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
        **kwargs: Any,
    ) -> Any:
        chat_params: dict[str, Any] = {
            "chat_ctx": chat_ctx,
            "tools": tools,
            "conn_options": conn_options,
            **kwargs,
        }
        # Prefer a model that isn't cooling down for a fresh turn — so the
        # conversation naturally cycles back to earlier models once their
        # per-minute windows reset, instead of sitting on a parked model.
        start = self._pick_available()
        if start is None:
            # Everything is cooling — try the current one anyway; if it 429s
            # again the stream will speak the fallback.
            start = self._llms[self._model_index]
        stream = start.chat(**chat_params)
        return _QuotaGuardStream(stream, self, chat_params)

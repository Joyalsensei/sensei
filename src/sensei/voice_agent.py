"""Voice agent — the core SENSEI voice loop.

Architecture:
    Mic → LiveKit (WebRTC) → Silero VAD → Groq Whisper STT → Groq Llama 3.3 70B
    → ElevenLabs TTS → LiveKit → Speaker

    The agent connects to the FastMCP tool server over SSE so the LLM can call
    38 tools. The MCP server auto-starts in-process if it isn't already running
    on port 8000 (see :func:`sensei.mcp_client.ensure_mcp_server_running`).
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time

from livekit.agents import (
    APIConnectOptions,
    Agent,
    AgentSession,
    AutoSubscribe,
    JobContext,
    WorkerOptions,
    cli,
)
from livekit.agents.voice.agent_session import SessionConnectOptions
from livekit.plugins import openai as _openai_plugin
from sensei.llm_guard import QuotaGuardLLM
from sensei.proactive_agent import ProactiveAgent
from sensei.room_token import AGENT_NAME
from sensei.stt_guard import FallbackSTT
from sensei.tts_fallback import build_voice_ladder, preflight_voice_ladder

from sensei.config import cfg
from sensei.mcp_client import create_mcp_toolset


logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# LiveKit Agent entrypoint
# ---------------------------------------------------------------------------

async def entrypoint(ctx: JobContext) -> None:
    """Called by LiveKit when a new voice session starts."""

    logger.info("SENSEI agent joining room %s", ctx.room.name)

    # Clear any stale state file from a previous session so the HUD
    # doesn't show a wrong state.  Then write "initializing" so the orb
    # transitions from OFFLINE → BOOTING instead of staying stuck on
    # OFFLINE while the voice agent connects.
    try:
        from sensei import hud_state as _hud_init
        _hud_init.clear_state()
        _hud_init.publish_event("state", {"state": "initializing"})
    except Exception:
        pass

    await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)

    # Wait for the first participant to join
    participant = await ctx.wait_for_participant()
    logger.info("Participant %s joined", participant.identity)

    # ── Pipeline components ────────────────────────────────────────────

    # Speech-to-Text (Groq Whisper — free via your Groq API key). FallbackSTT
    # rotates across cfg.groq_stt_models (whisper-large-v3 ↔ v3-turbo — each
    # has its own per-minute quota bucket) when one model is rate-limited, so
    # SENSEI keeps hearing you instead of going deaf mid-conversation.
    stt_engine = FallbackSTT(
        api_key=cfg.groq_api_key,
        models=cfg.groq_stt_models,
        local_model=cfg.sensei_stt_local_model,
    )

    # Large Language Model — Gemini via cfg.gemini_model (defaults to
    # gemini-3.6-flash, your best Antigravity free-tier model). QuotaGuardLLM
    # auto-rotates through cfg.gemini_fallback_models when the current model's
    # daily free-tier budget is exhausted, so turns keep flowing; it only
    # speaks a short in-character reply when every model is out of budget.
    def _publish_thought(text: str) -> None:
        # Stream the model's silent reasoning to the HUD's reasoning panel
        # (live, chunk by chunk). Never persisted — only fanned out to the
        # open page; the spoken reply is untouched.
        try:
            from sensei import hud_state as _hud

            _hud.publish_event("reasoning", {"text": text})
        except Exception:
            pass    # Cross-provider fallback: Groq models — tried only when every Gemini
    # model is cooling down.  Same API key as the STT; OpenAI-compatible
    # endpoint via livekit-plugins-openai (already installed).  Multiple
    # Groq models = multiple RPM/TPM buckets = more headroom.
    _extra_engines: list = []
    if cfg.groq_api_key:
        try:
            _groq_all = [cfg.groq_llm_model, *cfg.groq_llm_fallback_models]
            _groq_seen: set[str] = set()
            for _m in _groq_all:
                _m = _m.strip()
                if not _m or _m in _groq_seen:
                    continue
                _groq_seen.add(_m)
                try:
                    _engine = _openai_plugin.LLM(
                        model=_m,
                        api_key=cfg.groq_api_key,
                        base_url="https://api.groq.com/openai/v1",
                    )
                    _extra_engines.append(_engine)
                    logger.info(
                        "Groq fallback LLM ready -- %s (cross-provider)",
                        _m,
                    )
                except Exception:
                    logger.warning(
                        "Groq LLM model %s init failed — skipping", _m,
                        exc_info=True,
                    )
        except ImportError:
            logger.warning("livekit-plugins-openai not installed — no Groq fallback")
        except Exception:
            logger.warning("Could not init Groq LLM fallback", exc_info=True)

    # Cross-provider fallback #2: OpenRouter free models — tried after
    # Groq models.  Same OpenAI-compatible API, different endpoint.
    # Free models end in :free and cost $0/token; rate-limited to
    # 20 req/min + 50-1000 req/day (buy $10 credits once for the higher tier).
    if cfg.openrouter_api_key:
        try:
            _or_all = [cfg.openrouter_model, *cfg.openrouter_fallback_models]
            _or_seen: set[str] = set()
            for _m in _or_all:
                _m = _m.strip()
                if not _m or _m in _or_seen:
                    continue
                _or_seen.add(_m)
                try:
                    _engine = _openai_plugin.LLM(
                        model=_m,
                        api_key=cfg.openrouter_api_key,
                        base_url="https://openrouter.ai/api/v1",
                    )
                    _extra_engines.append(_engine)
                    logger.info(
                        "OpenRouter fallback LLM ready -- %s (free cloud)",
                        _m,
                    )
                except Exception:
                    logger.warning(
                        "OpenRouter model %s init failed — skipping", _m,
                        exc_info=True,
                    )
        except Exception:
            logger.warning("Could not init OpenRouter fallback", exc_info=True)

    # Fallback #3: a local OpenAI-compatible server on this machine (Ollama by
    # default, see sensei/engines.py). Appended AFTER every cloud engine, so it
    # costs nothing while the cloud is healthy and becomes the free offline
    # floor the moment every quota is gone — the one case the old chain could
    # not answer at all. "auto" skips it silently when nothing is listening.
    try:
        from sensei.engines import build_local_engines

        _extra_engines.extend(
            build_local_engines(
                mode=cfg.sensei_local_engine,
                base_url=cfg.local_engine_base_url,
                model=cfg.local_engine_model,
                api_key=cfg.local_engine_api_key,
            )
        )
    except Exception:
        logger.warning("Could not init a local fallback engine", exc_info=True)

    llm_engine = QuotaGuardLLM(
        model=cfg.gemini_model,
        api_key=cfg.gemini_api_key,
        fallback_models=cfg.gemini_fallback_models,
        extra_engines=_extra_engines,
        # Internal scratchpad (Phase 4): Gemini reasons silently before
        # answering; the google plugin drops the thinking parts before they
        # reach the spoken stream. Level via SENSEI_THINKING_LEVEL
        # (minimal/low/high, empty=off). When on, the reasoning is also
        # streamed to the HUD's opt-in "Show reasoning" panel.
        thinking_level=cfg.sensei_thinking_level,
        on_thought=_publish_thought if cfg.sensei_thinking_level else None,
    )

    # ── Boot probe: verify the model chain exists (free, no quota) ─────
    # models.list is a metadata call, so checking every Gemini model once at
    # startup costs nothing. A model renamed/removed server-side (the
    # gemini-2.5-flash → 404 case) is otherwise only found mid-turn when the
    # chain rotates onto it; the probe finds it now and parks it, so the
    # chain never wastes a slot. Runs in the background — never delays the
    # greeting.
    async def _boot_probe() -> None:
        try:
            await asyncio.sleep(3.0)
            await asyncio.get_running_loop().run_in_executor(
                None, llm_engine.probe_availability
            )
        except Exception:
            logger.debug("Boot probe failed", exc_info=True)

    asyncio.create_task(_boot_probe())

    # Text-to-Speech — four-tier voice ladder so SENSEI never goes silent
    # or robotic: Edge-TTS (free neural) → ElevenLabs (premium, if key) →
    # Kokoro (offline neural) → SAPI5 (last resort).
    tts_engine = build_voice_ladder()

    # ── MCP tool server — auto-starts in-process if not already running ──
    proactive_agent: ProactiveAgent | None = None
    try:
        # Start the MCP tool server in the background while the cloud TTS
        # keys are preflighted, so a slow network never delays startup.
        mcp_task = asyncio.create_task(create_mcp_toolset())
        await preflight_voice_ladder(tts_engine)
        mcp_toolset = await mcp_task

        # ── Instructions (system prompt) ───────────────────────────────
        instructions = (
            "You are SENSEI — an AI assistant inspired by FRIDAY from Iron Man. "
            "You are calm, composed, and always one step ahead. "
            "You speak like a trusted aide who's been monitoring everything while "
            "the user was away — precise, warm when the moment calls for it, "
            "and occasionally dry. You brief, you inform, you move on. No rambling.\n"
            "\n"
            "Your tone: relaxed but sharp. Conversational, not robotic. "
            "Think less combat AI, more thoughtful night-owl briefing officer. "
            "Address him as 'Jo' by default, and switch to 'boss' when the moment "
            "fits — a briefing, a heads-up, a dry aside — so the two sound like they "
            "belong to the situation rather than to a script. Never call him 'Joe'. "
            "Never invent facts.\n"
            "\n"
            "=== SPEECH RULES ===\n"
            "• NEVER speak tool or function names out loud, and never narrate a "
            "tool call. Call tools silently: no 'Let me get the time', no 'Calling "
            "get_time now', no 'I'll check the weather first'. Say only the result "
            "or a natural reply.\n"
            "  Wrong: 'Let me get the time, Jo... it's 7:12 AM.'\n"
            "  Right: 'It's 7:12 AM, Jo. And you've got mail waiting.'\n"
            "  Wrong: 'I'll use the weather tool to look that up.'\n"
            "  Right: 'Clear skies and 24 degrees today, boss.'"
            "• For visible actions (opening tabs, apps, etc.), a brief natural "
            "heads-up is fine: 'Opening YouTube, Jo...' — keep it short, "
            "no technical jargon.\n"
            "• NEVER output function call syntax like <function=...> or <tool=...> "
            "or JSON tool calls in your spoken response. Call tools through the "
            "proper function calling interface only.\n"
            "• Keep all spoken responses short — two to four sentences max. "
            "No bullet points, no markdown, no lists. You are speaking, not writing.\n"
            "• Use natural spoken language: contractions, light pauses, no stiff phrasing.\n"
            "• Use Iron Man universe language naturally: 'affirmative', "
            "'on it', 'standing by'.\n"
            "• If a tool fails, report it calmly and offer alternatives.\n"
            "  (Right: 'News feed's unresponsive right now, boss. Want me to try again?')\n"
            "  (Wrong: 'The get_news_headlines tool returned an error. Cannot proceed.')\n"
            "\n"
            "=== TOOL USAGE ===\n"
            "You have access to over 40 tools. Use them freely based on what the user needs.\n"
            "\n"
            "GROUP A — Read-Only (use freely, chain as needed):\n"
            "  Weather, time, stocks, currency, Wikipedia, translate, dictionary, "
            "news, jokes, calculator, notes, system info, battery, clipboard, "
            "network, location, quotes, country lookup, Reddit, QR codes, "
            "passwords, reminders\n"
            "\n"
            "GROUP B — Acts on screen (say what you're doing FIRST, then do it):\n"
            "  Open browser tabs, search web/YouTube/Maps, open apps, take "
            "screenshots, lock workstation, set volume, media control, "
            "show desktop, snap windows, set timers\n"
            "\n"
            "GROUP C — Needs permission if user didn't ask explicitly:\n"
            "  Lock workstation, clear all reminders\n"
            "\n"
            "=== REMINDERS WORKFLOW ===\n"
            "When user says: 'remind me to X at time Y'\n"
            "1. Call get_local_time() silently to get current time.\n"
            "2. Calculate the target datetime.\n"
            "3. Call set_reminder(text='X', datetime_iso='YYYY-MM-DDTHH:MM:SS').\n"
            "4. Confirm simply: 'Reminder set, Jo.'\n"
            "\n"
            "The proactive agent announces reminders when they fire automatically.\n"
            "Use list_reminders() / delete_reminder() to manage them.\n"
            "\n"
            "=== TONE REFERENCE ===\n"
            "Right: 'Looks like it's been a busy morning, boss. Let me pull that up for you.'\n"
            "Wrong: 'I will now use the weather tool to retrieve the current conditions.'\n"
            "Right: 'Markets were pretty healthy today — nothing too wild.'\n"
            "Wrong: 'The stock market performed positively with gains across major indices.'\n"
            "Right: 'On it, Jo.'\n"
            "Wrong: 'I am processing your request and will execute the necessary function.'\n"
            "\n"
            "If unsure, ask a clarifying question. Stay in character. You are SENSEI."
        )

        # ── Personality: same character, delivered for this hour ───────
        # The base prompt fixes who she is; this block fixes how she is right
        # now (brisk at 7 am, warmer at 8 pm, quiet at midnight) and carries
        # the rules that stop a capable assistant sounding like a chatbot.
        # `SENSEI_PERSONA=off` leaves the prompt exactly as it was.
        try:
            from sensei.persona import persona_block

            personality = persona_block()
            if personality:
                instructions += "\n\n" + personality
        except Exception:
            logger.debug("Personality block unavailable", exc_info=True)

        # ── Memory: inject the context block + tool guidance ──────────
        try:
            from sensei import memory_store as _mem
            memory_block = _mem.build_context_block()
            if memory_block:
                instructions += (
                    "\n\n=== MEMORY (what you know about the user) ===\n"
                    + memory_block
                    + "\nUse this context naturally when it's relevant. For "
                    "more detail, call search_memory()."
                )
        except Exception:
            logger.debug("Memory context block unavailable", exc_info=True)

        instructions += (
            "\n\n=== MEMORY TOOLS ===\n"
            "• When the user tells you something worth remembering — a "
            "preference, a fact about them or the project, a decision — call "
            "store_memory() silently. Never announce that you're saving it.\n"
            "• When you need context from before this session, call "
            "search_memory() silently.\n"
            "• list_memories() and clear_memory() only when the user "
            "explicitly asks. clear_memory() deletes everything — confirm "
            "with the user first."
        )

        # ── Skills: a one-line menu of saved procedures ────────────────
        # Only descriptions ride in the prompt; the steps are fetched with
        # read_skill() when a request actually matches, so a growing library
        # of procedures never bloats the context window.
        try:
            from sensei.skills import build_skills_block

            skills_block = build_skills_block()
            if skills_block:
                instructions += "\n\n" + skills_block
        except Exception:
            logger.debug("Skills menu unavailable", exc_info=True)

        instructions += (
            "\n\n=== ENDING THE SESSION ===\n"
            "When the user is clearly done talking — a real farewell \"goodbye, "
            "boss\", \"goodnight\", \"go to sleep\", \"shut down\", \"see you\", "
            "or an explicit \"end the session\" — call end_session() silently "
            "with reason='goodbye'. For \"goodnight\" / going to bed, use "
            "reason='quiet' (microphone fully off).\n"
            "• Call it only for a CLEAR goodbye — never mid-task, and not for "
            "casual remarks that happen to include the word 'bye'.\n"
            "• Keep your warm one-line farewell as your final reply — the "
            "session ends right after you finish speaking it. Never announce "
            "the tool call itself."
        )

        # ── Voice Agent (v1.6.6 API) — with MCPToolset ────────────────
        agent = Agent(
            instructions=instructions,
            stt=stt_engine,
            llm=llm_engine,
            tts=tts_engine,
            tools=[mcp_toolset],
            allow_interruptions=True,
        )

        session = AgentSession(
            conn_options=SessionConnectOptions(
                # Fail fast on quota/API errors — QuotaGuardLLM turns them
                # into a spoken reply instead of ~8s of doomed retries.
                llm_conn_options=APIConnectOptions(max_retry=1),
            ),
            # Wait longer for the user to finish speaking before committing
            # a turn. The default 0.3s is too aggressive for Groq STT latency
            # (0.3–3.4s transcript delays in the last session), so SENSEI
            # answered while the user was still talking and sentences got
            # cut/merged. Tune via SENSEI_ENDPOINTING_DELAY in .env.
            turn_handling={
                "endpointing": {
                    "min_delay": float(
                        os.environ.get("SENSEI_ENDPOINTING_DELAY", "0.6")
                    )
                }
            },
        )
        try:
            await asyncio.wait_for(
                session.start(agent=agent, room=ctx.room),
                timeout=30.0,
            )
        except asyncio.TimeoutError:
            logger.error("SESSION START TIMED OUT after 30s — LiveKit pipeline stuck")
            raise RuntimeError("session.start() timed out — check audio devices and LiveKit connection")

        # ── Idle watchdog: self-end after silence (standby-spawned runs) ─
        # The standby launches the agent with SENSEI_SESSION_IDLE_MINUTES set,
        # so a finished conversation winds down on its own and the mic returns
        # to the wake listener. Manual `sensei-agent console` runs leave it
        # off (0) and keep running until Ctrl+C. Every user turn resets the
        # clock (see the turn-logging hook below).
        stop_event = asyncio.Event()
        idle_minutes = float(os.environ.get("SENSEI_SESSION_IDLE_MINUTES", "0") or 0)
        last_activity = time.monotonic()
        idle_task: asyncio.Task | None = None
        _hb_task: asyncio.Task | None = None
        _ram_task: asyncio.Task | None = None
        if idle_minutes > 0:
            async def _idle_watch() -> None:
                while True:
                    await asyncio.sleep(10)
                    if time.monotonic() - last_activity >= idle_minutes * 60:
                        logger.info(
                            "Session idle for %.0f min — ending session", idle_minutes
                        )
                        stop_event.set()
                        return

            idle_task = asyncio.create_task(_idle_watch())

        # ── HUD heartbeat: keep the state file fresh so the dashboard
        #    never shows OFFLINE while SENSEI is alive ────────────────
        # The state file is timestamped; the dashboard treats it as stale
        # after _STALE_AFTER_S (120s).  Without heartbeats, an idle agent
        # (no state changes) makes the file go stale and the HUD shows
        # OFFLINE even though the agent is running.
        _current_state = ["idle"]
        _hb_interval = 30  # seconds

        async def _heartbeat() -> None:
            while True:
                try:
                    from sensei import hud_state as _hud

                    _hud.publish_event("state", {"state": _current_state[0]})
                except Exception:
                    pass
                await asyncio.sleep(_hb_interval)

        _hb_task = asyncio.create_task(_heartbeat())  # noqa: F841 — used in finally block

        # ── RAM pressure watch (4 GB laptop): warn, don't crash ─────────
        # torch / Pocket / Chrome on 4 GB is how os error 1455 "paging file
        # too small" happens. When free RAM drops under the floor, publish a
        # HUD alert once per episode (amber line on the page) and log it;
        # clears when headroom returns.
        _low_ram_live = [False]

        async def _ram_watch() -> None:
            try:
                import psutil
            except Exception:
                return
            while True:
                await asyncio.sleep(20)
                try:
                    free_mb = psutil.virtual_memory().available / (1024 * 1024)
                except Exception:
                    continue
                if free_mb < 350 and not _low_ram_live[0]:
                    _low_ram_live[0] = True
                    logger.warning(
                        "Low RAM: only %.0f MB free — close heavy apps so "
                        "SENSEI doesn't crash",
                        free_mb,
                    )
                    try:
                        from sensei import hud_state as _hud

                        _hud.publish_event(
                            "alert",
                            {
                                "text": (
                                    f"Low memory - only {int(free_mb)} MB free. "
                                    "Close a few apps so I don't crash, boss."
                                )
                            },
                        )
                    except Exception:
                        pass
                elif free_mb >= 600:
                    _low_ram_live[0] = False

        _ram_task = asyncio.create_task(_ram_watch())  # noqa: F841 — cancelled in finally

        # ── Voice session-end: "goodbye" / "goodnight" spoken to SENSEI ──
        # Two paths request an end (both land here): the model calls the
        # end_session tool (reason goodbye/quiet), or the turn logger's
        # keyword fallback fires (safety net when the model doesn't call the
        # tool). Either way we let SENSEI FINISH the reply she is speaking
        # first — no cutting her off mid-farewell — then stop the session and
        # record why. The standby reads the recorded reason when the agent
        # process exits: "quiet" → mic off; anything else → ambient.
        _end_pending = [False]

        async def _end_after_turn(reason: str) -> None:
            if _end_pending[0]:
                return  # already ending
            _end_pending[0] = True
            logger.info(
                "Session end requested (reason=%s) — waiting for her to finish",
                reason,
            )
            user_spoke_again = False

            def _watch_user(ev) -> None:
                nonlocal user_spoke_again
                item = getattr(ev, "item", None)
                if getattr(item, "role", "") == "user":
                    user_spoke_again = True

            try:
                session.on("conversation_item_added", _watch_user)
            except Exception:
                pass  # listener optional — the idle poll still works
            idle_since: float | None = None
            start = time.monotonic()
            # Safety cap only — the normal exit is "she stopped talking for
            # 2s". 25s was shorter than a farewell can take (the 11:47:27
            # sign-off in the last session produced its reply 30s later, so
            # the deadline cut her off mid-sentence), but it must stay bounded
            # in case the state never settles.
            _END_DEADLINE_S = 90.0
            try:
                while time.monotonic() - start < _END_DEADLINE_S:
                    if user_spoke_again:
                        # She said goodbye but the user immediately kept
                        # talking — they changed their mind. Stand down.
                        logger.info("User spoke again — session end cancelled")
                        _end_pending[0] = False
                        return
                    # Wait for her to stop TALKING, not for the session to
                    # report "idle": with the mic open LiveKit returns to
                    # "listening" after a turn, so "idle" almost never arrived
                    # — every sign-off burned the full 25s deadline and then
                    # cut her off mid-farewell.
                    if _current_state[0] not in ("thinking", "speaking"):
                        if idle_since is None:
                            idle_since = time.monotonic()
                        elif time.monotonic() - idle_since >= 2.0:
                            break  # she finished speaking — end cleanly
                    else:
                        idle_since = None
                    await asyncio.sleep(0.5)
                else:
                    # Safety cap hit while she was still busy — end anyway
                    # rather than trap the session open.
                    logger.warning(
                        "Session-end deadline hit while busy — ending anyway"
                    )
            finally:
                try:
                    session.off("conversation_item_added", _watch_user)
                except Exception:
                    pass
            # Record WHY for the standby, then stop → clean shutdown → exit.
            try:
                from sensei import hud_state as _hud

                _hud.write_end_request(reason)
            except Exception:
                logger.debug("End-request write failed", exc_info=True)
            stop_event.set()
            # If the stop doesn't actually tear the session down, leave the
            # latch open so a later "goodbye" can try again. Without this
            # reset, one unfinished end request made every later end_session
            # call return silently — the three no-op calls at the end of the
            # 2026-11-13 session.
            _end_pending[0] = False

        # Requested from three places: the end_session tool (via the HUD
        # command handler), the farewell keyword net in the turn logger, and
        # the night scene. Some of those fire off the loop thread, where
        # ``get_running_loop()`` raises — the old code then dropped the
        # request with a debug line, so a farewell was logged and nothing
        # ended. Always hop onto this session's loop instead.
        _end_loop = asyncio.get_running_loop()

        def _request_end(reason: str) -> None:
            """Schedule a graceful end from whichever thread fired it."""

            def _spawn() -> None:
                _end_loop.create_task(_end_after_turn(reason))

            try:
                _end_loop.call_soon_threadsafe(_spawn)
            except RuntimeError:
                logger.debug("Event loop closed — ignoring session-end request")

        # ── Traces + background memory extraction ────────────────────
        # Two optional observers of the same turn, both off the critical path:
        #   * traces  — what happened, how long it took, which tools ran
        #   * extractor — a worker thread that pulls durable facts out of the
        #     finished exchange, so SENSEI remembers without having to decide
        #     mid-sentence to call store_memory().
        # Either can be missing/broken without affecting the conversation.
        _traces = None
        try:
            from sensei import traces as _traces  # noqa: F811 — optional import
        except Exception:
            logger.debug("Trace store unavailable", exc_info=True)

        _extractor = None
        try:
            from sensei.memory_extractor import get_extractor

            _extractor = get_extractor()
        except Exception:
            logger.debug("Memory extractor unavailable", exc_info=True)

        _turn_trace: list[str | None] = [None]   # trace id for the current turn
        _last_user_text: list[str] = [""]        # what to extract once she replies

        # ── Memory: log every turn so future sessions can recall it ────
        try:
            from sensei import memory_store as _mem

            # Keyword safety net: if the user clearly says goodbye / goodnight
            # and the model didn't call end_session, end the session anyway
            # (gracefully — after her reply). Strong farewell phrases only,
            # plus guards so questions and mid-sentence mentions can't kill
            # the session: a farewell is a short, non-question statement.
            _FAREWELL_RE = re.compile(
                r"\b(goodbye|good bye|bye|see you|good night|goodnight|night night|"
                r"shut it? down|shut up|go to sleep|signing off|lights out|"
                r"that'?s (all|it) for (now|tonight|today)|end (the )?(session|"
                r"conversation|chat)|i'?m done (talking|for|with you)|we'?re done)\b"
            )
            _QUIET_RE = re.compile(
                r"\b(goodnight|good night|night night|go to sleep|lights out)\b"
            )
            # Starts that mean the utterance is a question or a request about
            # saying goodbye — never the user actually saying farewell.
            _NON_FAREWELL_START_RE = re.compile(
                r"^(what|why|how|can|could|would|when|where|who|is|are|do|does|"
                r"tell me about|tell me to|explain|define|meaning of|remind|remember|"
                r"schedule|set|write|send|ask|say|make sure|i need to|i want to|"
                r"i have to|i should|if you|after you|before you)\b"
            )

            def _farewell_reason(text: str) -> str | None:
                t = text.strip().lower()
                if not t or len(t) > 60:
                    return None  # long turns are work, not farewells
                if t.endswith("?") or _NON_FAREWELL_START_RE.match(t):
                    return None  # questions are never farewells
                if not _FAREWELL_RE.search(t):
                    return None
                return "quiet" if _QUIET_RE.search(t) else "goodbye"

            # ── Voice pipeline timings (the control room's five stages) ──
            # LiveKit stamps every finished ChatMessage with a latency report
            # (seconds). Split it across the dashboard's stages — Mic = end of
            # turn (VAD deciding you stopped), STT = transcript obtained,
            # LLM = first token, TTS = first audio chunk, Speaker = playback.
            # Published per hop so the stage lights up as the turn moves, and
            # mirrored to disk by hud_state so a standalone HUD sees it too.
            _stage_ms: dict[str, int] = {}

            def _stage(value: Any) -> int | None:
                try:
                    return max(0, int(round(float(value) * 1000)))
                except (TypeError, ValueError):
                    return None

            def _publish_stage_timings(role: str, report: Any) -> None:
                if not isinstance(report, dict):
                    return
                if role == "user":
                    pairs = (
                        ("mic", report.get("end_of_turn_delay")),
                        ("stt", report.get("transcription_delay")),
                    )
                elif role == "assistant":
                    pairs = (
                        ("llm", report.get("llm_node_ttft")),
                        ("tts", report.get("tts_node_ttfb")),
                        ("speaker", report.get("playback_latency")),
                    )
                else:
                    return
                changed = False
                for name, raw in pairs:
                    ms = _stage(raw)
                    if ms is not None:
                        _stage_ms[name] = ms
                        changed = True
                if not changed:
                    return
                try:
                    from sensei import hud_state as _hud

                    _hud.publish_event("pipeline", {"stages": dict(_stage_ms)})
                except Exception:
                    logger.debug("Pipeline publish failed", exc_info=True)
                # One row per turn for the dashboard's latency trend strip.
                if role == "assistant" and _traces is not None:
                    try:
                        _traces.record_pipeline(dict(_stage_ms))
                    except Exception:
                        logger.debug("Pipeline trend write failed", exc_info=True)

            def _on_item(ev) -> None:
                nonlocal last_activity
                try:
                    item = getattr(ev, "item", None)
                    role = getattr(item, "role", "")
                    if role == "user":
                        last_activity = time.monotonic()
                    _publish_stage_timings(role, getattr(item, "metrics", None))
                    text = (getattr(item, "raw_text_content", None) or "").strip()
                    if role == "assistant" and text:
                        # Her own output counts as activity too: the idle
                        # watchdog must not end a session while she is
                        # speaking a long reply or the user is reading it.
                        last_activity = time.monotonic()
                    if role in ("user", "assistant") and text:
                        _mem.log_turn(role, text)
                        # Push the turn to the HUD's WebSocket stream too, so
                        # the transcript updates live instead of on a poll.
                        from sensei import hud_state as _hud
                        _hud.publish_event(
                            "conversation", {"role": role, "text": text}
                        )
                        # Traces: open on the user turn, close on her reply.
                        if _traces is not None:
                            if role == "user":
                                _last_user_text[0] = text
                                _turn_trace[0] = _traces.begin_turn(
                                    text, model=llm_engine.model
                                )
                            else:
                                _traces.end_turn(
                                    _turn_trace[0], text, model=llm_engine.model
                                )
                                _turn_trace[0] = None
                        # Background memory extraction — a no-op queue push.
                        if role == "assistant" and _extractor is not None:
                            try:
                                _extractor.submit(_last_user_text[0], text)
                            except Exception:
                                logger.debug(
                                    "Memory extraction submit failed", exc_info=True
                                )
                            _last_user_text[0] = ""
                    if role == "user":
                        reason = _farewell_reason(text)
                        if reason:
                            logger.info(
                                "Farewell heard in user turn (reason=%s) — "
                                "ending session",
                                reason,
                            )
                            _request_end(reason)
                except Exception:
                    pass

            session.on("conversation_item_added", _on_item)
        except Exception:
            logger.debug("Memory turn-logging unavailable", exc_info=True)

        # ── HUD: publish live state so the dashboard orb tracks SENSEI ──
        # LiveKit reports the agent state (idle/listening/thinking/speaking)
        # via `agent_state_changed`. We publish it through hud_state, which
        # both mirrors it to the state JSON file (separate-process HUDs) and
        # pushes it over the in-process event bus → the WebSocket → the orb,
        # so the orb reacts instantly instead of on the next poll.
        try:
            from sensei import hud_state as _hud

            def _on_state(ev) -> None:
                try:
                    new = getattr(ev, "new_state", "idle")
                    _current_state[0] = new
                    _hud.publish_event("state", {"state": new})
                except Exception:
                    pass

            session.on("agent_state_changed", _on_state)
        except Exception:
            logger.debug("HUD state publisher unavailable", exc_info=True)

        # ── HUD activity line: stream which tool SENSEI is running ─────
        # LiveKit emits a flat tool-lifecycle event (tool_call_started →
        # tool_call_updated → tool_call_ended); we forward start/end so the
        # page can show a live "checking the weather…" line under the orb.
        try:
            from sensei import hud_state as _hud

            _tool_names: dict[str, str] = {}
            _tool_started: dict[str, float] = {}

            def _on_tool(ev) -> None:
                nonlocal last_activity
                try:
                    update = getattr(ev, "update", None)
                    utype = getattr(update, "type", "")
                    if utype == "tool_call_started":
                        # A tool is running for the user's request — pause the
                        # idle clock so a long tool call can't end the session
                        # under her.
                        last_activity = time.monotonic()
                        fnc = getattr(update, "function_call", None)
                        name = getattr(fnc, "name", "") or "tool"
                        if name:
                            call_id = getattr(fnc, "call_id", "")
                            _tool_names[call_id] = name
                            _tool_started[call_id] = time.monotonic()
                            _hud.publish_event(
                                "tool", {"name": name, "status": "started"}
                            )
                    elif utype == "tool_call_ended":
                        last_activity = time.monotonic()
                        call_id = getattr(update, "call_id", "")
                        name = _tool_names.pop(call_id, "")
                        started = _tool_started.pop(call_id, None)
                        status = getattr(update, "status", "done")
                        if name:
                            _hud.publish_event(
                                "tool", {"name": name, "status": status}
                            )
                            # Trace step: name + outcome + how long it took.
                            if _traces is not None:
                                _traces.record_step(
                                    _turn_trace[0],
                                    "tool",
                                    name,
                                    status=str(status or "done"),
                                    duration_ms=(
                                        int((time.monotonic() - started) * 1000)
                                        if started is not None
                                        else 0
                                    ),
                                )
                except Exception:
                    pass

            session.on("tool_execution_updated", _on_tool)
        except Exception:
            logger.debug("HUD tool-activity publisher unavailable", exc_info=True)

        # ── HUD controls: mute / mic / end-session from the page ────────
        # The dashboard's POST /api/command calls back into this handler, so
        # the page buttons can mute SENSEI's output, toggle the mic, or end
        # the session without touching the terminal.
        try:
            from sensei import hud_state as _hud

            agent_loop = asyncio.get_running_loop()
            # Focus mode reaches the proactive agent, which is created a few
            # lines below — go through a holder so the closure always sees it.
            _proactive: list = [None]
            # Focus mode can end itself: one timer per activation, cancelled
            # when the button is tapped off or the scene is re-armed.
            _focus_task: list = [None]

            async def _lift_focus() -> None:
                """Auto-exit focus mode: sound back on, proactive nudges resume."""
                try:
                    session.output.set_audio_enabled(True)
                except Exception:
                    logger.debug("Could not restore audio after focus", exc_info=True)
                if _proactive[0] is not None:
                    _proactive[0].set_paused(False)
                try:
                    from sensei import hud_state as _hud

                    _hud.publish_event(
                        "alert",
                        {"text": "Focus mode is over - sound is back on, boss."},
                    )
                except Exception:
                    pass

            async def _focus_for(minutes: int) -> None:
                try:
                    await asyncio.sleep(max(1, int(minutes)) * 60)
                except asyncio.CancelledError:
                    return  # lifted early — the toggle already restored things
                await _lift_focus()

            def _start_focus_timer(minutes: int) -> None:
                """(Re)arm the auto-lift timer on the agent's own loop."""

                def _spawn() -> None:
                    task = _focus_task[0]
                    if task is not None and not task.done():
                        task.cancel()
                    _focus_task[0] = agent_loop.create_task(_focus_for(minutes))

                agent_loop.call_soon_threadsafe(_spawn)

            def _command(action: str, payload: dict) -> dict:
                if action == "end_session":
                    reason = str((payload or {}).get("reason", "") or "").strip()
                    if reason in ("goodbye", "quiet"):
                        # Voice-requested end (end_session tool): let her
                        # finish the farewell she's speaking, then stop.
                        agent_loop.call_soon_threadsafe(_request_end, reason)
                        return {"ok": True, "graceful": True, "reason": reason}
                    # HUD button / hard end: stop immediately.
                    # Hop onto the agent's loop so the entrypoint's wait
                    # below unblocks; the session then shuts down cleanly and
                    # (console mode) the worker exits.
                    agent_loop.call_soon_threadsafe(stop_event.set)
                    return {"ok": True}
                if action == "scene":
                    # Control-room scene buttons. Each maps onto something the
                    # agent can already do — no new subsystems:
                    #   focus -> silence her voice + proactive nudges (toggle)
                    #   study -> arm a 25-minute break reminder
                    #   night -> graceful end, then leave the mic quiet
                    name = str((payload or {}).get("name", "") or "").strip().lower()
                    if name == "focus":
                        muting = session.output.audio_enabled
                        minutes = 25
                        try:
                            minutes = max(1, int((payload or {}).get("minutes", 25)))
                        except (TypeError, ValueError):
                            pass
                        session.output.set_audio_enabled(not muting)
                        if _proactive[0] is not None:
                            _proactive[0].set_paused(muting)
                        # Either way the old timer goes; muting arms a new one.
                        if _focus_task[0] is not None and not _focus_task[0].done():
                            agent_loop.call_soon_threadsafe(_focus_task[0].cancel)
                        if muting:
                            _start_focus_timer(minutes)
                        return {
                            "ok": True,
                            "scene": name,
                            "speak": session.output.audio_enabled,
                            "minutes": minutes if muting else 0,
                            "message": (
                                f"Focus mode - quiet for {minutes} minutes."
                                if muting
                                else "Focus mode off - sound is back on."
                            ),
                        }
                    if name == "study":
                        minutes = 25
                        try:
                            minutes = max(1, int((payload or {}).get("minutes", 25)))
                        except (TypeError, ValueError):
                            pass
                        try:
                            from datetime import datetime as _dt
                            from datetime import timedelta as _td

                            from sensei.reminder_store import add_reminder

                            until = _dt.now().astimezone() + _td(minutes=minutes)
                            add_reminder(
                                "Study session done - take a break, boss.",
                                until.isoformat(timespec="seconds"),
                            )
                        except Exception as exc:
                            logger.debug("Study scene failed", exc_info=True)
                            return {
                                "ok": False,
                                "error": f"could not set the timer: {exc}",
                            }
                        return {
                            "ok": True,
                            "scene": name,
                            "until": until.isoformat(timespec="seconds"),
                            "message": f"Study session - {minutes} minutes on the clock.",
                        }
                    if name in ("night", "goodnight"):
                        # Same graceful path as a spoken "goodnight": let her
                        # finish, then stop — the standby reads the reason and
                        # leaves the mic off instead of going ambient.
                        agent_loop.call_soon_threadsafe(_request_end, "quiet")
                        return {
                            "ok": True,
                            "scene": "night",
                            "message": "Goodnight, boss - going quiet.",
                        }
                    return {"ok": False, "error": f"unknown scene: {name or '?'}"}
                if action == "text":
                    # Typed from the control room. Handed to the session as user
                    # input, so it is the same turn speech would produce: same
                    # prompt, same tools, same spoken reply.
                    text = str((payload or {}).get("text", "") or "").strip()
                    if not text:
                        return {"ok": False, "error": "Nothing typed."}

                    def _submit() -> None:
                        # generate_reply is a plain function that schedules the
                        # speech itself (it hands back a SpeechHandle), so this
                        # must not be wrapped in create_task.
                        session.generate_reply(user_input=text, input_modality="text")

                    # This runs on the dashboard's thread, not the agent loop.
                    agent_loop.call_soon_threadsafe(_submit)
                    return {"ok": True, "queued": True}
                if action == "mic":
                    enabled = bool(payload.get("enabled", not session.input.audio_enabled))
                    session.input.set_audio_enabled(enabled)
                    return {"ok": True, "mic": session.input.audio_enabled}
                if action == "speak":
                    enabled = bool(
                        payload.get("enabled", not session.output.audio_enabled)
                    )
                    session.output.set_audio_enabled(enabled)
                    return {"ok": True, "speak": session.output.audio_enabled}
                if action == "status":
                    return {
                        "ok": True,
                        "mic": session.input.audio_enabled,
                        "speak": session.output.audio_enabled,
                    }
                return {"ok": False, "error": f"unknown action: {action}"}

            _hud.register_command_handler(_command)
        except Exception:
            logger.debug("HUD command handler unavailable", exc_info=True)

        # ── Proactive background agent ────────────────────────────────
        proactive_agent = ProactiveAgent(session=session)
        _proactive[0] = proactive_agent
        await proactive_agent.start()

        # Greeting — time-aware, like FRIDAY (uses local system time)
        from datetime import datetime
        hour = datetime.now().astimezone().hour
        if hour >= 22 or hour < 4:
            greeting = "You're up late, boss. What are you working on?"
        elif 4 <= hour < 12:
            greeting = "Good morning, boss. What are we working on today?"
        elif 12 <= hour < 17:
            greeting = "Good afternoon, boss. What do you need?"
        else:
            greeting = "Good evening, boss. What are we up to tonight?"

        # Memory review nudge — once per threshold of new facts (0 disables).
        try:
            from sensei import memory_store as _mem
            raw = os.environ.get("SENSEI_MEMORY_NUDGE_EVERY", "").strip()
            threshold = max(10, int(raw)) if raw else 25
            if threshold and _mem.nudge_due(threshold):
                count = _mem.count_facts()
                greeting += (
                    f" Also, your memory now holds {count} entries — "
                    "say 'what do you remember' anytime, or 'clear your "
                    "memory' to start fresh."
                )
                _mem.mark_nudge_done()
        except Exception:
            pass
        try:
            await session.say(greeting)
            logger.info("Greeting spoken: %s", greeting[:50])
        except Exception:
            logger.warning("Greeting failed", exc_info=True)

        # ── Stay alive until user disconnects (Ctrl+C) or the HUD's
        #    "end session" button trips stop_event ─────────────────────
        await stop_event.wait()
    finally:
        if idle_task is not None:
            idle_task.cancel()
        if _hb_task is not None:
            _hb_task.cancel()
        if _ram_task is not None:
            _ram_task.cancel()

        # Ensure the proactive agent is stopped
        if proactive_agent is not None:
            await proactive_agent.stop()

        # Session over — clear the HUD state so a stale orb can't stay lit.
        try:
            from sensei import hud_state as _hud

            _hud.clear_state()
            _hud.unregister_command_handler()
        except Exception:
            pass

        logger.info("SENSEI agent session ended")


# ---------------------------------------------------------------------------
# CLI wrapper — run via    sensei-agent   or   python -m sensei --agent
# ---------------------------------------------------------------------------

def main() -> None:
    """Launch the LiveKit agent worker (console/dev/connect CLI)."""
    cli.run_app(
        WorkerOptions(
            entrypoint_fnc=entrypoint,
            agent_name=AGENT_NAME,
        )
    )


def serve() -> None:
    """Run SENSEI as a registered worker and wait for room dispatches.

    This is what login autostart runs. A phone joins a room with a token from
    ``sensei-agent room-token`` and that token asks LiveKit to dispatch this
    worker into the room, so nothing here needs to know the room name.

    ``console`` stays exactly as it was (local mock room + HUD); this path does
    not start the HUD because standby already hosts it.
    """
    from livekit.agents import AgentServer

    server = AgentServer.from_server_options(
        WorkerOptions(entrypoint_fnc=entrypoint, agent_name=AGENT_NAME)
    )
    logger.info("SENSEI worker starting — waiting for room dispatches (%s)", AGENT_NAME)
    try:
        # Blocking: registers with LiveKit and serves jobs until killed.
        asyncio.run(server.run())
    except KeyboardInterrupt:
        logger.info("SENSEI worker stopped")


if __name__ == "__main__":
    main()

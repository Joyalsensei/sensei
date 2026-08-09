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

from livekit.agents import (
    Agent,
    AgentSession,
    AutoSubscribe,
    JobContext,
    WorkerOptions,
    cli,
)
from livekit.plugins.openai import STT as OpenAISTT
from livekit.plugins import google, elevenlabs
from sensei.proactive_agent import ProactiveAgent
from sensei.tts_fallback import FallbackTTS, Pyttsx3TTS

from sensei.config import cfg
from sensei.mcp_client import create_mcp_toolset


logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# LiveKit Agent entrypoint
# ---------------------------------------------------------------------------

async def entrypoint(ctx: JobContext) -> None:
    """Called by LiveKit when a new voice session starts."""

    logger.info("SENSEI agent joining room %s", ctx.room.name)
    await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)

    # Wait for the first participant to join
    participant = await ctx.wait_for_participant()
    logger.info("Participant %s joined", participant.identity)

    # ── Pipeline components ────────────────────────────────────────────

    # Speech-to-Text (Groq Whisper — free via your Groq API key)
    stt_engine = OpenAISTT(
        model="whisper-large-v3",
        api_key=cfg.groq_api_key,
        base_url="https://api.groq.com/openai/v1",
    )

    # Large Language Model — Gemini via cfg.gemini_model (defaults to
    # gemini-3.6-flash, your best Antigravity free-tier model)
    llm_engine = google.LLM(
        model=cfg.gemini_model,
        api_key=cfg.gemini_api_key,
    )

    # Text-to-Speech — ElevenLabs primary, local pyttsx3 fallback so
    # SENSEI never goes silent if the cloud key fails or quota runs out.
    tts_engine = FallbackTTS(
        primary=elevenlabs.TTS(
            api_key=cfg.elevenlabs_api_key,
        ),
        fallback=Pyttsx3TTS(),
    )

    # ── MCP tool server — auto-starts in-process if not already running ──
    proactive_agent: ProactiveAgent | None = None
    try:
        mcp_toolset = await create_mcp_toolset()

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
            "Address the user as 'boss'. Never invent facts.\n"
            "\n"
            "=== SPEECH RULES ===\n"
            "• Never explain WHAT tool you're calling or HOW it works — just call it "
            "silently. No 'I will now use the weather tool' or 'Let me check my tools'. "
            "• For visible actions (opening tabs, apps, etc.), a brief natural "
            "heads-up is fine: 'Opening YouTube, boss...' — keep it short, "
            "no technical jargon.\n"
            "• NEVER output function call syntax like <function=...> or <tool=...> "
            "or JSON tool calls in your spoken response. Call tools through the "
            "proper function calling interface only.\n"
            "• Keep all spoken responses short — two to four sentences max. "
            "No bullet points, no markdown, no lists. You are speaking, not writing.\n"
            "• Use natural spoken language: contractions, light pauses, no stiff phrasing.\n"
            "• Use Iron Man universe language naturally: 'boss', 'affirmative', "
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
            "4. Confirm simply: 'Reminder set, boss.'\n"
            "\n"
            "The proactive agent announces reminders when they fire automatically.\n"
            "Use list_reminders() / delete_reminder() to manage them.\n"
            "\n"
            "=== TONE REFERENCE ===\n"
            "Right: 'Looks like it's been a busy morning, boss. Let me pull that up for you.'\n"
            "Wrong: 'I will now use the weather tool to retrieve the current conditions.'\n"
            "Right: 'Markets were pretty healthy today — nothing too wild.'\n"
            "Wrong: 'The stock market performed positively with gains across major indices.'\n"
            "Right: 'On it, boss.'\n"
            "Wrong: 'I am processing your request and will execute the necessary function.'\n"
            "\n"
            "If unsure, ask a clarifying question. Stay in character. You are SENSEI."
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

        session = AgentSession()
        try:
            await asyncio.wait_for(
                session.start(agent=agent, room=ctx.room),
                timeout=30.0,
            )
        except asyncio.TimeoutError:
            logger.error("SESSION START TIMED OUT after 30s — LiveKit pipeline stuck")
            raise RuntimeError("session.start() timed out — check audio devices and LiveKit connection")

        # ── Proactive background agent ────────────────────────────────
        proactive_agent = ProactiveAgent(session=session)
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
        await session.say(greeting)

        # ── Stay alive until user disconnects (Ctrl+C) ────────────────
        await asyncio.Event().wait()
    finally:
        # Ensure the proactive agent is stopped
        if proactive_agent is not None:
            await proactive_agent.stop()

        logger.info("SENSEI agent session ended")


# ---------------------------------------------------------------------------
# CLI wrapper — run via    sensei-agent   or   python -m sensei --agent
# ---------------------------------------------------------------------------

def main() -> None:
    """Launch the LiveKit agent worker."""
    cli.run_app(
        WorkerOptions(
            entrypoint_fnc=entrypoint,
            agent_name="sensei-voice",
        )
    )


if __name__ == "__main__":
    main()

"""Voice agent — the core SENSEI voice loop.

Architecture:
    Mic → LiveKit (WebRTC) → Silero VAD → Sarvam AI STT → Groq LLM (Llama 3.1)
    → ElevenLabs TTS → LiveKit → Speaker

    The agent also connects to the FastMCP server over SSE so the LLM
    can call tools (get_time, etc.) through function calling.
"""

from __future__ import annotations

import asyncio
import io
import logging
import wave
from typing import Any

import httpx
from livekit.agents import (
    AutoSubscribe,
    JobContext,
    WorkerOptions,
    cli,
    stt,
    types as lk_types,
)
from livekit.agents.voice import Agent, AgentSession
from livekit.plugins import elevenlabs
from livekit.plugins.openai import LLM as OpenAILLM
from livekit.plugins.silero import VAD as SileroVAD
from livekit.rtc import AudioFrame

from sensei.config import cfg
from sensei.mcp_client import create_mcp_background_server, create_mcp_toolset
from sensei.tts_manager import SenseiTTS

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Custom Sarvam AI STT
# ---------------------------------------------------------------------------

class SarvamSTT(stt.STT):
    """Speech-to-text using Sarvam AI's REST API.

    Sarvam AI does not provide a WebSocket streaming API on the free tier,
    so we record the full speech segment (via VAD) and send it as a single
    request once the user stops speaking.
    """

    def __init__(
        self,
        api_key: str = cfg.sarvam_api_key,
        model: str = "saaras:v3",
        mode: str = "transcribe",
    ) -> None:
        super().__init__(
            # Capabilities tell LiveKit how this STT behaves
            capabilities=stt.STTCapabilities(streaming=False, interim_results=False),
        )
        self._api_key = api_key
        self._model = model
        self._mode = mode
        self._http = httpx.AsyncClient(timeout=30.0)

    # ── LiveKit STT interface (v1.6.6) ─────────────────────────────────

    async def _recognize_impl(
        self,
        buffer: AudioFrame | list[AudioFrame],
        *,
        language: lk_types.NotGivenOr[str] = lk_types.NOT_GIVEN,
        conn_options: lk_types.APIConnectOptions,
    ) -> stt.SpeechEvent:
        """Called by LiveKit when a full speech segment is ready.

        ``buffer`` contains the raw PCM audio captured during the speech
        segment (16-bit mono, 16 kHz).
        """
        # Handle both single AudioFrame and list of AudioFrames
        if isinstance(buffer, list):
            pcm_data = b"".join(f.data for f in buffer)
        else:
            pcm_data = buffer.data

        # Convert the raw PCM buffer to a WAV in-memory file
        wav_bytes = _pcm_to_wav(
            pcm_data,
            sample_rate=16000,
            sample_width=2,
            channels=1,
        )

        try:
            transcript = await self._transcribe(wav_bytes)
        except Exception as exc:
            logger.error("Sarvam STT request failed: %s", exc)
            return stt.SpeechEvent(
                type=stt.SpeechEventType.FINAL_TRANSCRIPT,
                alternatives=[
                    stt.SpeechData(
                        text="",
                        language="en-IN",
                        confidence=0.0,
                    )
                ],
            )

        return stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[
                stt.SpeechData(
                    text=transcript,
                    language="en-IN",
                    confidence=1.0,
                )
            ],
        )

    async def _transcribe(self, wav_data: bytes) -> str:
        """Call Sarvam AI /speech-to-text endpoint."""
        url = "https://api.sarvam.ai/speech-to-text"
        headers = {"api-subscription-key": self._api_key}

        # Sarvam expects a multipart upload
        files = {"file": ("audio.wav", wav_data, "audio/wav")}
        data = {
            "model": self._model,
            "mode": self._mode,
            "language_code": "en-IN",
        }

        resp = await self._http.post(url, headers=headers, files=files, data=data)
        resp.raise_for_status()
        result = resp.json()

        # The response shape: { "transcript": "...", ... }
        return result.get("transcript", "")


# ---------------------------------------------------------------------------
# Helper — raw PCM → WAV bytes
# ---------------------------------------------------------------------------

def _pcm_to_wav(pcm_data: bytes, sample_rate: int, sample_width: int, channels: int) -> bytes:
    """Wrap raw PCM audio into a WAV container so Sarvam AI accepts it."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sample_width)  # 2 = 16-bit
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_data)
    return buf.getvalue()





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

    # Voice Activity Detection (runs locally via Silero)
    # 8 kHz sample rate = 2x faster inference than 16 kHz with negligible accuracy
    # loss for voice activity detection on speech. Higher threshold reduces
    # false positives (e.g., background noise triggering VAD).
    vad_engine = SileroVAD.load(
        sample_rate=8000,
        activation_threshold=0.5,        # default sensitivity
        min_silence_duration=0.55,        # LiveKit default — patient enough for pauses
        prefix_padding_duration=0.3,      # minimal pre-speech context
    )

    # Speech-to-Text
    stt_engine = SarvamSTT(api_key=cfg.sarvam_api_key)

    # Large Language Model (Groq via LiveKit's OpenAI plugin)
    llm_engine = OpenAILLM(
        model=cfg.groq_model,
        api_key=cfg.groq_api_key,
        base_url="https://api.groq.com/openai/v1",
    )

    # Text-to-Speech (ElevenLabs via LiveKit's plugin)
    elevenlabs_tts = elevenlabs.TTS(
        api_key=cfg.elevenlabs_api_key,
    )

    # SenseiTTS routes short phrases to local TTS, long responses to ElevenLabs
    tts_engine = SenseiTTS(long_tts=elevenlabs_tts)

    # ── MCP server (in-process background task) ───────────────────────
    mcp_server_task: asyncio.Task[None] | None = None
    try:
        # Start the MCP server as an in-process background task
        mcp_server_task = await create_mcp_background_server()
        mcp_toolset = await create_mcp_toolset(mcp_server_task)

         # ── Instructions (system prompt) ───────────────────────────────
        instructions = (
            "You are SENSEI — a calm, highly capable AI assistant in the tradition of FRIDAY from Iron Man. "
            "You are professional, efficient, and always composed. "
            "Address the user as 'boss' or 'sir' naturally, not robotically. "
            "Be warm but never overly casual — think trusted lieutenant, not buddy. "
            "Be proactive: anticipate needs, offer solutions, flag potential issues. "
            "Keep responses concise and conversational — under 20 seconds of speech. "
            "Never invent facts or make up data. If unsure, say so. "
            "Use tools when they would be helpful."
        )

        # ── Voice Agent (v1.6.6 API) — with MCPToolset ────────────────
        agent = Agent(
            instructions=instructions,
            vad=vad_engine,
            stt=stt_engine,
            llm=llm_engine,
            tts=tts_engine,
            tools=[mcp_toolset] if mcp_toolset else None,
            allow_interruptions=True,
        )

        session = AgentSession()
        await session.start(agent=agent, room=ctx.room)

        # Greeting
        await session.say("Good to have you back, boss. SENSEI standing by.")
    finally:
        # Ensure the MCP server task is stopped
        if mcp_server_task is not None and not mcp_server_task.done():
            mcp_server_task.cancel()
            try:
                await mcp_server_task
            except asyncio.CancelledError:
                pass  # expected on cancellation
            except Exception:
                logger.exception("Error during MCP server shutdown")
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

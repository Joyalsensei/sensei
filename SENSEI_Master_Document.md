# SENSEI — Personal AI Assistant

> *"Build me, and I will teach you."*

A voice-activated personal AI assistant inspired by J.A.R.V.I.S./F.R.I.D.A.Y. from Iron Man. Built from scratch as a real engineering project.

---

## Vision

SENSEI is not a chatbot with a microphone. It is a personal AI that operates like an extension of you.

**What it feels like when finished:**
- You speak naturally — it responds in a custom voice, not a robot
- It remembers what you told it days ago without you re-explaining
- It doesn't just answer — it acts (opens browser tabs, runs tools, monitors your system)
- It speaks up on its own ("Your meeting is in 10 minutes")
- A dark web dashboard with an animated orb shows what it's thinking in real time
- You say "Hey SENSEI" and it wakes up

---

## Tech Stack

| Layer | Tool | Purpose |
|---|---|---|
| Audio transport | **LiveKit Cloud** | WebRTC-native, sub-100ms latency, free tier |
| Voice Activity Detection | **Silero VAD** (local) | Detects speech vs silence, enables interruption handling |
| Speech-to-Text | **Sarvam AI** (primary) | India-friendly, free tier, good Hindi/English |
| LLM Brain | **Groq (Llama 3.1)** | Fast inference, free tier, function calling support |
| TTS — short phrases | **pyttsx3** (local, SAPI5) | Windows built-in TTS engine, instant and free |
| TTS — long responses | **ElevenLabs** | Custom voice, warmth, free tier |
| MCP Server | **FastMCP (Python)** | Backend tool server, exposes tools to voice agent over SSE |
| Memory — storage | **SQLite** | Local, simple, logs every conversation + extracted facts |
| Memory — retrieval | **ChromaDB** | Vector DB, semantic search over past conversations |
| Backend | **FastAPI** | Serves dashboard + WebSocket for real-time updates |
| Frontend | **HTML/CSS/JS** | Dark theme dashboard, animated orb |
| Package manager | **uv** | Fast modern Python package manager |

---

## Architecture

```
YOU SPEAK
    │
    ▼
Microphone → LiveKit Cloud (audio stream)
    │
    ▼
Silero VAD (local)
  → detects speech start/end
  → detects interruption (speaking during response)
    │
    ▼
STT: Sarvam AI → text
    │
    ▼
SENSEI ENGINE (Python, locally)
  ┌─────────────────────────────────────────┐
  │ 1. Context Assembler                    │
  │    - pulls relevant memories (ChromaDB) │
  │    - adds session history               │
  │    - adds current time/state            │
  │ 2. Personality Layer                    │
  │    - system prompt with SENSEI persona  │
  │ 3. Prompt Builder                       │
  │    - assembles: system + memory +       │
  │      session + user message             │
  └─────────────────────────────────────────┘
    │
    ▼
Groq LLM (Llama 3.1)
  → decides what to say
  → decides which tools to call
  → streaming response
    │
    ▼
RESPONSE PROCESSOR
  ┌──────────────────────────────────────┐
  │ - Text for TTS                       │
  │ - Tool calls to execute (FastMCP)    │
  │ - Facts to save to memory (SQLite)   │
  └──────────────────────────────────────┘
    │                    │
    ▼                    ▼
TTS MANAGER          TOOL EXECUTION (FastMCP)
  - short text  →    - get_time
    pyttsx3           - (more coming in Phase 2)
  - long text   →
    ElevenLabs
    │
    ▼
Audio → WebSocket → Browser/Web Audio API → YOUR SPEAKERS

PARALLEL — PROACTIVE AGENT (background thread)
  - Time-based alerts, system monitoring, contextual nudges

PARALLEL — MEMORY SYSTEM
  - SQLite: logs conversations, extracted facts, preferences
  - ChromaDB: vector search for semantic retrieval
  - Auto-summarization of old conversations

PARALLEL — DASHBOARD (browser)
  - Animated orb reacting to voice state
  - Live transcript of conversations
  - Memory panel and tool timeline
```

**Communication:** MCP Server ↔ Voice Agent over SSE. Dashboard ↔ Backend over WebSocket.

---

## Build Phases

### Phase 0 — Environment Setup ✅
- Python 3.13.3 + uv installed
- GitHub repo initialized
- `.env` with all API keys configured
- GitHub Student Pack approved

### Phase 1 — Voice Loop Alive ✅
- Project structure with `uv` and `pyproject.toml`
- Config module loading API keys from `.env`
- FastMCP server with `get_time` tool (SSE transport)
- LiveKit voice agent: Sarvam STT → Groq LLM → ElevenLabs TTS
- MCP client integration for tool calling
- Local TTS fallback for short phrases (pyttsx3/SAPI5)

**Status:** Working — 30-second spoken conversation verified.

### Phase 2 — SENSEI Does Things (Tools) ⬅️ *Current*
Add one tool at a time, test before adding the next:
- [ ] `get_world_news` — headlines from RSS/news API
- [ ] `open_browser_tabs` — opens relevant URLs via `webbrowser.open()`
- [ ] `get_system_info` — CPU, battery, disk
- [ ] `web_search` — Tavily or Brave Search API
- [ ] `get_weather`, `get_stock_price` — daily-use tools

**Done when:** "what's happening in the world" → SENSEI tells you AND opens news tabs.

### Phase 3 — Memory & Context Awareness
- Log every conversation to SQLite
- Extract and store durable facts
- ChromaDB embeddings for semantic retrieval
- Inject relevant memories into LLM prompts
- Emotional context tracking

### Phase 4 — Agentic Reasoning
- Interruption handling via VAD
- Multi-step tool chaining
- Internal scratchpad for silent reasoning
- Proactive background agent loop
- Rate-limit fallback logic

### Phase 5 — Breadth (Global Analysis Layer)
- Markets/trading data, GitHub activity, calendar awareness
- Personality tuning for warmth and adaptiveness

### Phase 6 — Polish & Resume-Ready
- Web dashboard with dark theme and animated orb
- Wake word ("Hey SENSEI") via Porcupine
- Clean GitHub README with architecture diagram + demo video
- Demo video for portfolio/recruiters

---

## Curriculum

As you build each phase, you learn the underlying concepts:

| Phase | Concepts |
|---|---|
| Phase 1 | WebRTC vs WebSocket, async Python, VAD, API rate limiting |
| Phase 2 | Prompt engineering, function calling, tool architecture |
| Phase 3 | Vector databases, embeddings, context window management |
| Phase 4 | Agentic loops, async background threads, prompt chaining |
| Phase 5 | Personality encoding, proactive agents, memory consolidation |

---

## Future / Stretch Goals

- Audio preprocessing (noise suppression, echo cancellation)
- Docker sandbox for safe local code execution
- Model router with auto-fallback
- Vision/screen reading
- Smart home integration
- Always-on device (Raspberry Pi)

# SENSEI — Personal AI Assistant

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
| Voice Activity Detection | **Silero VAD** via ONNX Runtime (local) | 2–3× faster CPU inference than PyTorch JIT, enables interruption handling |
| Speech-to-Text | **Groq Whisper** (whisper-large-v3) | Free tier via Groq, fast inference |
| LLM Brain | **Groq (Llama 3.3 70B)** | Fast inference, free tier, excellent function calling, 30 RPM |
| TTS | **ElevenLabs** | Warm, custom voice for all responses |
| TTS fallback | **pyttsx3 (SAPI5)** | Windows built-in TTS engine for short local phrases (e.g., timers) |
| MCP Server | **FastMCP (Python)** | Backend tool server, exposes 38 tools to voice agent over SSE |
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
OnnxSileroVAD (local, ONNX Runtime)
  → detects speech start/end
  → detects interruption (speaking during response)
  → 2–3× faster than PyTorch JIT on CPU
    │
    ▼
STT: Groq Whisper (whisper-large-v3) → text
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
Groq LLM (Llama 3.3 70B)
  → decides what to say
  → decides which tools to call via MCPToolset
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
ELEVENLABS TTS        TOOL EXECUTION (FastMCP via MCPToolset)
  (all responses)       38 tools across 8 tiers:
    │                    - 🌐 Location & Time
    │                    - 🌍 Browser & Web
    │                    - 🌤 Weather & Finance
    ▼                    - 💻 System & Desktop
Audio → LiveKit →       - 🛠 Utilities & Knowledge
YOUR SPEAKERS           - ⚡ Power User & Apps
    │                    - 🎮 Media & Window Control
    │                    - 🧰 Productivity (notes, timers, passwords)
    ▼
[If browser tabs were opened]
  → 1.5s delay before mic reactivates
  → (prevents browser audio → mic feedback loop)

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

**Communication:** MCP Server ↔ Voice Agent over SSE (in-process). Dashboard ↔ Backend over WebSocket.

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

### Phase 2 — SENSEI Does Things (Tools) ✅

**38 tools across 8 tiers**, all implemented in `mcp_server.py` and exposed via MCPToolset:

#### 🌐 Location & Time
- `detect_my_location` — geolocate via IP
- `get_local_time` — local time with timezone detection
- `get_time` — UTC ISO-8601 timestamp

#### 🌍 Browser & Web
- `open_browser_tabs` — opens URLs, with 1.5s delay to prevent audio feedback
- `search_web` — Google search in browser
- `search_youtube` — YouTube search in browser
- `search_maps` — Google Maps directions
- `search_wikipedia` — fetch Wikipedia summaries

#### 🌤 Weather & Finance
- `get_weather` — current conditions + tomorrow's forecast, auto-detect location
- `get_stock_price` — stock price + daily change (Yahoo Finance)
- `convert_currency` — live exchange rate conversion

#### 💻 System & Desktop
- `get_system_info` — OS, CPU, uptime, hostname
- `lock_workstation` — Win+L lock
- `take_screenshot` — save screenshot to Desktop
- `get_battery_status` — battery level + charging state
- `set_volume` / `mute_audio` / `unmute_audio` — system volume control
- `get_clipboard` / `set_clipboard` — clipboard read/write

#### 🛠 Utilities & Knowledge
- `generate_qr` — QR code in browser
- `translate_text` — translate text (Google Translate)
- `get_reddit_trending` — top posts from any subreddit
- `lookup_country` — country info (capital, population, currency)
- `calculate` — safe math expression evaluation
- `define_word` — dictionary definition with examples
- `get_news_headlines` — BBC News RSS headlines
- `tell_joke` — random joke
- `get_random_quote` — inspirational quote
- `generate_password` — cryptographically secure random password

#### ⚡ Power User
- `set_timer` — countdown with voice alert via pyttsx3
- `take_note` / `read_notes` — persistent notes saved to Documents
- `open_application` — launch apps (notepad, chrome, vscode, etc.)
- `get_network_info` — local + public IP, hostname

#### 🎮 Media & Window Control
- `control_media` — play/pause/next/prev media keys
- `show_desktop` — Win+D
- `snap_window` — Win+Left/Right

**Done:** "what's happening in the world" → SENSEI fetches news AND opens tabs, checks weather, stock prices, and more.

### Phase 3 — Memory & Context Awareness
- Log every conversation to SQLite
- Extract and store durable facts
- ChromaDB embeddings for semantic retrieval
- Inject relevant memories into LLM prompts
- Emotional context tracking

### Phase 4 — Agentic Reasoning ⬅️ *Current*
- [x] Interruption handling via VAD (enabled: `allow_interruptions=True`)
- [x] Multi-step tool chaining — system prompt with tool chaining instructions + permission rules
- [x] Proactive background agent loop — `ProactiveAgent` monitors battery/time, speaks up unprompted
- [ ] Internal scratchpad for silent reasoning
- [ ] Rate-limit fallback logic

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

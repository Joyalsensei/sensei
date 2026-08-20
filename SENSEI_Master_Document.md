# SENSEI — Personal AI Assistant

A voice-activated personal AI assistant inspired by J.A.R.V.I.S./F.R.I.D.A.Y. from Iron Man. Built from scratch as a real engineering project.

> **Doc status:** Updated to reflect the current code (voice ladder, Gemini quota guard, Groq STT guard, PocketTTS "jane"). Where this document and the code disagree, **the code is the source of truth**.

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
| Voice Activity Detection | **Silero VAD** (local) | Speech detection + interruption handling |
| Speech-to-Text | **Groq Whisper** (whisper-large-v3 + whisper-large-v3-turbo + distil-whisper-large-v3-en) | Free tier via Groq; `FallbackSTT` auto-rotates across the models when one is rate-limited |
| LLM Brain | **Gemini** (Antigravity free tier) — gemini-3.6-flash + 5 fallback models + **Groq Llama 3.1 8B** cross-provider fallback | Primary LLM; `QuotaGuardLLM` auto-rotates through the Gemini chain on 429/404/504, parks dead/daily-quota models; falls back to Groq when all Gemini models are cooling (30 RPM free, same key as STT, zero hardware impact) |
| TTS | **PocketTTS (local "jane")** — primary when `SENSEI_TTS_ENGINE=pocket`; otherwise **EdgeTTS** cloud voice | Warm, custom, human-like voice |
| TTS ladder | **EdgeTTS → ElevenLabs → Kokoro → SAPI5 (pyttsx3)** | Auto-fallback so SENSEI never goes silent; ElevenLabs tier is optional (skipped when no valid key) |
| MCP Server | **FastMCP (Python)** | Backend tool server, ~46 tools; auto-starts in-process if not already running on port 8000 |
| Memory — storage | **SQLite** (stdlib `sqlite3`) | `Documents/sensei_notes/sensei_memory.db` — conversation log + durable facts (Phase 3 built) |
| Memory — retrieval | **Keyword search** (no embeddings — deliberate, keeps RAM/CPU ~0 on this laptop) | `search_facts` + a small recent-facts digest injected into prompts |
| Backend | **FastAPI** (already a transitive dep) | Dashboard backend — built (v1) |
| Frontend | **HTML/CSS/JS** (single page, WebSocket live events + 5s fallback poll) | Dark HUD with animated orb — built (v1) |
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
STT: Groq Whisper — FallbackSTT (rotates whisper-large-v3 ↔ turbo on 429)
    │
    ▼
SENSEI ENGINE (Python, locally)
  ┌─────────────────────────────────────────┐
  │ 1. Personality Layer                    │
  │    - system prompt with SENSEI persona  │
  │    - tool-usage + speech rules          │
  └─────────────────────────────────────────┘
    │
    ▼
LLM: Gemini — QuotaGuardLLM
  → rotates gemini-3.6-flash → fallback chain on 429/404
  → parks dead or daily-quota-exhausted models for the session
  → decides what to say, which tools to call (MCPToolset)
    │
    ▼
RESPONSE PROCESSOR
  ┌──────────────────────────────────────┐
  │ - Text for TTS                       │
  │ - Tool calls to execute (FastMCP)    │
  └──────────────────────────────────────┘
    │                    │
    ▼                    ▼
TTS VOICE LADDER      TOOL EXECUTION (FastMCP via MCPToolset)
  PocketTTS "jane"      ~40 tools across 8 tiers:
  or EdgeTTS            - 🌐 Location & Time
    │  └→ ElevenLabs    - 🌍 Browser & Web
    │  └→ Kokoro        - 🌤 Weather & Finance
    │  └→ SAPI5         - 💻 System & Desktop
    ▼                   - 🛠 Utilities & Knowledge
Audio → LiveKit →       - ⚡ Power User & Apps
YOUR SPEAKERS           - 🎮 Media & Window Control
                        - 🧰 Productivity (notes, timers, reminders, passwords)
    ▼
[If browser tabs were opened]
  → 1.5s delay before mic reactivates
  → (prevents browser audio → mic feedback loop)

PARALLEL — PROACTIVE AGENT (background)
  - Stock watchlist monitoring, reminders, cooldown-based nudges
  - Started inside the agent session; stops when the session ends

BUILT — PARALLEL / OPTIONAL
  - Memory system (SQLite conversation log + keyword fact recall) — Phase 3
  - Dashboard (FastAPI + single-page HUD; run on demand: `sensei-agent dashboard`)

BUILT — FRIDAY Steps 1+2 (see `FRIDAY_STEPS_1_2_DESIGN.md`)
  - `standby.py` — background standby at login (autostart VBS, pythonw headless):
    hosts the HUD, mode machine (ambient / session / quiet), spawns the agent
    on wake, releases the mic while the agent runs, re-acquires after.
  - `wake_word.py` — openWakeWord "SENSEI" listener (sounddevice, local, free);
    loads the custom model from `models/sensei.onnx` / `SENSEI_WAKE_MODEL` once
    it exists (trained at the openWakeWord Colab) — until then Caps Lock works
    and wake-by-name is skipped gracefully.
  - Caps Lock = talk toggle; the key LED is the listening indicator.
```

**Communication:** MCP Server ↔ Voice Agent over SSE (in-process auto-start). Dashboard reads the same memory DB read-only (plus psutil) and streams live events (state / conversation / memory / system) to the page over a WebSocket; a 5s HTTP poll of `/api/state` remains only as a fallback for standalone HUDs watching a separate agent process.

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
- LiveKit voice agent — STT → LLM → TTS pipeline
- MCP client integration for tool calling
- Local TTS fallback for short phrases (pyttsx3/SAPI5)

**Status:** Working. The pipeline has since evolved: STT is now Groq Whisper (with model rotation), the LLM is Gemini (with quota rotation), and TTS is the multi-tier voice ladder.

### Phase 2 — SENSEI Does Things (Tools) ✅

**~46 tools across 8 tiers**, implemented in `src/sensei/tools/` and exposed via MCPToolset:

#### 🌐 Location & Time
- `detect_my_location` — geolocate via IP (with `SENSEI_DEFAULT_LOCATION` override)
- `get_local_time` — local time with timezone detection
- `get_time` — UTC ISO-8601 timestamp

#### 🌍 Browser & Web
- `open_browser_tabs` — opens URLs, with 1.5s delay to prevent audio feedback
- `search_web` — Google search in browser
- `search_youtube` — YouTube search in browser
- `search_maps` — Google Maps directions
- `search_wikipedia` — fetch Wikipedia summaries

#### 🌤 Weather & Finance
- `get_weather` — current conditions + forecast, auto-detect location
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
- `set_timer` — countdown with voice alert
- `take_note` / `read_notes` — persistent notes saved to Documents
- `open_application` — launch apps (notepad, chrome, vscode, etc.)
- `get_network_info` — local + public IP, hostname

#### 🎮 Media & Window Control
- `control_media` — play/pause/next/prev media keys
- `show_desktop` — Win+D
- `snap_window` — Win+Left/Right

#### 🧰 Productivity (newer additions)
- `set_reminder` / `list_reminders` / `delete_reminder` — persistent reminders (JSON store, auto-announced by the proactive agent)

**Done:** "what's happening in the world" → SENSEI fetches news AND opens tabs, checks weather, stock prices, and more.

### Phase 3 — Memory & Context Awareness ✅ Built (v1)
- Log every conversation to SQLite — **built** (`memory_store.py`, `conversation_log` table, auto-logged each turn)
- Extract and store durable facts — **built** (`facts` table via the `store_memory` MCP tool; corrections overwrite in place, identical repeats skipped)
- Inject relevant memories into LLM prompts — **built** (context block at session start + `search_memory` tool)
- Semantic (vector) retrieval — **deliberately not built**: keyword recall only, keeps RAM/CPU ~0 on the 4 GB laptop; ChromaDB can be added later if recall ever feels dumb
- Emotional context tracking — **not built** (future)

### Phase 4 — Agentic Reasoning ✅ *Complete*
- [x] Interruption handling via VAD (enabled: `allow_interruptions=True`)
- [x] Multi-step tool chaining — system prompt with tool chaining instructions + permission rules
- [x] Proactive background agent loop — `ProactiveAgent` monitors the stock watchlist and announces reminders
- [x] **Internal scratchpad for silent reasoning — built 2026-08-14**: native Gemini thinking (`thinking_config` → `thinking_level`) wired through `QuotaGuardLLM`; level via `SENSEI_THINKING_LEVEL` (default `minimal`, empty/`off` disables). The google plugin streams thinking parts and drops them before they reach the spoken stream — reasoning is invisible by design (no prompt hacks, no text-stripping, no TTS leaks). Only applied to Gemini-3 models; `gemini-flash-latest` keeps default behaviour (the plugin rejects `thinking_level` for non-Gemini-3). Live-probed OK on `gemini-3-flash-preview`: bare answer returned, reasoning hidden. **Optional HUD visibility**: the dashboard's "Show reasoning" panel streams the thought parts live while she thinks (opt-in, never stored — `_ThinkingGoogleLLM`/`_thought_capture` in `llm_guard.py`).
- [x] Rate-limit fallback logic — **implemented** (`llm_guard.py` QuotaGuardLLM + `stt_guard.py` FallbackSTT): model chains rotate on 429, dead/404 and daily-quota-exhausted models are parked, and models come back when their per-minute window resets

### Phase 5 — Breadth (Global Analysis Layer) 🔜 Planned
- Markets/trading data, GitHub activity, calendar awareness
- Personality tuning for warmth and adaptiveness

### Phase 6 — Polish & Resume-Ready 🚧 In progress
- Web dashboard with dark theme and animated orb — **built (v1)**: `sensei-agent dashboard` → http://127.0.0.1:8090 (conversation + memory + system panels, live WebSocket events, read-only)
- FRIDAY Steps 1+2 — background SENSEI + wake word — **built (v1)**: `standby.py` (modes ambient/session/quiet, Caps Lock talk-toggle w/ LED, agent spawn/kill, mic handoff) + `wake_word.py` (openWakeWord "SENSEI" listener, model from `models/sensei.onnx` / `SENSEI_WAKE_MODEL` — trained at the openWakeWord Colab) + standby autostart replaces the HUD-only one. Agent sessions self-end after `SENSEI_SESSION_IDLE_MINUTES` of silence.
- Clean GitHub README with architecture diagram + demo video
- Demo video for portfolio/recruiters

---

## Key Implementation Files

| File | Role |
|---|---|
| `src/sensei/voice_agent.py` | Core voice loop (LiveKit Agent), system prompt, pipeline wiring |
| `src/sensei/config.py` | Env/config loading (`.env` wins over shell vars) |
| `src/sensei/llm_guard.py` | `QuotaGuardLLM` — Gemini model rotation + parking |
| `src/sensei/stt_guard.py` | `FallbackSTT` — Groq Whisper model rotation |
| `src/sensei/tts_fallback.py` | Voice ladder (EdgeTTS → ElevenLabs → Kokoro → SAPI5) + LiveKit adapters |
| `src/sensei/tts_engine.py` | Local PocketTTS engine (voice "jane"), anti-stutter streaming |
| `src/sensei/memory_store.py` | SQLite memory store — conversation log + durable facts (Phase 3) |
| `src/sensei/tools/memory.py` | Memory MCP tools — store / search / list / clear |
| `src/sensei/dashboard.py` | Local web HUD — conversation, memory, system stats (Phase 6 v1) |
| `src/sensei/mcp_server.py` + `src/sensei/tools/` | FastMCP tool server + tool modules |
| `src/sensei/mcp_client.py` | MCP client; auto-starts the server in-process if not running |
| `src/sensei/proactive_agent.py` | Background agent (watchlist, reminders, cooldown) |
| `src/sensei/reminder_store.py` | Persistent JSON reminder store |
| `src/sensei/standby.py` | FRIDAY standby — modes, wake word/Caps Lock triggers, agent spawn (Steps 1+2) |
| `src/sensei/wake_word.py` | openWakeWord "SENSEI" listener (local wake word) |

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
- Model router with auto-fallback (partially done via QuotaGuardLLM / FallbackSTT)
- Vision/screen reading
- Smart home integration
- Always-on device (Raspberry Pi)
- Memory system (SQLite + ChromaDB) and dashboard (FastAPI + web frontend) from the phases above

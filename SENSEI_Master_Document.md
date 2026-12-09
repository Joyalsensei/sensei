# SENSEI — Personal AI Assistant

A voice-activated personal AI assistant inspired by J.A.R.V.I.S./F.R.I.D.A.Y. from Iron Man. Built from scratch as a real engineering project.

> **Doc status:** Updated 2026-11-21 to reflect the current code: voice ladder, Gemini quota guard, Groq STT guard, PocketTTS "jane", the HUD, standby plumbing, the Android phone app (0.32.0), the personality layer, triggered questions, automation recipes and the always-on-top orb. Where this document and the code disagree, **the code is the source of truth**.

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
- It is in your pocket too, with the same memory and the same tools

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
| MCP Server | **FastMCP (Python)** | Backend tool server, 64 tools; auto-starts in-process if not already running on port 8000 |
| Memory — storage | **SQLite** (stdlib `sqlite3`) | `Documents/sensei_notes/sensei_memory.db` — conversation log + durable facts (Phase 3 built) |
| Memory — retrieval | **Keyword search** (no embeddings — deliberate, keeps RAM/CPU ~0 on this laptop) | `search_facts` + a small recent-facts digest injected into prompts |
| Backend | **FastAPI** (already a transitive dep) | Dashboard backend + the token-guarded phone surface — built |
| Frontend | **HTML/CSS/JS** (single page, WebSocket live events + 5s fallback poll) | Dark HUD with animated orb — built |
| Phone app | **Kotlin / Android** — `SpeechRecognizer`, `TextToSpeech`, OkHttp, SQLite, no SDK-heavy deps | Own brain (Groq → Gemini → OpenRouter), phone tools, full laptop relay — built (v0.32.0) |
| Phone transport | Tailscale tailnet → the dashboard's `/phone/*` endpoints, guarded by `SENSEI_PHONE_TOKEN` | Memory sync + laptop tool catalogue + relay |
| Phone build | **GitHub Actions** (`android-apk` workflow) | This laptop has no Android SDK/JDK, so CI is the only compiler |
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
  PocketTTS "jane"      64 tools across the tool modules:
  or EdgeTTS            - 🌐 Location & Time
    │  └→ ElevenLabs    - 🌍 Browser & Web
    │  └→ Kokoro        - 🌤 Weather & Finance
    │  └→ SAPI5         - 💻 System & Desktop
    ▼                   - 🛠 Utilities & Knowledge
Audio → LiveKit →       - ⚡ Power User & Apps
YOUR SPEAKERS           - 🎮 Media & Window Control
                        - 🧰 Productivity (notes, timers, reminders, passwords)
                        - 📅 Calendar, 📚 Skills, ⏰ Scheduler, 🧠 Memory
    ▼
[If browser tabs were opened]
  → 1.5s delay before mic reactivates
  → (prevents browser audio → mic feedback loop)

PARALLEL — PROACTIVE AGENT (background)
  - Stock watchlist monitoring, reminders, cooldown-based nudges
  - Started inside the agent session; stops when the session ends

BUILT — PARALLEL / OPTIONAL
  - Memory system (SQLite conversation log + keyword fact recall) — Phase 3
  - Dashboard (FastAPI + single-page HUD; `sensei-agent dashboard`)
  - Traces (per-turn latency, model and tool activity)

BUILT — FRIDAY Steps 1+2 (see `FRIDAY_STEPS_1_2_DESIGN.md`)
  - `standby.py` — background standby at login (autostart VBS, pythonw headless):
    hosts the HUD, mode machine (ambient / session / quiet), spawns the agent
    on wake, releases the mic while the agent runs, re-acquires after.
  - `wake_word.py` — openWakeWord "SENSEI" listener (sounddevice, local, free);
    loads the custom model from `models/sensei.onnx` / `SENSEI_WAKE_MODEL` once
    it exists (trained at the openWakeWord Colab) — until then Caps Lock works
    and wake-by-name is skipped gracefully.
  - Caps Lock = talk toggle; the key LED is the listening indicator.

PARALLEL — THE PHONE (Phase 7, built)
  Android mic → Android STT → text
        │
        ▼
  LLM chain: Groq → Gemini → OpenRouter  (multi-key, 3-min cooldown per spent key)
        │                                  → 30 phone tools, run locally
        │                                  → pc_* tools, relayed to the laptop
        ▼
  Android TTS / Gemini voices → speaker

  Laptop reachable? (a successful memory sync is the proof)
    yes → /phone/tools returns all 64 laptop tools; 12 ride in every prompt,
          pc_find_tools discovers the rest on demand
    no  → the phone stays on its own and says so instead of pretending
```

**Communication:** MCP Server ↔ Voice Agent over SSE (in-process auto-start). Dashboard reads the same memory DB through `memory_store` (plus psutil) and streams live events (state / conversation / memory / system) to the page over a WebSocket; the only HUD writes are the memory-review routes (edit / forget one fact), accepted from this machine or with the phone token; a 5s HTTP poll of `/api/state` remains only as a fallback for standalone HUDs watching a separate agent process.

**Phone communication:** the same FastAPI app serves `/phone/health`, `/phone/tools`
(the laptop's tool catalogue, built by registering the real tool modules against a
recorder so the phone runs the same tools rather than a hand-kept copy),
`/phone/tool` (one relayed call), `/phone/turn` (a finished-turn report for the
HUD), `/phone/sync` (facts both ways) and `/phone/pair` (a one-time six-digit
code traded for the token — the only phone route without the header, because it
is how the phone gets the token in the first place; five wrong tries burn it).
Every other route requires the `x-sensei-token` header to match
`SENSEI_PHONE_TOKEN`; unset means the surface is closed. Setting it also makes
the dashboard bind `0.0.0.0` instead of localhost.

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

**64 tools** in `src/sensei/tools/`, exposed via MCPToolset. The tiers:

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

#### 🧰 Productivity
- `set_reminder` / `list_reminders` / `delete_reminder` — persistent reminders (JSON store, auto-announced by the proactive agent)

#### 📅 Calendar, 📚 Skills, ⏰ Scheduler, 🧠 Memory, 🧭 Breadth
- Google Calendar read/create (`tools/calendar.py`, `calendar_client.py` OAuth)
- `SKILL.md` procedures, loaded on demand (`skills.py`)
- Cron / interval / once tasks (`scheduler.py`)
- Store / search / list / forget memory, compaction (`tools/memory.py`, `memory_store.py`)
- Market summaries, GitHub activity, world/health data (`tools/breadth.py`)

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

### Phase 5 — Breadth (Global Analysis Layer) 🚧 Partial
- [x] Markets/trading data — `tools/breadth.py` (quotes, market summary, cached GitHub-facing calls)
- [x] GitHub activity — `tools/breadth.py`
- [x] Calendar awareness — Google Calendar tools + ambient "your meeting starts in 10 minutes" nudge
- [x] **Personality tuning — built 2026-11-18**: `src/sensei/persona.py` (and its phone twin `brain/Persona.kt`) appends a time-band block to the system prompt — late night / early morning / morning / afternoon / evening / night — with match-the-user's-length, reuse-their-words, one-dry-remark and no-filler-opener rules. Pure and clock-injectable, covered by `tests/test_persona.py`; `SENSEI_PERSONA=off` disables it.
- [ ] Semantic memory recall — deliberately deferred (see Phase 3)

### Phase 6 — Polish & Resume-Ready 🚧 In progress
- [x] Web dashboard with dark theme and animated orb — **built**: `sensei-agent dashboard` → http://127.0.0.1:8090 (conversation, memory, system, calendar, agenda panels, live WebSocket events, memory review with edit/forget)
- [x] FRIDAY Steps 1+2 — background SENSEI + wake word — **built**: `standby.py` (modes ambient/session/quiet, Caps Lock talk-toggle w/ LED, agent spawn/kill, mic handoff, singleton pid lock, idle watchdog) + `wake_word.py` (openWakeWord "SENSEI" listener, model from `models/sensei.onnx` / `SENSEI_WAKE_MODEL`). The listener is wired and degrades gracefully; the custom model was **deliberately dropped on 2026-11-18** (user decision, no wake-word wanted) — Caps Lock is the trigger, and `examples/record_wake_samples.py` remains for anyone who wants to train one
- [x] Local traces — `/api/traces`, per-turn latency/model/tool activity
- [x] Phone app — see Phase 7
- [ ] Clean GitHub README with architecture diagram + demo video — README is current (2026-11-18) and `docs/ARCHITECTURE.md` now carries real Mermaid diagrams (component map, turn sequence, fallback ladders, relay, sync, recipe flow); the demo video has a shot list in `docs/DEMO_SCRIPT.md` but is not recorded
- [ ] Automated tests — **Python suite covers** persona, quota classification, memory extraction, the scheduler, pairing, `/phone/pair`, relay refusals and the sync merge (`tests/`), and the **Android side now has 58 JVM tests** for the recipe parser, the automation safety gate, the trigger rules and the fast-lane command matcher, run by `android-apk` before the APK build. The brain, receivers, UI and accessibility runner still have none, so every Android change is still verified by compiling in CI and by hand on the device

### Phase 7 — Phone App ✅ Built (v0.32.0)
A native Android app (`android/`) where the phone is the brain, not a remote control.

- **Own LLM chain:** Groq (fast) → Gemini (fallback) → OpenRouter (last, discovers
  free tool-capable models at runtime). Comma-separated keys per field; a spent
  key cools down for three minutes.
- **30 phone tools:** memory, notes, timers, alarms, reminders, calendar (read +
  add), volume, media, flashlight, app launch, contacts/dial, settings, weather,
  web search, directions, device status, morning briefing, recipe listing/running,
  unlock-question toggle.
- **The whole laptop, when it's there:** the laptop publishes its catalogue on
  `/phone/tools`; the phone registers all 64 as `pc_*` (the prefix keeps the
  phone's `search_web` from being shadowed by the laptop's browser version) and
  calls them through `/phone/tool`. Twelve common tools ride in every prompt and
  `pc_find_tools` finds the rest by description — 20.6 KB → 2.5 KB per turn.
- **One memory:** `/phone/sync` pushes the phone's outbox and pulls the laptop's
  facts, throttled to once a minute and never blocking a turn.
- **Reminders that ring:** exact alarms where Android allows them, an inexact
  fallback where it doesn't ("may be a few minutes late" rather than a lie),
  re-armed on boot and after an app update.
- **UI:** bubble transcript, orb states (idle / listening / thinking / speaking),
  edge-to-edge-safe layout with 44dp header buttons, keyboard-aware insets.
- **Pairing:** `sensei-agent pair-code` prints six digits (five minutes, one
  use); the phone trades them for `SENSEI_PHONE_TOKEN` on `/phone/pair`, so the
  secret is never typed on a phone keyboard.
- **Voices:** Android STT/TTS by default, Gemini voices with a Gemini key, and any
  installed speech engine (Kokoro / Piper / sherpa-onnx apps) selectable.
- **Personality (0.30.0):** `brain/Persona.kt` adds the time-of-day tone block
  (brisk at 7 am, warmer at 8 pm, brief at midnight) and the length/phrasing
  rules to every phone prompt.
- **Unlock questions (0.30.0):** `control/TriggeredQuestions.kt` +
  `UnlockReceiver.kt` — a question as a notification on unlock (a meeting that
  just ended outranks a stored fact), 4 h apart, twice a day, quiet hours,
  silent after two ignored.
- **Automation recipes (0.30.0):** `automation/` — allowlisted steps from
  `assets/recipes.json` (eight shipped: WhatsApp ×2, Telegram, YouTube, Spotify,
  Netflix, Instagram, Maps), replayed by an `AccessibilityService`; the model picks a
  recipe and fills blanks but cannot author one, and destructive recipes need an
  explicit confirmation. Tools: `list_recipes`, `run_recipe`.
- **Known limits:** speech recognition needs the network and Google's service;
  free tiers are per key per model; the laptop must be awake and running the
  current dashboard for `pc_*` and sync; recipes need the accessibility grant and
  break on renamed buttons; the parser, gate and trigger rules are tested, but the
  brain, receivers and UI are not.

---

## Key Implementation Files

| File | Role |
|---|---|
| `src/sensei/persona.py` | Time-aware personality block (tone, brevity, phrasing) |
| `src/sensei/orb_window.py` | Always-on-top frameless orb window (`sensei-agent orb`) |
| `src/sensei/voice_agent.py` | Core voice loop (LiveKit Agent), system prompt, pipeline wiring |
| `src/sensei/config.py` | Env/config loading (`.env` wins over shell vars) |
| `src/sensei/llm_guard.py` | `QuotaGuardLLM` — Gemini model rotation + parking |
| `src/sensei/stt_guard.py` | `FallbackSTT` — Groq Whisper model rotation |
| `src/sensei/tts_fallback.py` | Voice ladder (EdgeTTS → ElevenLabs → Kokoro → SAPI5) + LiveKit adapters |
| `src/sensei/tts_engine.py` | Local PocketTTS engine (voice "jane"), anti-stutter streaming |
| `src/sensei/memory_store.py` | SQLite memory store — conversation log + durable facts (Phase 3) |
| `src/sensei/tools/memory.py` | Memory MCP tools — store / search / list / clear |
| `src/sensei/dashboard.py` | Local web HUD + the token-guarded `/phone/*` surface |
| `src/sensei/phone_tools.py` | The laptop's tool catalogue for the phone (`_Recorder`, `catalog()`, `run()`) |
| `src/sensei/pairing.py` | One-time pair code (file-backed, 5 min, single use) traded for the phone token |
| `tests/` | Stdlib `unittest`: pairing rules, `/phone/pair`, relay catalogue (`python -m unittest discover -s tests`) |
| `src/sensei/room_token.py` | LiveKit join token for the phone app |
| `src/sensei/mcp_server.py` + `src/sensei/tools/` | FastMCP tool server + tool modules |
| `src/sensei/mcp_client.py` | MCP client; auto-starts the server in-process if not running |
| `src/sensei/proactive_agent.py` | Background agent (watchlist, reminders, cooldown) |
| `src/sensei/reminder_store.py` | Persistent JSON reminder store |
| `src/sensei/standby.py` | FRIDAY standby — modes, wake word/Caps Lock triggers, agent spawn (Steps 1+2) |
| `src/sensei/wake_word.py` | openWakeWord "SENSEI" listener |
| `android/app/src/main/java/com/sensei/phone/MainActivity.kt` | Screen, insets, permissions, turn flow, relay + sync, bubbles, orb |
| `android/.../brain/PhoneBrain.kt` | Agent loop, history trimming, system prompt |
| `android/.../brain/Persona.kt` | Time-of-day tone block for the phone prompt |
| `android/.../control/TriggeredQuestions.kt` + `UnlockReceiver.kt` | Unlock questions — caps, quiet hours, notification |
| `android/.../automation/` | Recipe model, asset store, accessibility runner |
| `android/.../brain/LlmClient.kt` + `OpenAiCompatClient.kt` + `GeminiClient.kt` + `OpenRouterClient.kt` | Providers: chain/cooldown, shared OpenAI transport, Gemini streaming + function calling, OpenRouter free-model discovery |
| `android/.../brain/ToolRegistry.kt` | 30 phone tools, `pc_*` remote tools, lazy catalogue + `pc_find_tools` |
| `android/.../memory/MemoryStore.kt` + `sync/` | SQLite memories + outbox, `SyncClient` (facts), `RelayClient` (tools) |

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
| Phase 6 | FastAPI + WebSockets, Windows autostart, packaging for other machines |
| Phase 7 | Android permissions, edge-to-edge insets, IME behaviour, provider-agnostic LLM transports, cross-device sync over a tailnet |

---

## Future / Stretch Goals

- Audio preprocessing (noise suppression, echo cancellation)
- Docker sandbox for safe local code execution
- Model router with auto-fallback (done via QuotaGuardLLM / FallbackSTT; the phone adds a third provider)
- Vision/screen reading
- Smart home integration
- Always-on device (Raspberry Pi)
- Deterministic in-app automation recipes (accessibility macros with an allowlist)
- Proactive check-ins: **built** — daily check-in plus unlock questions, within quiet hours, capped and self-silencing
- Test coverage for the relay, the sync merge and the Android brain

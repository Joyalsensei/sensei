# SENSEI 🧠🎙️

**A voice-activated personal AI assistant** — inspired by J.A.R.V.I.S. and FRIDAY from Iron Man.

SENSEI runs on your own machine: speak naturally and it listens, thinks, and
answers in a warm, human-like voice. It can answer questions, run 64 tools, open
browser tabs, set reminders, remember what you told it weeks ago — and it runs a
second life on your phone, which uses the same memory and can drive the laptop's
tools when the laptop is awake.

---

## ✨ Features

- **🎤 Real-time voice conversation** — mic in, voice out, sub-second latency
- **🧠 LLM-powered reasoning** — Gemini (gemini-3.6-flash) with automatic fallback rotation across a 6-model chain + **Groq Llama** as a cross-provider fallback when Gemini quota runs out; reasons silently before answering (native thinking, never spoken), and the HUD can stream that reasoning live via an opt-in "Show reasoning" panel
- **🔧 Tool calling** — SENSEI can run 64 tools (weather, news, stocks & market summaries, GitHub, Google Calendar, browser tabs, system control, reminders, scheduling, skills, memory, session control, and more)
- **🗣️ Never silent TTS** — a 4-tier voice ladder (EdgeTTS → ElevenLabs → Kokoro → SAPI5) falls back automatically; optionally driven by a local neural voice, **jane**, via PocketTTS
- **👂 Deaf-proof STT** — Groq Whisper rotates between whisper-large-v3 and whisper-large-v3-turbo when one hits its rate limit
- **🎯 Interruption support** — speak while SENSEI is talking to cut in
- **🎭 A personality that reads the clock** — the same character delivered for the hour: brisk at 7 am, warmer at 8 pm, two sentences and goodnight at midnight. Match-the-user's-length and no-filler-openers rules live in `persona.py` (and its phone twin), so she sounds like someone rather than a support bot. `SENSEI_PERSONA=off` turns it back into a plain prompt.
- **📱 A real phone app** — the phone has its own brain (three free providers), 30 native tools, and can run **every** laptop tool over the tailnet as `pc_*` when the laptop is reachable; memory syncs both ways. See [SENSEI on the phone](#-sensei-on-the-phone).
- **🔌 Extensible MCP server** — add new tools easily via FastMCP (auto-starts in-process)
- **💾 Model-agnostic floor** — any OpenAI-compatible server (Ollama, LM Studio, llama.cpp, vLLM) can sit at the end of the LLM chain, so a fully-offline turn still works when every cloud quota is gone
- **🧽 Memory that writes itself** — a background worker extracts durable facts after each exchange, so recall no longer depends on the model remembering to call `store_memory()` mid-sentence
- **📚 Skills** — reusable `SKILL.md` procedures; only a one-line menu rides in the prompt, the steps load on demand
- **⏰ Recurring tasks** — cron / interval / once scheduling on top of one-shot reminders ("brief me at 8 on weekdays")
- **📈 Local traces** — latency, model and tool activity per turn in SQLite, readable at `/api/traces`

---

## 🚀 Quick Start

### Prerequisites

- Python 3.11+
- [uv](https://docs.astral.sh/uv/) package manager
- API keys (see below)

### Setup

```bash
# Clone the repo
git clone https://github.com/joyalsensei/sensei.git
cd sensei

# Install dependencies
uv sync

# Configure API keys
cp .env.example .env
# Edit .env with your API keys
```

### Required API Keys

| Service | Used For | Get It |
|---------|----------|--------|
| LiveKit Cloud | Audio streaming (WebRTC) | [livekit.cloud](https://livekit.cloud) |
| Gemini (`GEMINI_API_KEY`) | LLM reasoning (primary) | [aistudio.google.com](https://aistudio.google.com) |
| Groq (`GROQ_API_KEY`) | Speech-to-Text (Whisper) + LLM fallback (Llama) | [groq.com](https://groq.com) |
| ElevenLabs | Premium TTS tier (optional — skipped if empty) | [elevenlabs.io](https://elevenlabs.io) |
| `SENSEI_PHONE_TOKEN` | Shared secret for the phone surface (optional — set it to enable the phone) | generate one: `python -c "import secrets;print(secrets.token_urlsafe(32))"` |

### Google Calendar (optional)

SENSEI can read and create Google Calendar events — and once connected, the
standby speaks upcoming events aloud ("your meeting starts in 10 minutes").
Setup is one browser sign-in:

1. **Create an OAuth client** in the [Google Cloud Console](https://console.cloud.google.com):
   - Enable the **Google Calendar API** for your project.
   - **APIs & Services → Credentials → Create Credentials → OAuth client ID.**
   - Application type: **Desktop app**. Download the JSON and save it as
     `credentials.json` in the project root.
2. **Sign in once:**

   ```bash
   uv run sensei-agent calendar-auth
   ```

   Your browser opens to Google's consent page; approve it and the refresh
   token is saved next to your reminders/memory files — SENSEI re-authorizes
   silently forever after that.

Alternatively, set `GOOGLE_CLIENT_ID` + `GOOGLE_CLIENT_SECRET` in `.env`
(no file needed) or point `SENSEI_CALENDAR_CREDENTIALS` at a different
`credentials.json` path. Until this is set up, calendar tools reply with a
friendly "calendar isn't connected" line and the standby stays quiet about
upcoming events.

### Run

```bash
# Start the voice agent (console mode for testing)
# The MCP tool server auto-starts in-process — one command is all you need
uv run sensei-agent console
```

Once running, speak to SENSEI and it will respond with a time-aware greeting.

> **Power users:** you can run the tool server as a separate process instead —
> start `uv run sensei-server` in another terminal first, then start the agent.
> The agent detects the running server and connects to it.

> **Voice:** SENSEI uses the 4-tier voice ladder by default (EdgeTTS cloud voice).
> To use the local PocketTTS voice (**jane**, fully offline, ~1 GB RAM) set
> `SENSEI_TTS_ENGINE=pocket` in `.env`. On weak laptops, `SENSEI_TTS_ENGINE=hybrid`
> keeps jane for short sentences and routes long ones to EdgeTTS so speech
> never stutters (`SENSEI_HYBRID_MAX_CHARS` tunes the cutoff, default 80).

---

## 📱 SENSEI on the phone

A native Android app (`android/`, current build **0.32.0**) that thinks and
speaks on the phone, and borrows the laptop's tools when the laptop is there.

| | |
|---|---|
| **Brain** | Groq → Gemini → OpenRouter, in that order. Every key field takes comma-separated keys, so free tiers stack; a spent key sits out three minutes instead of being retried every turn. OpenRouter discovers which models are free and tool-capable at runtime, so there is no model list to keep current. |
| **Phone tools** | 30: memory, notes, timers, alarms, reminders, calendar, volume, media, flashlight, app launch, contacts/dial, settings, weather, web search, directions, device status, morning briefing, recipe listing/running, unlock-question toggle. |
| **Laptop tools** | All 64, relayed as `pc_*`. Twelve common ones ride in every prompt; `pc_find_tools` finds the rest by what you want to do (this cut the per-turn prompt from 20.6 KB to 2.5 KB). |
| **Memory** | One store, two machines. Phone writes push to the laptop's facts and the laptop's facts pull down, throttled to once a minute, with an outbox so nothing is lost while the laptop sleeps. |
| **Speech** | Android STT/TTS by default; Gemini voices available with a Gemini key; any installed speech engine (Kokoro, Piper, sherpa-onnx) can be picked as the engine. |
| **She asks first** | A daily check-in built from a fact you gave her, plus unlock questions: after a 4 h gap, twice a day at most, quiet 9 pm–8 am, silent after two ignored. A meeting that just ended outranks the fact. Say "stop asking me things when I unlock" to turn it off. |
| **Automation, not autonomy** | Named recipes in `assets/recipes.json` replay a fixed list of accessibility taps (open app → search → type → send). The model chooses *which* recipe and fills blanks; it cannot author one, and a send/pay/delete step needs your spoken yes first. |

**To set it up:**

1. Put `SENSEI_PHONE_TOKEN` in the laptop's `.env` — the phone surface is closed
   without it, and the dashboard binds `0.0.0.0` only when it is set.
2. Start the laptop (`sensei-agent console` or `standby`) so the relay endpoints
   exist. An old dashboard process from a previous session will 404.
3. Install the APK from the `android-apk` GitHub Actions artifact, tap **Key**,
   paste at least one free key.
4. Tap **Sync** and enter the laptop's Tailscale address (`100.x.y.z` or its
   machine name). Then run `uv run sensei-agent pair-code` on the laptop and
   type the six digits it prints — the code lasts five minutes and works once,
   so the token itself never crosses a phone keyboard. The chip turns `PC` and
   the status line reports how many laptop tools came back.
5. Optional: **Settings → Accessibility → SENSEI** for recipes. Without it
   everything else works and `run_recipe` says the grant is off.

Full details, limits and the file map: [`android/README.md`](android/README.md).

---

## 🏗️ Architecture

```
Mic → LiveKit (WebRTC) → Silero VAD → Groq Whisper STT → LLM chain → TTS ladder → Speaker
                                         (model rotation)      │                        │
                                           ┌───────────────────┘                        │
                                           │                                            │
                                     QuotaGuardLLM                                      │
                                   ┌────────┴────────┐                                  │
                                   │                 │                                  │
                            Gemini chain        Groq fallback                           │
                          (6 models,           (3 models,                               │
                       5 RPM each)          30 RPM each)                               │
                        3.6-flash              Llama 8B                                │
                        3.5-flash              Qwen 27B                                │
                       3-flash-preview        GPT-OSS 120B                              │
                       3.1-flash-lite           │                                      │
                       3.5-flash-lite           │                                      │
                       flash-latest             │                                      │
                            │                   │                                      │
                            └───────┬───────────┘                                      │
                                    │                                                   │
                              rotates on                                                  │
                           429 / 404 / 504                                               │
                                                                                         │
                          ┌──────────────────────────────────────────────────────────────┘
                          │
                    FastMCP Server
                 (64 tools, in-process)

PHONE (over the tailnet, optional)
  Android STT → LLM chain (Groq → Gemini → OpenRouter) → Android/Gemini TTS
        │                    │
        │                    └─ 30 phone tools, local SQLite memory + outbox
        └─ when the laptop answers /phone/health: /phone/tools catalogue →
           every laptop tool as pc_* , plus memory sync on /phone/sync
```

- **STT:** Groq Whisper with model rotation (`stt_guard.py`) — rotates on 429
- **LLM:** Gemini 6-model chain + Groq 3-model cross-provider fallback (`llm_guard.py`) — rotates on 429/404/504, parks exhausted models until their window resets
- **TTS:** EdgeTTS → ElevenLabs → Kokoro → SAPI5 fallback ladder (`tts_fallback.py`); or local PocketTTS "jane" (`tts_engine.py`)
- **Phone surface:** token-guarded endpoints on the dashboard — `/phone/health`, `/phone/tools`, `/phone/tool`, `/phone/turn`, `/phone/sync`; the HUD's own read and control routes (`/api/state`, `/api/memory`, `/api/command`, `/ws`) answer loopback or that same token

Full diagrams (component map, one voice turn, fallback ladders, relay, memory
sync, recipe flow) are in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), and the
demo video's shot list is in [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md). The 2026-12-09 code and
product audit — findings with evidence, and the plan that follows — is
[`docs/AUDIT_2026-12-09.md`](docs/AUDIT_2026-12-09.md).

All components run locally. Audio streams through LiveKit Cloud for WebRTC transport.

---

## 📁 Project Structure

```
sensei/
├── src/sensei/
│   ├── __main__.py       # CLI entry points (sensei-agent / sensei-server)
│   ├── config.py         # API key & settings management
│   ├── voice_agent.py    # Voice pipeline (STT → LLM → TTS) + system prompt
│   ├── llm_guard.py      # Gemini + Groq model rotation & quota parking
│   ├── engines.py        # Local OpenAI-compatible engine (Ollama) + overflow classification
│   ├── memory_extractor.py# Background fact extraction (worker thread, trust levels)
│   ├── skills.py         # SKILL.md parsing + on-demand procedure menu
│   ├── scheduler.py      # Cron / interval / once tasks (dependency-free cron)
│   ├── traces.py         # Local turn/tool/latency trace store
│   ├── stt_guard.py      # Groq Whisper model rotation
│   ├── tts_fallback.py   # 4-tier TTS voice ladder + LiveKit adapters
│   ├── tts_engine.py     # Local PocketTTS engine (voice "jane")
│   ├── mcp_server.py     # FastMCP tool server
│   ├── mcp_client.py     # MCP client integration (auto-start server)
│   ├── proactive_agent.py# Background alerts (watchlist, reminders)
│   ├── reminder_store.py # Persistent JSON reminder store
│   ├── standby.py        # Background standby: modes + wake word + Caps Lock (FRIDAY 1+2)
│   ├── wake_word.py      # openWakeWord "SENSEI" listener (local, free)
│   ├── calendar_client.py# Google Calendar OAuth client (one-time auth + token store)
│   ├── dashboard.py      # HUD + the token-guarded phone surface
│   ├── phone_tools.py    # The laptop's tool catalogue as seen by the phone
│   ├── pairing.py        # Six-digit pair code instead of pasting the token
│   ├── room_token.py     # LiveKit join token for the phone
│   ├── persona.py        # Time-aware personality (tone, brevity, phrasing)
│   ├── orb_window.py     # Always-on-top frameless orb window
│   └── tools/            # Tool modules (web, weather, finance, calendar, desktop, …)
├── android/              # The phone app (Kotlin, built in GitHub Actions)
├── docs/                 # Architecture diagrams + demo shot list
├── pyproject.toml        # Project config & dependencies
└── SENSEI_Master_Document.md  # Full architecture & roadmap
```

---

## 🗺️ Roadmap

| Phase | Status |
|-------|--------|
| **0 — Environment Setup** | ✅ Complete |
| **1 — Voice Loop Alive** | ✅ Complete |
| **2 — Tools & Actions** | ✅ Complete (64 tools) |
| **3 — Memory & Context** | ✅ Built (v1) — SQLite conversation log + durable facts, keyword recall; vector search deliberately skipped |
| **4 — Agentic Reasoning** | ✅ Complete (interruptions, tool chaining, proactive agent, quota guards, silent-reasoning scratchpad) |
| **5 — Breadth** | 🚧 Partial — markets/GitHub/calendar breadth shipped (`tools/breadth.py`, `calendar_client.py`); personality tuning still to do |
| **6 — Dashboard & Polish** | 🚧 In progress — HUD v1, standby + Caps Lock + wake-word listener, local traces all built; architecture diagram and demo video still to do |
| **7 — Phone app** | ✅ Built — own brain on three free providers, phone tools, full laptop relay, shared memory, reminders, voices, unlock questions, automation recipes (v0.32.0) |

Open work, in order of value: on-device confirmation of the 0.30.0 features
(unlock questions, recipes, orb), tests for the Android brain and receivers (the
recipe parser, safety gate and trigger rules are covered), and semantic memory
when RAM allows.
Wake-by-name was deliberately dropped (2026-11-18). `STATUS.md` is the live list.

---

## 🛠️ Development

```bash
# Run in console mode (no LiveKit Cloud needed)
uv run sensei-agent console

# Run MCP server standalone
uv run sensei-server

# Run as Python module
python -m sensei server

# One-command start: SENSEI + her HUD together (browser opens automatically)
uv run sensei-agent console

# Or run the HUD on its own (review-only) — then open http://127.0.0.1:8090
uv run sensei-agent dashboard
python -m sensei agent

# Background standby (FRIDAY): hosts the HUD, listens for the wake word,
# hooks Caps Lock — run it manually, or autostart at login:
uv run sensei-agent standby
uv run sensei-agent hud-autostart on      # off / status also available

# Phone surface: with SENSEI_PHONE_TOKEN set in .env the HUD binds 0.0.0.0 and
# serves /phone/* for the app; the app's Sync button sets the address, and a
# printed code pairs it:
uv run sensei-agent pair-code

# Tests (stdlib unittest — no extra dependency)
.venv/Scripts/python.exe -m unittest discover -s tests -v

# Android unit tests (recipes, trigger caps, fast-lane commands; CI runs them too)
cd android && gradle :app:testDebugUnitTest

# Wake-by-name was dropped on 2026-11-18 by choice: Caps Lock is the trigger.
# The listener and examples/record_wake_samples.py stay in the tree, so training
# a "SENSEI" model (openWakeWord Colab) and dropping it at models/sensei.onnx
# still turns the feature back on.
```

---

## 📄 License

MIT

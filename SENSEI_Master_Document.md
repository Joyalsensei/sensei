# SENSEI — Master Project Document
### "Build me, and I will teach you."
*Last updated: July 2026 | Status: Planning complete, Phase 0 starting*

---

## 1. Vision

SENSEI is not a chatbot with a microphone. It is a **personal AI that operates like an extension of you** — inspired by J.A.R.V.I.S./F.R.I.D.A.Y. from Iron Man, built from scratch as a real engineering project.

**What it feels like when finished:**
- You speak naturally → it responds in a custom voice, not a robot
- It remembers what you told it days ago without you re-explaining
- It doesn't just answer — it *acts* (opens browser tabs, runs tools, monitors your system)
- It speaks up on its own ("Boss, your meeting is in 10 minutes")
- A dark web dashboard with an animated orb shows what it's thinking/doing in real time
- You say "Hey SENSEI" and it wakes up

**What makes this different from a tutorial clone:**
- Every piece is built by you, understood by you, explainable by you
- The memory layer is custom — not a pre-built plugin
- The personality and teaching protocol are yours
- This is a resume artifact that interviewers can ask you to walk through

---

## 2. Core Philosophy — How We're Building This

> **You type every line. You don't copy-paste.**

- Code is explained before you write it, not after
- When something breaks, you sit with the error for 10-15 minutes before asking for help — that debugging muscle is the most valuable thing you'll build
- Each phase must be working and stable before the next one starts
- Ship something every 2 weeks, even if it's small and ugly

**AI Workflow During Build:**
- **Freebuff CLI** (primary) → main code generation tool. Use this for writing actual code session to session. Feed it the master document at the start of every session for context.
- **Claude** → planning, architecture decisions, explaining concepts, debugging, when something breaks and you don't know why
- **GitHub Copilot** → inline code completion inside VS Code (free via Student Pack)
- **Others** (Gemini, Kimi etc.) → supplementary when needed

> ⚠️ DeepSeek can over-engineer things. Always cross-check its solutions against the architecture in this doc. If it suggests something that wasn't in the plan, bring it to Claude first before implementing.

---

## 3. Full Tech Stack

| Layer | Tool | Why |
|---|---|---|
| Audio transport | **LiveKit Cloud** | WebRTC-native, sub-100ms latency, free tier, handles mic/speaker streaming |
| Voice Activity Detection | **Silero VAD** (local, ~10MB) | Detects when you're speaking vs silence, enables interruption handling |
| Speech-to-Text | **Sarvam AI** (primary) | India-friendly, free tier, good Hindi/English. Fallback: Whisper local |
| LLM Brain | **Gemini 2.5 Pro** (free tier) | 15 req/min, ~1500/day free, large context, strong reasoning |
| TTS — short phrases | **KittenTTS** (local, <25MB) | Open source, ONNX-based, runs on CPU. For quick acks: "On it", "Done" |
| TTS — long responses | **Google TTS** | Free, handles longer text without eating ElevenLabs quota |
| TTS — personality/emotion | **ElevenLabs** | Custom voice, warmth, the "SENSEI feels alive" layer. Free tier. |
| MCP Server | **FastMCP (Python)** | Backend tool server, exposes tools to voice agent over SSE |
| Memory — storage | **SQLite** | Local, simple, logs every conversation + extracted facts |
| Memory — retrieval | **ChromaDB** | Vector DB, semantic search over past conversations (~200MB) |
| Backend | **FastAPI** | Serves dashboard + WebSocket for real-time orb/transcript updates |
| Frontend | **HTML/CSS/JS** | Dark theme dashboard, animated orb (Julian-Ivanov GitHub as UI reference) |
| Package manager | **uv** | Fast modern Python package manager |
| Dev environment | **VS Code + WSL** | Write/run code in Linux on Windows |

---

## 4. Architecture — How Everything Connects

```
YOU SPEAK
    │
    ▼
Microphone → LiveKit Cloud (audio stream)
    │
    ▼
Silero VAD (local)
  → detects speech start/end
  → detects if you speak DURING a SENSEI response (interruption)
    │
    ▼
STT: Sarvam AI → text
    │
    ▼
SENSEI ENGINE (Python, runs locally)
  ┌─────────────────────────────────────────┐
  │ 1. Context Assembler                    │
  │    - pulls relevant memories (ChromaDB) │
  │    - adds session history               │
  │    - adds current time/state            │
  │                                         │
  │ 2. Personality Layer                    │
  │    - system prompt with SENSEI persona  │
  │    - tone adapts to context             │
  │                                         │
  │ 3. Prompt Builder                       │
  │    - assembles: system + memory +       │
  │      session + user message             │
  └─────────────────────────────────────────┘
    │
    ▼
Gemini 2.5 Pro (LLM)
  → decides what to say
  → decides which tools to call (if any)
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
  - "On it" →          - get_world_news
    KittenTTS           - open_browser_tabs
  - long answer →       - web_search
    Google TTS          - get_system_info
  - personality →       - calendar, files, etc.
    ElevenLabs
    │
    ▼
Audio → WebSocket → Browser/Web Audio API → YOUR SPEAKERS

PARALLEL — PROACTIVE AGENT (background thread)
  - Time-based alerts ("meeting in 10 min")
  - System monitoring (battery, CPU)
  - Contextual nudges ("You've been coding 4 hours, stretch?")
  - Injects as "system" messages into conversation engine

PARALLEL — MEMORY SYSTEM
  - SQLite: logs all conversations, extracted facts, preferences
  - ChromaDB: vector search ("have we talked about this before?")
  - Emotional context: ("Boss was stressed on Tuesday")
  - Auto-summarizes old conversations to save context space

PARALLEL — DASHBOARD (browser)
  - Animated orb: reacts to voice state (listening/thinking/speaking)
  - Live transcript: what you said + what SENSEI said
  - Memory panel: what SENSEI remembers about you
  - Tool timeline: what tools were called and results
  - Latency metrics: for debugging
```

**MCP Server ↔ Voice Agent communication:** Server-Sent Events (SSE)
**Dashboard ↔ Backend communication:** WebSocket (real-time orb updates)

---

## 5. Build Phases

### Phase 0 — Environment Setup
*Goal: everything installed, accounts created, keys saved*

- [ ] Python 3.11+ and `uv` installed in WSL
- [ ] VS Code + WSL extension configured
- [ ] GitHub repo created: `sensei` under joyalsensei account
- [ ] `.env` + `.gitignore` set up (keys never committed)
- [ ] LiveKit Cloud account → `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`
- [ ] Google AI Studio → Gemini API key
- [ ] Sarvam AI → STT API key
- [ ] ElevenLabs → TTS API key (free tier)
- [ ] GitHub Student Pack active (Copilot free, $200 DigitalOcean credits)

**Done when:** you can run `python --version` in WSL inside VS Code and all keys are in `.env`

---

### Phase 1 — Voice Loop Alive
*Goal: speak → Gemini responds → SENSEI speaks back*

- [ ] Minimal FastMCP server with one fake tool (`get_time`)
- [ ] LiveKit voice agent: mic → Sarvam STT → Gemini → KittenTTS/Google TTS → speaker
- [ ] Agent connects to MCP server over SSE
- [ ] Test via LiveKit Agents Playground

**Done when:** 30-second spoken conversation works without crashing

**What you learn building this:** async Python, WebRTC basics, how STT/TTS APIs work, SSE communication

---

### Phase 2 — SENSEI Does Things (Tools)
*Goal: it doesn't just talk, it acts*

Add one tool at a time, test before adding the next:
- [ ] `get_world_news` — headlines from RSS/news API
- [ ] `open_browser_tabs` — opens relevant URLs when answering research queries (`webbrowser.open()`)
- [ ] `get_system_info` — CPU, battery, disk
- [ ] `web_search` — Tavily or Brave Search API (free tier)
- [ ] `get_weather`, `get_stock_price` — whatever you'd actually ask daily

**Done when:** "what's happening in the world" → SENSEI tells you AND opens news tabs

**What you learn:** MCP tool structure, API integration, how the LLM decides when to call tools

---

### Phase 3 — Memory & Context Awareness
*The real differentiator. The hardest phase.*

- [ ] Log every conversation to SQLite (timestamp, speaker, content)
- [ ] Extract and store durable facts ("Joyal prefers dark mode", "working on SENSEI project")
- [ ] Add ChromaDB embeddings for semantic retrieval
- [ ] Inject relevant memories into prompt before each LLM call
- [ ] Auto-summarize old conversations to manage context window
- [ ] Add emotional context tracking ("seemed stressed when talking about exams")

**Done when:** you mention something on Monday, SENSEI references it unprompted on Friday

**What you learn:** vector databases, embeddings, context window management, prompt engineering

---

### Phase 4 — Agentic Reasoning
*SENSEI thinks before it answers*

- [ ] Interruption handling: VAD detects you speaking during TTS → abort response → re-listen
- [ ] Multi-step tool chaining: "check news then tell me if anything affects Indian markets" → two tool calls, one answer
- [ ] Internal scratchpad: LLM reasons silently before responding (not spoken aloud)
- [ ] Proactive agent loop: background thread that injects alerts/nudges without you triggering them
- [ ] Fallback logic: if Gemini rate-limits → queue + retry

**Done when:** a multi-part request is handled as multiple steps; SENSEI alerts you about something without you asking

**What you learn:** agentic loops, VAD integration, async background threads, prompt chaining

---

### Phase 5 — Breadth (Global Analysis Layer)
*Now you widen what SENSEI knows about*

- [ ] Markets/trading data (Nifty 50, your SIP, BEL tracking)
- [ ] GitHub activity (your own repos, commit streaks)
- [ ] Calendar/schedule awareness
- [ ] College timetable + assignment reminders
- [ ] Personality encoding — system prompt tuning so SENSEI has warmth, wit, adapts tone

---

### Phase 6 — Polish + Resume-Ready
- [ ] Web dashboard: dark theme, animated orb (Julian-Ivanov as UI reference), transcript panel, memory panel, tool timeline. Visual target: Iron Man FRIDAY boot screen aesthetic — dark background, teal/cyan holographic panels, system status indicators, live readouts. Achievable with HTML/CSS/JS Canvas (no 3D suit needed, panels + orb + status cards gets the feel)
- [ ] Wake word: "Hey SENSEI" using Porcupine or OpenWakeWord
- [ ] Clean GitHub README with architecture diagram + demo video embed
- [ ] Record 60-90 second demo video — this is what recruiters actually watch
- [ ] Deploy somewhere persistent (free VPS or always-on machine)

---

## 6. SENSEI Learning Protocol

> *SENSEI teaches you as you build it.*

### Teaching Modes

| Mode | Trigger | What Happens |
|---|---|---|
| **Explain** | You ask "why?" or "how?" | Concept broken down with analogies, links to docs |
| **Guide** | You're stuck on a bug | Leading questions, not direct answers |
| **Deep Dive** | You say "tell me more" | Architecture trade-offs, alternatives, internals |
| **Quiz** | You say "test me" | Questions about what you just built/learned |
| **Contextual** | You build a feature | Automatic explanation of the pattern as you go |

### Curriculum (learn as you build each phase)

**Phase 1 Foundations:**
- WebRTC vs WebSocket — when to use which
- Async Python — why `async/await` matters for real-time
- VAD — how computers detect speech vs silence
- API rate limiting — how to build resilient systems

**Phase 2 Brain:**
- Prompt engineering — why system prompts shape personality
- Vector databases — how ChromaDB "remembers" semantically
- Conversation state machines — how assistants "think" in turns
- Context windows — why LLMs forget, and how to manage it

**Phase 3 Voice:**
- STT architectures — Whisper vs cloud APIs
- TTS synthesis — how neural vocoders work
- Audio streaming — chunks, buffers, latency budgets
- Interruption handling — the hardest problem in voice AI

**Phase 4 Soul:**
- Personality encoding — how to make AI feel warm
- Proactive agents — how to build anticipation
- Memory consolidation — summarization, forgetting, importance scoring
- Tool safety — sandboxing, guardrails, permissions

**Phase 5 Scale (future):**
- Local inference — ONNX, quantization, running models on-device
- Multi-modal — vision, emotion detection
- Distributed systems — if SENSEI runs on multiple devices

---

## 7. Future / Stretch Goals
*(don't touch until v1 is fully working)*

- Audio preprocessing: noise suppression, echo cancellation
- Docker sandbox for safe local code execution
- Model router: auto-fallback if Gemini goes down
- Vision/screen reading: SENSEI sees your screen
- Smart home integration
- Multi-modal emotion detection
- Always-on device (Raspberry Pi or old laptop)
- Multi-user support

---

## 8. Current Status

| Item | Status |
|---|---|
| Project name | ✅ SENSEI |
| Vision defined | ✅ |
| Tech stack finalized | ✅ |
| Architecture designed | ✅ |
| UI reference identified | ✅ Julian-Ivanov GitHub |
| Learning approach set | ✅ Type every line, understand everything |
| GitHub repo | ⏳ Create in Phase 0 |
| GitHub Student Pack | ✅ Approved |
| Any code written | ❌ Not yet |
| Phase 0 | ⏳ Starting now |

---

## 9. Rules — So This Doesn't Die in `shelved/` Again

1. Phase N must be working before Phase N+1 starts. No exceptions.
2. Type the code, don't paste it. Understanding > speed.
3. Sit with errors for 10-15 min before asking for help.
4. One tool/feature at a time in Phase 2+.
5. Commit to GitHub after every working session, even if it's messy.
6. If you haven't touched it in 2 weeks, open the file, read it, write one line. Momentum beats motivation.


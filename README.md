# SENSEI 🧠🎙️

**A voice-activated personal AI assistant** — inspired by J.A.R.V.I.S. and FRIDAY from Iron Man.

SENSEI is a real-time voice assistant that runs on your local machine. Speak naturally, and it listens, thinks, and responds in a warm, human-like voice. It can answer questions, run tools, open browser tabs, and eventually remember everything you've told it.

---

## ✨ Features

- **🎤 Real-time voice conversation** — mic in, voice out, sub-second latency
- **🧠 LLM-powered reasoning** — Groq Llama 3.1 for fast, smart responses
- **🔧 Tool calling** — SENSEI can run tools (get time, search web, open tabs, and more coming)
- **🗣️ Smart TTS routing** — short acknowledgments via local TTS (free), longer responses via ElevenLabs (high-quality)
- **🎯 Interruption support** — speak while SENSEI is talking to cut in
- **🔌 Extensible MCP server** — add new tools easily via FastMCP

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
| Sarvam AI | Speech-to-Text | [sarvam.ai](https://sarvam.ai) |
| Groq | LLM (Llama 3.1) | [groq.com](https://groq.com) |
| ElevenLabs | Text-to-Speech | [elevenlabs.io](https://elevenlabs.io) |

### Run

```bash
# Start the voice agent (console mode for testing)
# The MCP tool server auto-starts in-process — one command is all you need
uv run sensei-agent console
```

Once running, speak to SENSEI and it will respond. Say *"Good to have you back, boss."*

> **Power users:** you can run the tool server as a separate process instead —
> start `uv run sensei-server` in another terminal first, then start the agent.
> The agent detects the running server and connects to it.

---

## 🏗️ Architecture

```
Mic → LiveKit (WebRTC) → Silero VAD → Sarvam STT → Groq LLM → ElevenLabs TTS → Speaker
                                                                        │
                                                                   FastMCP Server
                                                                   (tools: get_time, etc.)
```

All components run locally. Audio streams through LiveKit Cloud for WebRTC transport.

---

## 📁 Project Structure

```
sensei/
├── src/sensei/
│   ├── __main__.py       # CLI entry points
│   ├── config.py         # API key management
│   ├── mcp_server.py     # FastMCP tool server
│   ├── mcp_client.py     # MCP client integration
│   ├── voice_agent.py    # Voice pipeline (STT → LLM → TTS)
│   └── tts_manager.py    # Smart TTS routing engine
├── pyproject.toml        # Project config & dependencies
└── SENSEI_Master_Document.md  # Full architecture & roadmap
```

---

## 🗺️ Roadmap

| Phase | Status |
|-------|--------|
| **0 — Environment Setup** | ✅ Complete |
| **1 — Voice Loop Alive** | ✅ Complete |
| **2 — Tools & Actions** | ⬅️ In progress |
| **3 — Memory & Context** | 🔜 Next |
| **4 — Agentic Reasoning** | 🔜 Planned |
| **5 — Dashboard & Polish** | 🔜 Planned |

---

## 🛠️ Development

```bash
# Run in console mode (no LiveKit Cloud needed)
uv run sensei-agent console

# Run MCP server standalone
uv run sensei-server

# Run as Python module
python -m sensei server
python -m sensei agent
```

---

## 📄 License

MIT

# SENSEI — Architecture

Diagrams for the system as it exists in code, not as it was planned. Where this
file and the code disagree, the code wins.

---

## 1. Component map

```mermaid
flowchart LR
    subgraph Laptop["Laptop (Windows, Python)"]
        VAD[Silero VAD] --> STT["Groq Whisper<br/>FallbackSTT"]
        STT --> LLM["QuotaGuardLLM<br/>Gemini → Groq → local"]
        LLM --> TTS["Voice ladder<br/>jane / Edge → ElevenLabs → Kokoro → SAPI5"]
        LLM --> MCP["FastMCP<br/>63 tools"]
        LLM --> MEM[("SQLite<br/>conversation + facts")]
        STANDBY["standby.py<br/>modes + Caps Lock"] --> AGENT["voice_agent"]
        HUD["HUD / control room :8090"] -->|WebSocket| MEM
        RELAY["/phone/* surface<br/>token guarded"] --> MCP
        RELAY --> MEM
        ORB["orb_window.py<br/>always-on-top"] -->|reads state file| HUDSTATE[("sensei_hud_state.json")]
        STANDBY --> HUDSTATE
    end

    subgraph Phone["Phone (Android, Kotlin)"]
        PSTT[Android STT] --> BRAIN["PhoneBrain<br/>Groq → Gemini → OpenRouter"]
        BRAIN --> PTOOLS["30 phone tools"]
        BRAIN --> PC["pc_* relay tools"]
        BRAIN --> PMEM[("SQLite<br/>memories + outbox + notes")]
        BRAIN --> RECIPES["Recipe runner<br/>AccessibilityService"]
        CHECK["CheckIn / UnlockReceiver"] --> NOTIF[notification]
        CHECK --> PMEM
        SYNC["SyncClient"] --> PMEM
    end

    PC -->|"tailnet HTTPS/HTTP<br/>x-sensei-token"| RELAY
    SYNC -->|"facts both ways"| RELAY
    LLM -.->|"web"| CLOUD[(LiveKit / Gemini / Groq / OpenRouter)]
    BRAIN -.->|"web"| CLOUD
```

---

## 2. One voice turn

```mermaid
sequenceDiagram
    participant U as You
    participant LK as LiveKit
    participant V as Silero VAD
    participant S as STT (Groq rotation)
    participant G as QuotaGuardLLM
    participant T as Tools (MCP)
    participant Vc as TTS ladder

    U->>LK: speech
    LK->>V: audio frames
    V->>S: utterance end detected
    S->>G: transcript
    G->>T: function call (silent)
    T-->>G: result
    G-->>Vc: streamed sentences
    Vc-->>U: first audio ≈ 300–500 ms
    Note over V,G: 429 / 503 / 504 → next model<br/>404 / daily quota → parked for the session
```

Spanning the whole turn: `hud_state.publish_event` updates the orb, and
`traces.py` records latency, model and tool activity.

---

## 3. Fallback ladders

```mermaid
flowchart TD
    A[Turn arrives] --> B{primary Gemini model}
    B -->|ok| Z[Answer]
    B -->|"429 / 503 / 504"| C[next Gemini model<br/>cool the failed one]
    C -->|all cooling| D[Groq Llama chain]
    D -->|exhausted| E[OpenRouter free models<br/>phone only]
    E -->|exhausted| F["local OpenAI-compatible<br/>Ollama / LM Studio"]
    F -->|absent| G[spoken fallback line]
    C -->|ok| Z
    D -->|ok| Z
    E -->|ok| Z
    F -->|ok| Z
```

| Failure | Classification | What happens |
|---|---|---|
| 429 per-minute | quota | model cools ~60 s, rotation continues |
| 429 daily budget | daily quota | model parked for the session (`∞`) |
| 404 renamed model | dead | parked for the session |
| 503 / 504 | busy / timeout | rotate, cool briefly, model returns |
| thought signature missing | request shape | rotate without parking |
| context overflow | conversation | rotate past the smaller model |
| every tier spent | exhaustion | she says so in character, never silence |

---

## 4. Phone brain and the relay

```mermaid
flowchart LR
    MIC[Android STT] --> B[PhoneBrain]
    B --> Q{quick action?}
    Q -->|yes| ACT[dial / open app]
    Q -->|no| P["provider chain<br/>Groq → Gemini → OpenRouter"]
    P --> CALL{tool call}
    CALL -->|phone tool| LOCAL[30 local tools]
    CALL -->|"pc_* or pc_find_tools"| RELAYX["/phone/tool"]
    RELAYX --> LAPTOP[MCP tool]
    LAPTOP --> RELAYX
    RELAYX --> B
    LOCAL --> B
    B --> VOICE[TTS / Gemini voices]
    B --> HIST[history trim<br/>6k chars]
```

The laptop's full catalogue is fetched once per sync from `/phone/tools` and
registered as `pc_*`. Twelve common tools ride in every prompt;
`pc_find_tools` discovers the rest by description on demand.

---

## 5. Memory sync

```mermaid
sequenceDiagram
    participant P as Phone (SQLite)
    participant L as Laptop (SQLite)

    P->>P: remember(fact) → memories + outbox
    P->>L: POST /phone/sync {pushes}
    L->>L: add_fact() → dedupe / correct in place
    L-->>P: {npushed, nnotes, facts[]}
    P->>P: ackPushes() → outbox rows deleted
    P->>P: mergePulled() → replace synced=1 mirror

    Note over P: laptop asleep? outbox keeps every write<br/>until it answers. Throttled to once a minute.
```

`untrusted` facts are never exported, so the phone prompt can never receive
content the laptop marked as not-for-prompt.

---

## 6. A recipe run (in-app automation)

```mermaid
sequenceDiagram
    participant U as You
    participant B as PhoneBrain
    participant R as RecipeStore
    participant A as AutomationRunner
    participant S as AccessibilityService

    U->>B: "message Mum that I'll be late"
    B->>R: find("message_mum")
    R-->>B: recipe + {{message}}
    B->>A: run(message=…, confirm="")
    A-->>B: "that one can send — need a yes"
    B-->>U: asks for confirmation
    U->>B: "yes"
    B->>A: run(message=…, confirm="yes")
    A->>S: open WhatsApp, tap "Search", type, tap "Send"
    S-->>B: "Done — Message Mum on WhatsApp."
```

Rules enforced in code, not by the prompt:

- Recipes are read from `assets/recipes.json`; the model cannot author one.
- Step types are an allowlist (`wait`, `tap`, `type`, `send`, `back`, `home`,
  `scroll`), capped at 24 steps.
- `destructive` recipes refuse to run without an explicit confirmation.
- A missing label aborts and reports which step failed; nothing nearby is
  tapped "just in case".

---

## 7. Proactivity

```mermaid
flowchart LR
    CLOCK[AlarmManager<br/>daily check-in] --> Q1["question from a stored fact"]
    UNLOCK[USER_PRESENT] --> GATE{rules}
    GATE -->|"off / quiet hours / 2 today / <4 h gap / 2 ignored"| SILENT[stay silent]
    GATE -->|ok| Q1
    Q1 --> N[notification]
    N -->|open| TALK[Talk button in the app]
    REMIND[Reminder alarms] --> N
```

Both paths are notification-first: a phone in a pocket should have the question
waiting, and speaking to someone on unlock (in public, unasked) is worse than a
quiet card on the lock screen.

---

## 8. Where state lives

| File | Owner | Purpose |
|---|---|---|
| `Documents/sensei_notes/sensei_memory.db` | laptop | conversations, facts, traces |
| `Documents/sensei_notes/sensei_hud_state.json` | agent / standby | what she's doing now (orb + HUD) |
| `Documents/sensei_notes/sensei_end_request.json` | agent | why a session ended (quiet vs ambient) |
| `Documents/sensei_notes/reminders.json` | laptop | reminders |
| `sensei_phone.db` (app-private) | phone | memories, outbox, notes, reminders |
| app `SharedPreferences` | phone | check-in time, triggered-question caps, keys |

---

## 9. Request cost per turn

The free tiers are why this works at all, so the budget is architecture:

| Path | Carried per turn |
|---|---|
| Laptop prompt | base persona + `persona_block` (~1.4 KB) + memory digest + skills menu |
| Phone prompt | base prompt + persona block + reach paragraph + 8 facts + 12 `pc_*` declarations |
| Phone tool discovery | `pc_find_tools` on demand, 6 hits max |
| Memory extraction | one cheap model call after the turn, off the voice loop |

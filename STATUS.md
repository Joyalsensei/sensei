# SENSEI — Status

The honest state of the project: what works, what doesn't, what's next, and how
to check each claim yourself. Updated **2026-11-17**, phone build **0.29.0**.

Where this file and the code disagree, the code wins.

---

## Where it stands

| Area | State | Confidence |
|---|---|---|
| Laptop voice loop (STT → LLM → TTS) | Working, in daily use | High — you use it |
| 63 laptop tools | Working | High |
| Quota survival (Gemini rotation, Groq STT rotation) | Working | High — fixes came from live 429 logs |
| Memory (SQLite facts + extraction) | Working (v1, keyword recall) | Medium |
| HUD / control room at :8090 | Working | High |
| Standby, Caps Lock, mic handoff | Working | High |
| Wake-by-name ("Hey SENSEI") | Wired, **model not trained** | n/a — off until trained |
| Phone app 0.29.0 | Built, installable | **Medium** — I have never seen it run |
| Phone ↔ laptop relay + memory sync | Implemented, laptop side verified | Low until you sync once |
| Python tests (`tests/`, stdlib unittest) | Pairing, `/phone/pair`, relay refusals, sync merge | Medium |
| Daily check-in (she asks first) | Built, not yet run on a device | Low |

Overall: **~85% for daily use, ~70% against the original plan.** The shortfall is
proof (on-device testing, tests) and polish (persona tuning, demo video), not
features.

---

## Done

### Laptop (Python, ~14.5k lines)

- **Voice loop** — LiveKit WebRTC transport, Silero VAD, interruption handling,
  sentence-level streaming so she starts talking before the answer is finished.
- **LLM survival** — `QuotaGuardLLM`: 6-model Gemini chain + Groq cross-provider
  fallback, rotates on 429/404/504, parks spent models until their window
  resets, and finally falls through to any OpenAI-compatible local server.
- **STT survival** — `FallbackSTT` rotates three Groq Whisper models; a
  RAM-gated local faster-whisper tier; a phrase cache so repeats skip the API.
- **TTS ladder** — PocketTTS "jane" (local) → EdgeTTS → ElevenLabs → Kokoro →
  SAPI5, with anti-stutter chunk streaming.
- **63 tools** across web/browser, weather, finance, calendar, desktop control,
  system, media, productivity, reminders, scheduler, skills, memory, sessions,
  breadth (markets/GitHub), and utility tiers.
- **Memory** — SQLite conversation log + durable facts, background fact
  extraction with trust levels, auto-compaction, wake-word-safe prompts.
- **Proactive agent** — watchlist and reminder nudges; ambient voice in standby.
- **HUD** — dark control room with orb states, pipeline stages, per-turn traces,
  today/next-up panels, scenes (Focus, Study, Good night), live WebSocket events.
- **Standby** — autostart at login, ambient/session/quiet modes, Caps Lock talk
  toggle with LED, agent spawn/kill with mic handoff, singleton lock, idle
  watchdog, crash-to-red-orb.
- **Traces** — per-turn latency, model, tool activity in SQLite, `/api/traces`.
- **Phone surface** — token-guarded `/phone/health`, `/phone/tools`,
  `/phone/tool`, `/phone/turn`, `/phone/sync`, plus `/phone/pair` (below).
- **Pairing** — `sensei-agent pair-code` prints a 6-digit code (5-minute life,
  single use); the phone redeems it for the token instead of you copying a
  32-character secret across machines.

### Phone (Kotlin, ~7k lines, 0.29.0)

- **Own brain** — Groq → Gemini → OpenRouter in that order, multi-key per
  field, 3-minute cooldown on a spent key, 512-token answers, size-capped
  history. OpenRouter discovers free tool-capable models at runtime.
- **26 phone tools** — memory, notes, timers, alarms, reminders, calendar,
  volume, media, flashlight, app launch, contacts/dial, settings, weather, web
  search, directions, device status, morning briefing.
- **Every laptop tool** — the laptop's catalogue arrives on `/phone/tools` and
  is registered as `pc_*`; 12 ride in every prompt, `pc_find_tools` finds the
  rest. Prompt cost per turn: 20.6 KB → 2.5 KB.
- **Shared memory** — one fact store, two machines, throttled sync, outbox so
  nothing is lost while the laptop sleeps.
- **Reminders that ring** — exact alarms where Android permits, an honest
  inexact fallback where it doesn't, re-armed on boot and after updates.
- **UI** — bubble transcript, orb states (idle/listening/thinking/speaking),
  edge-to-edge insets, keyboard-aware layout, 44dp header buttons.
- **Bugs found and killed** — reminders blocked by missing exact-alarm
  permission; header under the status bar; input under the keyboard; Gemini 3
  rejecting tool turns because `thoughtSignature` wasn't echoed; the transcript
  scroller stealing focus so typing went nowhere.
- **Daily check-in** — she asks the first question once a day, built from a fact
  the user actually gave her, with quiet hours (9 pm–8 am) and silence after two
  ignored in a row. No API call: it works with no signal and no quota.
- **Pairing** — a six-digit code traded for the token, so the secret never
  crosses a phone keyboard.

---

## Not done

Ordered by what's worth doing next, not by what's easiest.

| # | Item | Why it matters | Size | Who |
|---|---|---|---|---|
| 1 | **Install 0.29.0 and confirm typing + `pc_*` tools on the device** | Every Android fix so far is reasoned from source. One real pass converts "should work" into "works" | 5 min | you |
| 2 | **Restart the laptop's `console`/`standby`** | A dashboard from a previous session is running old code and answers `/phone/tools` with 404, so the relay looks broken | 1 command | you |
| 3 | **Train the "SENSEI" wake model** | The only missing piece of "she wakes when you say her name". `examples/record_wake_samples.py` prepares the samples; the training is a ~1 h openWakeWord Colab job | ~1 h | you |
| 4 | **Grow the test suite** | Quota rotation, memory extraction and the Android brain have no regression net. `tests/` now covers pairing, the pair endpoint, relay refusals and the sync merge | days | me |
| 5 | **Personality tuning** | She answers correctly but not *characteristically*. Time-of-day warmth, brevity rules per context, and remembering your phrasing are prompt work with tests behind it | days | me |
| 6 | **In-app automation (see below)** | "Open the app and do the thing I said" — needs an accessibility-based macro runner, and needs a design that can't guess | 3–5 days | me |
| 7 | **She speaks first — the rest of it** | The scheduled memory-based check-in is built (one a day, quiet hours, silent after two ignored). Still missing: questions triggered by unlock/arrival, and always-listening | 1–2 days | me |
| 8 | **Always-on-top orb window** | The HUD is still a browser tab. A frameless always-on-top orb is the FRIDAY look | 1 day | me |
| 9 | **Architecture diagram + demo video** | The "resume-ready" layer. README diagrams are ASCII today | 1 day | both |
| 10 | **Semantic memory (vectors)** | Keyword recall misses paraphrases. Deliberately deferred on a 4 GB laptop | 1 day | me |
| 11 | **ElevenLabs tier** | A key in `.env` was rejected by the server, so that tier is dead weight | 5 min | you |

---

## Open design questions

### "Can she open an app and do the thing I say, without causing trouble?"

Yes, three ways, in ascending order of risk:

1. **Intents (what the phone does today).** `open_app`, `set_alarm`, `add_calendar_event`,
   `call_contact` hand the job to the app that owns it. Nothing can misfire,
   because the target app does the work. This is why the phone is safe today —
   and why she can't tap through a checkout.
2. **Accessibility-service macros (deterministic).** A recorded, named recipe —
   open WhatsApp → search "Mum" → type the message → tap send — replayed step by
   step. The model's only job is choosing *which recipe* and filling blanks, never
   improvising taps. This is the "does only what I tell it" property you asked
   for, and it is buildable. Risks: brittle when a screen changes, needs the
   accessibility permission (a scary-looking grant), and cannot be tested without
   your device.
3. **Vision-driven tapping (an agent that looks at the screen).** Powerful,
   unverifiable, and it will eventually tap the wrong thing. **Not recommended**
   for anything involving money, messages or settings.

The honest recommendation: **recipes, not autonomy.** Add a `recipes/` folder of
named step lists, let the model pick by name, and make every destructive step
(send, pay, delete) require your spoken confirmation. That gives the capability
without the class of failure you're worried about.

### "She initiates today — can she ask me things?"

Today every turn starts with you, apart from reminders and the morning briefing
which are timers, not curiosity. What's needed:

- **Scheduled check-ins (built).** A daily alarm speaks a *question* built from a
  stored fact ("You said you'd finish the report — how's it going?"), inside
  quiet hours, silent after two ignored in a row. Set by voice: "ask me how the
  report's going every evening at seven" (tool `set_check_in`).
- **Triggered questions (medium).** On unlock, on arriving home, after a meeting
  ends: a question is drafted from memory and posted as a notification with a
  Talk button. No always-on mic needed.
- **True "she's listening for her name" (needs the trained model + a foreground
  service).** Battery cost, and Android kills background mics aggressively; this
  is the last 10% that costs the most.

The trade-off is worth stating plainly: a system that asks you things unasked is
the difference between an assistant and a tool — and it is also how an assistant
becomes annoying. Check-ins should be limited (one a day by default), quiet
hours aware, and silent if you ignore two in a row.

---

## Decided against

- **A local LLM on the phone** (Gemma 3 1B / llama.cpp apps). Dropped on
  2026-11-17: a phone-sized model chats but calls tools unreliably, and tools are
  what SENSEI *is*. It would cost ~1 GB, 1–2% battery a minute and a warm phone to
  replace a free cloud model that works. Revisit only for genuine multi-day
  offline use.
- **Semantic/vector memory for now** — RAM on the 4 GB laptop; keyword recall is
  good enough at this scale.
- **Autonomous screen-tapping** — see above.

---

## How to verify each claim

```bash
# Laptop up, HUD reachable
curl -s http://127.0.0.1:8090/api/state | head -c 300

# Phone surface is live and the token matches (x-sensei-token required)
curl -s -H "x-sensei-token: $SENSEI_PHONE_TOKEN" http://127.0.0.1:8090/phone/health

# The relay's catalogue — should report 63 tools, not 404
curl -s -H "x-sensei-token: $SENSEI_PHONE_TOKEN" http://127.0.0.1:8090/phone/tools | head -c 200

# Pairing: print a code, redeem it within 5 minutes
uv run sensei-agent pair-code

# Tests (stdlib, no pytest needed)
.venv/Scripts/python.exe -m unittest discover -s tests -v
```

On the phone: the first transcript line prints the version (should read
**v0.27.0**), the chip should turn `PC` after a sync, and the status line should
report the laptop's tool count.

---

## Known risks

1. **No on-device verification history.** Every Android change was compiled in CI
   and reasoned from the framework source. That is how five real bugs survived to
   the device before you found them.
2. **Free tiers are the floor.** Per key, per model. When everything is spent she
   says so — but a bad day of usage still ends in silence. A paid top-up on the
   OpenRouter key is the permanent fix.
3. **The laptop is a single point of failure** for `pc_*` tools and sync. Asleep,
   the phone degrades honestly but loses most of its capability.
4. **No tests on the relay or the sync merge** — the two places where a bug
   silently loses data rather than erroring.
5. **Old dashboard processes.** `console`/`standby` must be restarted after a pull,
   or the phone talks to last week's endpoints.

---

## Document map

| File | What it answers |
|---|---|
| `README.md` | What SENSEI is, how to run it, feature list |
| `STATUS.md` (this file) | What's done, what's next, open design questions |
| `SENSEI_Master_Document.md` | Architecture, tech stack, phases, key files |
| `android/README.md` | The phone app: setup, tools, limits, file map |
| `FUTURE_PLANS.md` | Dated strategy save point (2026-08-14) |
| `SESSION_NOTES.md` | Running engineering log |
| `FRIDAY_STEPS_1_2_DESIGN.md` | Standby + wake-word design |

---

## Recent history

| Version | What landed |
|---|---|
| 0.20.0 | Bubble transcript |
| 0.21.0 | Orb states (idle/listening/thinking/speaking) |
| 0.22.0 | Edge-to-edge insets, keyboard lift, exact-alarm permission |
| 0.23.0 | Laptop tool catalogue relay (`pc_*`) |
| 0.24.0 | Cheaper turns: lazy laptop tools, history cap, multi-key rotation |
| 0.25.0 | OpenRouter as a third free provider, with live model discovery |
| 0.26.0 | Gemini `thoughtSignature` echo (tool turns stopped being refused) |
| 0.27.0 | Transcript scroller stopped stealing focus (typing worked again) |

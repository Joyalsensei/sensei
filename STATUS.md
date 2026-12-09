# SENSEI — Status

The honest state of the project: what works, what doesn't, what's next, and how to check each claim yourself. Updated **2026-11-21**, phone build **0.32.0**.

Where this file and the code disagree, the code wins.

---

## Where it stands

| Area | State | Confidence |
|---|---|---|
| Laptop voice loop (STT → LLM → TTS) | Working, in daily use | High — you use it |
| 64 laptop tools | Working | High |
| Quota survival (Gemini rotation, Groq STT rotation) | Working | High — fixes came from live 429 logs |
| Memory (SQLite facts + extraction) | Working (v1, keyword recall) | Medium |
| HUD / control room at :8090 | Working — orb, pipeline, agenda, memory review | High |
| Standby, Caps Lock, mic handoff | Working | High |
| Wake-by-name ("Hey SENSEI") | **Dropped 2026-11-18** — Caps Lock is the trigger | High |
| Phone app 0.32.0 | Built, installable | **Medium** — I have never seen it run |
| Phone ↔ laptop relay + memory sync | Implemented, laptop side verified | Low until you sync once |
| Personality (time-of-day tone, brevity, phrasing) | Built, tested | Medium |
| Python tests (`tests/`, stdlib unittest) | Persona, quota classification, memory extraction, scheduler/cron, pairing, `/phone/pair`, relay refusals, sync merge, orb mapping, memory review, HUD route auth, doccheck | Medium — 14 files, 166 cases, run in CI |
| Daily check-in + unlock questions (incl. after-meeting) | Built, not yet run on a device | Low |
| Automation recipes | 8 recipes (WhatsApp ×2, Telegram, YouTube, Spotify, Netflix, Instagram, Maps), **never run on hardware** | Low until you grant accessibility |
| Android unit tests | Recipe parser, safety gate, trigger caps, question choice, fast-lane commands (58 JVM cases) | Medium — CI runs them; the four new 0.32.0 cases have not run on this machine |
| Always-on-top orb (`sensei-agent orb`) | Built | Medium — Tkinter, no new dependency |

Overall: **~90% for daily use, ~85% against the original plan.** The shortfall is
now proof, not features: nothing added in this round has run on a real phone, and
the Android side still has no test suite.

---

## Done

### 2026-12-09 — forgetting one fact, and a plan that doesn't wait for the phone

- **The HUD is no longer a side door** — `SENSEI_PHONE_TOKEN` binds the dashboard
  to `0.0.0.0` (the phone needs it), and until today every non-`/phone` route
  answered anyone who could reach the port: the conversation, the facts, the
  agenda, and `/api/command` to speak as SENSEI or end the session. They all
  take one rule now — loopback, or the phone token — checked *before* a command
  is dispatched, and `/ws` refuses the handshake (code 1008) before it sends a
  snapshot. The served page is loopback, so the normal HUD is unchanged. Token
  comparison is `secrets.compare_digest`, and the "the phone sent 35
  characters" message is gone because it was a free oracle for anyone probing
  the port. 14 tests in `tests/test_hud_auth.py` cover every route both ways, a
  refused command that never reaches the handler, and the socket.
- **Pairing is one-use under a race now** — redeeming read the file, compared the
  code, then unlinked it, so two requests carrying the right code could both
  pass the compare and both be handed the token. Redemption runs under a
  `phone_pair.json.lock` file (`msvcrt` on Windows, `fcntl` elsewhere). An
  atomic rename was tried first and rejected on evidence: a measured race had
  **both** concurrent renames of one file report success on Windows. Three tests
  in `tests/test_pairing.py` cover two simultaneous right codes, the leftover
  file set, and a wrong guess that must not eat the code.
- **Doccheck** — `tests/test_doccheck.py` fails when a doc's "N tools" is not
  `len(phone_tools.catalog())`, when the newest phone version anywhere in the
  current docs is not the `versionName` in `app/build.gradle.kts`, or when
  `android/README.md` stops naming the current build. The audit and
  `SESSION_NOTES.md` are exempt: they are dated snapshots, so quoting a stale
  tool count or an older build is part of what they are.
- **The Python suite is a gate** — `.github/workflows/tests.yml` runs
  `uv sync --frozen`, `compileall` and the 159 tests on every push that touches
  `src/` or `tests/`. It runs on `windows-latest` on purpose: several tool
  modules import `pycaw` / `pygetwindow` / `pyautogui` at load time, so a Linux
  runner would fail the >40-tool catalogue test for a reason unrelated to the
  change.
- **`forget_memory`** — the other half of memory correctness. Storing already
  deduped and let corrections win, but a single wrong fact could only be
  removed by wiping everything. Matching is loose (exact wording wins, then a
  phrase inside the fact, then shared words) and a tie between two equally good
  memories is refused with both listed, because deleting the wrong one silently
  is worse than asking. `match_facts` and `delete_fact` live in
  `memory_store.py` so the rule is testable without the MCP layer; 10 tests in
  `tests/test_memory_forget.py` cover the winner cases, the refusal, stopword
  queries, untrusted facts and a double delete. It reaches the phone for free
  as `pc_forget_memory` through the relay catalogue (64 tools now).
- **Memory review in the HUD** — a "WHAT I KNOW" panel lists every fact with its
  category (and an `unverified` tag for anything extracted from text that looked
  like an injection), with inline **edit** and a confirm-gated **forget** per row.
  `PUT /api/memory/{id}` edits in place through `memory_store.update_fact`, so an
  edit keeps the row's id, trust and usage count and cannot rewrite a *different*
  near-duplicate — which is the bug people would notice. `DELETE /api/memory/{id}`
  and `GET /api/memory` complete it. Writes are accepted only from the machine
  running SENSEI, or from a tailnet client carrying `SENSEI_PHONE_TOKEN`, so the
  panel never becomes a way to edit memories over the network. 13 tests in
  `tests/test_memory_api.py` cover see / edit / forget, the "already gone" 404s,
  blanks and overlong text, and all three access cases.
- **Plan** — `FUTURE_PLANS.md` section 0 (2026-12-09) now orders the work. The
  device is not a gate: anything whose logic is pure gets tested here or in CI,
  and the laptop-side features that the phone consumes over HTTP move first.

### 2026-11-18 — the six-item round

- **Personality** — `persona.py` appends a time-band block (late night → night)
  with brevity, phrasing and no-filler rules to the laptop prompt; the phone has
  a shorter twin in `brain/Persona.kt`. Tests pin the bands and the rules;
  `SENSEI_PERSONA=off` disables it.
- **Tests** — three new suites: `test_persona.py`, `test_llm_guard.py` (quota /
  busy / dead / overflow classification and cooldowns) and `test_orb_window.py`
  (state → colour, stale file → offline), alongside the existing pairing, relay
  and sync tests.
- **More coverage** — `test_memory_extractor.py` (fact-line parsing, injection
  trust, submit gates, per-fact failures) and `test_scheduler.py` (cron
  arithmetic, interval no-burst, once/disable, store housekeeping) — the
  scheduler tests found a real bug: Sunday written as `7` never fired.
- **Android unit tests** — `android/app/src/test/`: 54 cases over the recipe
  parser (allowlist, placeholders, step cap, refusals), the automation safety
  gate (accessibility, confirmation, blanks), the trigger caps, the choice
  between a just-ended meeting and a stored fact, and the fast-lane matcher
  for timers, alarms, reminders, app launches, volume, torch and playback. The rules were pulled into
  pure objects (`TriggerRules`, `TriggerQuestion`, `AutomationGate`) so they run
  on a plain JVM; `android-apk` runs `:app:testDebugUnitTest` before the APK.
- **Unlock questions** — `TriggeredQuestions.kt` + `UnlockReceiver.kt`: a fact-
  based question on unlock, 4 h apart, twice a day, quiet hours, silent after two
  ignored, notification only. A meeting that just ended outranks the stored
  fact ("how did the stand-up go?"). `set_triggered_questions` turns it off by voice.
- **Orb** — `sensei-agent orb`: frameless, always-on-top, drag to move, click to
  open the HUD, colour from the state file, stale state reads as offline.
- **Recipes** — `automation/`: allowlisted steps from `assets/recipes.json`
  replayed by an accessibility service, with a confirmation gate on destructive
  recipes. Tools: `list_recipes`, `run_recipe`. Eight shipped: WhatsApp (Mum +
  any contact), Telegram, YouTube, Spotify, Netflix, Instagram, Maps directions.
- **Docs** — `docs/ARCHITECTURE.md` (Mermaid: components, turn sequence,
  ladders, relay, sync, recipes) and `docs/DEMO_SCRIPT.md` (shot-by-shot).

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
- **64 tools** across web/browser, weather, finance, calendar, desktop control,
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

### Phone (Kotlin, ~8k lines, 0.32.0)

- **Own brain** — Groq → Gemini → OpenRouter in that order, multi-key per
  field, 3-minute cooldown on a spent key, 512-token answers, size-capped
  history. OpenRouter discovers free tool-capable models at runtime.
- **30 phone tools** — memory, notes, timers, alarms, reminders, calendar,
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

**Track A of the 2026-12-09 audit is closed**: the HUD's read and control routes require loopback or
the phone token, the Python suite runs in CI, pairing redemption is serialised, and a doccheck test
pins the documented tool counts and phone version. The audit's Tracks B and C are what remains —
[`docs/AUDIT_2026-12-09.md`](docs/AUDIT_2026-12-09.md).

| # | Item | Why it matters | Size | Who |
|---|---|---|---|---|
| 1 | **Install 0.32.0 and run the new features once** | Typing and `pc_*` are confirmed, but unlock questions, recipes and the accessibility grant have never run on hardware. One pass converts "should work" into "works". **Blocked 2026-12-09 — no install path right now**, so it is parked, not gating: pure logic gets tested, and laptop-side features come first | 10 min | you |
| 2 | **Restart the laptop's `console`/`standby`** | A dashboard from a previous session answers `/phone/tools` with 404, so the relay looks broken while the code is fine | 1 command | you |
| 3 | **Grant accessibility (Settings → Accessibility → SENSEI)** | Without it `run_recipe` honestly refuses; with it, recipes are live | 1 min | you |
| 4 | **Record the demo video** | The shot list is written (`docs/DEMO_SCRIPT.md`); the recording needs your screen, voice and phone | ~1 h | you |
| 5 | **Android tests, the rest** | 58 plain-JVM tests cover the recipe parser, the automation safety gate, the trigger caps, the question choice and the fast-lane parser, and run in CI. The turn logic added in 0.32.0 (`LlmChain` ordering, budgets, stall classification) is the most consequential untested code in the app; the receivers, UI and accessibility runner still have none either | days | me |
| 6 | **Semantic memory (vectors)** | Keyword recall misses paraphrases. Deliberately deferred on a 4 GB laptop | 1 day | me |
| 7 | **ElevenLabs tier** | A key in `.env` was rejected by the server, so that tier is dead weight | 5 min | you |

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

**Built 2026-11-18 — recipes, not autonomy.** `android/.../automation/` reads
named step lists from `assets/recipes.json`; the model picks one and fills its
blanks, never improvising a tap, and every destructive step (send, pay, delete)
refuses to run without your spoken confirmation. Still open: more recipes, and
running one on the device.

### "She initiates today — can she ask me things?"

Today every turn starts with you, apart from reminders and the morning briefing
which are timers, not curiosity. What's needed:

- **Scheduled check-ins (built).** A daily alarm speaks a *question* built from a
  stored fact ("You said you'd finish the report — how's it going?"), inside
  quiet hours, silent after two ignored in a row. Set by voice: "ask me how the
  report's going every evening at seven" (tool `set_check_in`).
- **Triggered questions (built 2026-11-18, unlock only).** On unlock a question
  is drafted from memory and posted as a notification — capped, quiet-hours
  aware, silent after two ignored, and prefers a meeting that just ended over a
  stored fact. Still open: **arriving home** (needs location).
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
- **Wake-by-name ("Hey SENSEI")** — dropped 2026-11-18 by the user's own call.
  The listener and sample recorder stay in the tree and degrade gracefully, but
  Caps Lock is the trigger and the model will not be trained.

---

## How to verify each claim

```bash
# Laptop up, HUD reachable
curl -s http://127.0.0.1:8090/api/state | head -c 300

# Phone surface is live and the token matches (x-sensei-token required)
curl -s -H "x-sensei-token: $SENSEI_PHONE_TOKEN" http://127.0.0.1:8090/phone/health

# The relay's catalogue — should report 64 tools, not 404
curl -s -H "x-sensei-token: $SENSEI_PHONE_TOKEN" http://127.0.0.1:8090/phone/tools | head -c 200

# Pairing: print a code, redeem it within 5 minutes
uv run sensei-agent pair-code

# Tests (stdlib, no pytest needed)
.venv/Scripts/python.exe -m unittest discover -s tests -v

# The orb window (state-file driven, no server needed)
uv run sensei-agent orb
```

On the phone: the first transcript line prints the version (should read
**v0.32.0**), the chip should turn `PC` after a sync, and the status line should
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
4. **The relay and sync are tested against fakes, not a phone** —
   `tests/test_phone_relay_endpoint.py` covers the refusals and
   `tests/test_phone_sync.py` the merge, but nothing has run them against a real
   device's clock, retries or half-finished outbox. These are the two places
   where a bug loses data quietly instead of erroring.
5. **Old dashboard processes.** `console`/`standby` must be restarted after a pull,
   or the phone talks to last week's endpoints.
6. **The HUD answers this machine only.** With `SENSEI_PHONE_TOKEN` set the dashboard still binds
`0.0.0.0` (the phone needs it), but every read, control and socket route now requires loopback or
the token (fixed 2026-12-09, audit F1). Opening the control room *from another device's browser*
therefore shows an empty page, because the page does not attach the token — by design: it is the
control room for the machine running SENSEI, not a second client.

---

## Document map

| File | What it answers |
|---|---|
| `README.md` | What SENSEI is, how to run it, feature list |
| `STATUS.md` (this file) | What's done, what's next, open design questions |
| `SENSEI_Master_Document.md` | Architecture, tech stack, phases, key files |
| `android/README.md` | The phone app: setup, tools, limits, file map |
| `FUTURE_PLANS.md` | Dated strategy save points (2026-08-14, and 2026-12-09 which is the current plan) |
| `docs/AUDIT_2026-12-09.md` | The code and product audit: findings with evidence, and the three-track plan |
| `SESSION_NOTES.md` | Running engineering log |
| `FRIDAY_STEPS_1_2_DESIGN.md` | Standby + wake-word design |

---

## Recent history

| Version | What landed |
|---|---|
| 0.32.0 | Snappier turns: tuned speech endpointing, optional on-device recognition, local voice for confirmations, 6s provider stalls with a 10s budget and latency routing, local time/device/calendar/reminder answers, lazy phone tools |
| 0.31.0 | Local fast lane for timers, alarms, reminders, app launches, volume, torch and playback |
| 0.30.0 | Personality block, unlock questions, automation recipes, `docs/ARCHITECTURE.md` + demo shot list |
| 0.20.0 | Bubble transcript |
| 0.21.0 | Orb states (idle/listening/thinking/speaking) |
| 0.22.0 | Edge-to-edge insets, keyboard lift, exact-alarm permission |
| 0.23.0 | Laptop tool catalogue relay (`pc_*`) |
| 0.24.0 | Cheaper turns: lazy laptop tools, history cap, multi-key rotation |
| 0.25.0 | OpenRouter as a third free provider, with live model discovery |
| 0.26.0 | Gemini `thoughtSignature` echo (tool turns stopped being refused) |
| 0.27.0 | Transcript scroller stopped stealing focus (typing worked again) |

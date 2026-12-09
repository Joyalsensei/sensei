# SENSEI — Future Plans & Critical Breakage Analysis

> Save points: **August 14, 2026** (sections 1–5, the strategy) and
> **December 9, 2026** (section 0, the plan that applies now — it supersedes the
> August ordering). This document is the thinking; the code is the source of truth.

---

## 0. Save point — December 9, 2026 (this is the current plan)

Written after the **0.32.0 "snappier turns"** round landed: a local fast lane on
phone (timers, alarms, reminders, app launches, volume, torch, playback, clock,
battery, calendar), fastest-provider routing by first-word latency, a 10 s turn
budget (15 s for a written briefing), on-device recognition, a cached Gemini
voice, and a lazily-offered phone tool list.

### What that round changed about the plan

Latency stopped being a feature to add and became a budget to defend. What is
still missing is *proof*: none of 0.32.0 has run on the device, and the new
decision logic (`LlmChain` ordering, budgets, stall classification, the
offered-tools filter) has no tests — unlike the parser sitting next to it, which
has 15.

### If the phone can't be installed

It is blocked for now, so it stops being a gate. The rule for everything below:
**no item may depend on a device pass to be considered done.** Logic that decides
anything (parsers, routing, budgets, caps, merge rules) gets extracted into pure
objects and tested on the JVM; anything the phone consumes over HTTP is built and
tested on the laptop with `TestClient` and fakes. What remains is a short list of
"tap once when a phone is available" items, kept here rather than at the front of
every feature.

### Next — this week: proof, then measurement

| # | Item | Why it matters | Size | Who |
|---|---|---|---|---|
| 1 | **Install 0.32.0 and run the fast lane once** — timer, alarm, reminder, "open YouTube", volume, torch, "what time is it", battery, "what's on today"; then toggle on-device recognition, and try a reply in airplane mode | 15 JVM cases say the *parse* is right; only the device can say the *actions* are. One pass converts the whole round from "should work" to "works" | 15 min | you |
| 2 | **Tests for the new turn logic** — inject a clock into `LlmChain` and cover: a slow provider is demoted, the last winner keeps ties, a stall cools 45 s while a spent key cools 3 min, the budget stops the walk, a mid-answer stall returns the part already spoken, and `Stalled` never walks the rest of a broken provider's models | It is the only untested code that decides *what the user hears*, and each rule fails silently rather than loudly | ~half a day | me |
| 3 | **Phone turns in the HUD's traces** — `/phone/turn` already reaches the laptop; store it with `traces.record_remote_turn` and show a phone lane (heard → first word → done) beside laptop turns | The next latency step needs numbers from the real phone. The repo's rule is no speedup claim without a measurement | ~half a day | me |
| 4 | **Recipe pass on hardware** — WhatsApp to a contact, Maps directions, Spotify; fix whatever the screens broke | Eight recipes exist and not one has been tapped through | ~1 h | you |

### Then — the next month: visible capability, still cheap

| # | Item | Why it matters | Size | Who |
|---|---|---|---|---|
| 5 | **She asks when you get home** — a geofenced trigger feeding the existing `TriggeredQuestions` caps (4 h gap, twice a day, quiet hours, silent after two ignored) | The last open item in the "she initiates" story, and the caps and dedupe already exist: this is one receiver plus a location permission | 1 day | me |
| 6 | **Handoff** — "pick this up on the laptop": the phone posts the last few turns and the pending intent, the laptop continues aloud | The thing that makes two machines feel like *one* assistant instead of two assistants sharing a memory. Builds on `/phone/turn` and the relay | 2 days | me |
| 7 | **Memory v2, still no vectors** — dedupe, corrections, single-fact forgetting and the HUD review view (see / edit / forget, edit in place, local-or-token writes) are **done (2026-12-09)**; what's left is showing *which machine* wrote a fact, which needs a column plus a phone change | Recall is decent; *correctness* is the weak spot, and the reviewer of a fact should be the user, not the extractor | half a day | me |
| 8 | **One briefing on both machines** — "brief me" composes calendar, weather, reminders and headlines; the phone now runs tool calls concurrently, so the reads overlap | There are two briefings today (phone `morning_briefing`, laptop tools). One answer is the whole point of a single assistant | 1 day | me |
| 9 | **Reminders that follow you** — a reminder set on the phone appears in the laptop HUD and vice versa | "Which device did I set it on" is the most common way the two-machine story breaks | 1 day | me |

Order within the month: 5 first (it finishes a story already half-built), then 6
(it is the one nobody else's assistant does), then 7–9 in whatever order the
weekly use makes most annoying.

### Revised after the code audit (2026-12-09)

The audit (`docs/AUDIT_2026-12-09.md`) found one security hole, one process hole and one
measurement hole, so the order above changes. Three tracks, in this order.

**A — close the holes (this week, all provable here)**

1. ~~**Auth on the HUD.**~~ **Done 2026-12-09.** Setting `SENSEI_PHONE_TOKEN` binds the dashboard to
   `0.0.0.0`, so every route that shows or steers SENSEI now takes one rule — loopback, or the
   token — with `secrets.compare_digest` and no length hint in the error: `/api/state`,
   `/api/memory`, `/api/traces`, `/api/pipeline`, `/api/command` and the `/ws` handshake
   (`tests/test_hud_auth.py`).
2. ~~**Python CI.**~~ **Done 2026-12-09.** `.github/workflows/tests.yml` runs `uv sync --frozen`,
   `compileall` and the 166 tests on `windows-latest` for any `src/` or `tests/` change.
3. ~~**Atomic pairing redemption**, and a doccheck test~~ **Done 2026-12-09.** Redemption runs
   under a lock file (`msvcrt`/`fcntl`) rather than read-compare-delete; a measured race showed a
   rename is not enough on Windows. `tests/test_doccheck.py` pins documented tool counts to
   `phone_tools.catalog()` and the docs' newest phone version to `app/build.gradle.kts`.
   **Track A is closed.**

**B — prove without the phone**

4. **A phone simulator**: a Python harness playing the phone over HTTP — pair → sync push/pull →
   fetch tools → relay a call → report a turn — asserting the bytes the Kotlin client relies on.
   This pins the contract without an APK and is the honest substitute for the device pass.
5. **`LlmChain` tests with an injected clock**: slow-provider demotion, the 10 s budget, stall vs
   quota cooldown, "never restart an answer mid-sentence".
6. **A web client at `/phone`**: one mobile page, Web Speech API → the laptop's brain →
   `speechSynthesis`, no APK, no store. Usable today on any phone browser and sharing the same
   memory. Not a replacement for the native app (no recipes, no background alarms) — a way to have
   an assistant while the app waits for a device.

**C — the bets worth adding**

7. **Watch anything** — URL, RSS feed, GitHub repo, file or a command's output — with a spoken
   nudge. The proactive half of the character, and it needs no device.
8. **A daily plan**, not a briefing: calendar + reminders + travel time, conflicts flagged, and a
   proposed order for the day. The first feature that is judgement rather than recall.
9. **Routing evals** — ~100 utterances → expected tool(s), run with mocked tools — so a prompt
   change is evidence (accuracy, latency, prompt bytes), then spend F8's 21 KB with numbers attached.
10. **Handoff** between machines, and **secret redaction** before memory and traces.

### Later — bigger bets

- **Recipe learning from demonstration** — record a tap sequence through the
  accessibility service, turn it into a template with the variable parts marked,
  and keep the confirmation gate on anything destructive. The honest path from
  eight recipes to the thousands people want without letting the model
  improvise a tap.
- **A lighter local voice on the phone** (Piper-class, ~50 MB) so a phone reply
  can be spoken offline instead of falling back to the network voice.
- The August "Medium" and "Far" lists below stand unchanged: a local STT/LLM
  tier on a better laptop, semantic memory when RAM allows it, the puck, smart
  home, and Malayalam.

### Deliberately not on this list

- Anything that needs the model to look at the screen and tap — the open design
  questions in `STATUS.md` still explain why.
- A local LLM on the phone.
- Wake-by-name on the laptop (decided against; Caps Lock is the trigger).
- Vector memory on the 4 GB laptop.

---

## 1. "Our own way" — the principles that make SENSEI SENSEI

Most voice assistants are chatboxes with a mic. SENSEI is *FRIDAY*: a quiet presence,
not a service to summon. Every future feature should pass these tests:

1. **Invisible until needed.** No wake-word ceremony, no "Hey" prefix ceremony, no
   opening apps. The orb is the whole UI. If a feature requires the user to *do*
   something first, it's probably wrong (Caps Lock is the only exception — it's the
   emergency trigger).
2. **She speaks first.** Proactive nudges (reminders, watchlist, memory review) are
   half the personality. The next step is ambient voice — she *talks* in standby when
   something matters, instead of only glowing.
3. **Local and free by default.** Every cloud service is a subscription, a rate limit,
   and a privacy leak. The pipeline is cloud-heavy today (Groq STT, Gemini LLM, Edge
   TTS) because a 4 GB laptop can't do better — but every layer should have a *local*
   fallback or an upgrade path on better hardware. Wake word is already local. TTS has
   local tiers (jane/Kokoro/SAPI5). STT and the brain are the next targets.
4. **Failure is a state, not a crash.** SENSEI should degrade (say something, show an
   error color, fall back a tier) rather than die. That's why the quota guards, the
   voice ladder, and the standby error state exist. Keep hardening this.
5. **Privacy is a mode.** Quiet mode exists. Memory is local SQLite. The HUD hides
   personal data behind a click. Keep it that way.

---

## 2. Roadmap — near / medium / far

### Near (this laptop, ~weeks)

| Idea | Why | Notes |
|---|---|---|
| **Wake-model helper script** | The only missing piece of Steps 1+2 is the trained "SENSEI" model — a script that records ~15 × 3 s samples and opens the openWakeWord Colab with them pre-loaded makes it a 30-minute job instead of a chore | **DONE (2026-09-04):** `examples/record_wake_samples.py` — metered takes, redo-on-quiet, zips + opens the Colab. The ~1 h training itself is still a user job |
| **Wake-word tuning UI knob** | Threshold lives in `.env`; a HUD chip or `standby --threshold` would let live-tuning without restarts | openWakeWord default 0.5; custom models often want 0.3–0.6 |
| **Ambient proactive voice** | When something matters (reminder fires, watchlist moved, memory review due) and she's in ambient, speak up instead of only glowing | **DONE (2026-09-04):** standby `ambient_voice.speak()` (edge-tts→sounddevice, SAPI5 fallback) + announcer thread w/ mic handoff & 45 s cooldown. Reminders + **watchlist** (`ambient_nudges.watchlist_lines()`, Yahoo, threshold/no-repeat state) + **memory review** (own counter, shares `SENSEI_MEMORY_NUDGE_EVERY` cadence) + **upcoming calendar events** (`ambient_nudges.upcoming_events()`, Google Calendar OAuth, `SENSEI_AMBIENT_CALENDAR_WINDOW_MIN`, marked announced only after delivery) all speak in daylight hours. Fixes en route: Yahoo dropped `previousClose` on range=1d (now falls back to `chartPreviousClose`) and rejects bare UAs (browser UA now sent) |
| **Google Calendar sync** | Real calendar (not just local reminders): "what's on my calendar?" + ambient "your meeting starts in 10 minutes" nudges | **DONE (2026-09-04):** `calendar_client.py` (one-time `sensei-agent calendar-auth` loopback OAuth, refresh token in `Documents/sensei_notes/calendar_token.json`, lazy service — degrades to "not connected" lines until authorized) + `tools/calendar.py` `get_upcoming_events` + `create_calendar_event` (56 tools). credentials.json in project root or `GOOGLE_CLIENT_ID`+`GOOGLE_CLIENT_SECRET` env vars. Live user auth + a real event round-trip still pending |
| **Always-on-top orb window** | Browser tab → tiny frameless always-on-top orb window (click-to-talk) | Design doc Step 4; pywebview or a small Tkinter/pygame orb |
| **Audio device-change resilience** | Bluetooth/headphone swaps break the wake listener silently | Re-open the mic on device-change events (sounddevice's callback error → retry loop) |
| **Session continuity** | "goodbye, boss" / "goodnight, SENSEI" actually ends or quiets the session (today: silence timeout + Caps Lock only) | **DONE (2026-09-04):** `end_session` tool + keyword safety net → graceful post-farewell end; agent writes `sensei_end_request.json`; standby honors it (`quiet` → mic off, else ambient). Live voice test pending |

### Medium (new laptop, RAM/GPU available)

| Idea | Why | Notes |
|---|---|---|
| **Local STT fallback (faster-whisper)** | Groq 429s = deaf moments; a local tiny/base Whisper catches them | Research: Whisper tiny runs near-real-time on modest CPUs (Raspberry Pi 5 does it); keep Groq primary, local as the deaf-proof tier |
| **Local LLM (Ollama + gemma-3-4b / phi-4-mini)** | Offline mode: no internet → she still works, silently degraded | Swap the LLM behind the same guard interface; QuotaGuardLLM could include a "local" engine as the final fallback |
| **Piper TTS** | A real CPU-light neural voice alternative to EdgeTTS (20+ voices, ~200 MB) | jane (PocketTTS) is RAM-hungry (~1 GB); Piper is the light local tier |
| **Semantic memory (ChromaDB / sqlite-vec)** | Keyword recall is deliberately basic; vector search when RAM allows | sqlite-vec keeps it a single file; gate behind a free-RAM check like the TTS guard |
| **Voice cloning** | A ~10 s sample → FRIDAY-like voice; closest thing to the real thing | ElevenLabs cloning or local (Coqui/Piper fine-tune) — revisit on new hardware |

### Far (vision)

- **Always-on device**: a Raspberry Pi 5 / N100 "SENSEI puck" in the room; this laptop's
  standby becomes the dev/test harness.
- **Vision**: screen-reading, camera glance ("what am I looking at?").
- **Smart home**: lights, AC, TV — via the same MCP tool pattern (local, not cloud).
- **Multi-language**: Piper + faster-whisper multilingual → Hindi/Malayalam/English mix
  (Kottayam household — she should handle Malayalam eventually).
- **Realtime + better interruption**: turn detection is already there; adaptive
  barge-in and speaker identity ("that was the TV") are the polish layer.

---

## 3. What could BREAK SENSEI — ranked, with fixes

Each row: the thing, why it happens, what the user sees, and the fix (status).

| # | Risk | What breaks | Fix (status) |
|---|---|---|---|
| 1 | **Gemini free-tier quota exhausted** (5 req/min/model; daily budgets) | Every model 429s/503s → she says the fallback line or the turn dies | `QuotaGuardLLM` rotates + parks (done). Boot probe DONE (2026-09-04): free `models.list` check at startup parks dead/renamed models before any turn — 6/6 verified live |
| 2 | **Groq STT quota exhausted** | SENSEI goes deaf mid-conversation (happened live) | `FallbackSTT` rotates 3 models (done). Local faster-whisper deaf-proof tier DONE (2026-09-04, RAM-gated, real transcription verified); in-session phrase cache DONE (same commit) — repeated utterances skip Groq |
| 3 | **Gemini 503 "high demand"** (transient) | Turn crashes, corrections lost (happened live — ate the name fix) | Fixed: 503s now rotate like 429s (done 2026-08-14). **Watch:** if 503s get *frequent*, add a small backoff before retrying the chain |
| 4 | **Mic contention / exclusive mode** | Wake word can't open the mic, or the agent grabs it while standby listens | Standby releases the mic before spawning (done). Device-change resilience DONE (2026-09-04): monitor thread auto-reopens a dead mic stream with backoff + logs the real device at boot. Remaining: document "disable exclusive mode" in the mic's Windows properties if conflicts persist |
| 5 | **Agent crashes silently** (headless spawn) | She never wakes; standby returns to ambient with no feedback | Fixed: agent output → `Documents/sensei_notes/sensei_agent.log`; a crash (nonzero exit < 20 s) flips the orb to red error for 10 s (done 2026-08-14) |
| 6 | **RAM exhaustion on the 4 GB laptop** (torch/PocketTTS/Chrome) | os error 1455 "paging file too small", hard crashes (happened live) | TTS RAM guard skips local models under 1.5 GB free (done). RAM watch DONE (2026-09-04): agent publishes a HUD amber alert when free RAM < 350 MB. Still open: auto-closing the HUD's heavy panels |
| 7 | **Model renamed/removed server-side** (gemini-2.5-flash → 404) | One rotation slot wasted; if the PRIMARY dies, the chain starts one down | Guard parks 404s for the session (done). **Next:** the boot probe from #1 + a note in `.env.example` when the default chain changes |
| 8 | **Dashboard WebSocket zombie** (dead socket, endless warnings) | Page goes blank; terminal floods | Fixed (receive-loop teardown, done 2026-08-14). Regression risk low — the receive loop is structural |
| 9 | **Caps Lock fights the user** (LED forced via injected keybd_event) | Typing in caps while a session is active; feedback loop risk | Guarded (done). LED forced only at session start/end (already). `keyboard`-lib suppression experiment still optional |
| 10 | **Standby double-starts** (old HUD VBS + new standby VBS) | Two processes on port 8090, split connections | `hud-autostart on` removes the legacy VBS (done); `start_in_thread` refuses a second bind (done); **singleton pid-lock DONE (2026-09-04)** — a second standby exits at boot |
| 11 | **openWakeWord model missing** | Wake-by-name silently off — user thinks she's broken | Graceful log + Caps Lock fallback (done). HUD cue DONE (2026-09-04): ambient sub-text says "wake word off (no trained model yet)" |
| 12 | **Idle watchdog ends a session mid-thought** | 5 min silence kills the session (user stepped away, reading) | Configurable (default 5) (done). Extend-on-activity DONE (2026-09-04): assistant output and tool calls reset the idle clock |
| 13 | **Memory DB corruption / growth** | SQLite WAL grows; facts drift | WAL + single-file store (done). VACUUM DONE (2026-09-04): `compact_memory()` tool + daily background auto-compact past 4 MB |
| 14 | **Windows updates / audio stack changes** | sounddevice device indexes change → wake listener binds the wrong device | `SENSEI_WAKE_DEVICE` allows a name fragment (done). Actual device name now logged at boot + auto-reopen (done 2026-09-04) |
| 15 | **LiveKit console headless** (spawned under pythonw) | The hidden agent might need a console for its TUI — unverified end-to-end | Routing verified; the crash-window + log (fix #5) makes a failure visible. **Next:** one real live wake-cycle test on this machine; if the TUI chokes headless, spawn `python.exe` with a hidden window instead |

---

## 4. Keep-it-smooth checklist (recurring)

- **Every session, from the live log:** look for 429/503/404, deaf moments, TTS tier
  drops, WER/crash traces. The guards should be *noisy in logs, silent to the user*.
- **Before any cloud-model change** (Gemini chain, Groq models): run the boot probe /
  one live request — a renamed model costs a whole rotation slot.
- **After Windows updates:** re-check the mic device name, the autostart VBS (project
  moved? regenerate with `hud-autostart on`), and that the standby still boots.
- **RAM watch:** if the 4 GB laptop starts erroring again, the first suspect is
  concurrent local models — the TTS guard is the model; extend it if needed.
- **The 5-second rule:** if a feature needs the user to wait >5 s without the orb
  showing *something*, it's broken. The orb is the progress bar.

---

## 5. Ideas from the wider world (researched 2026-08-14, filtered to fit)

- **openWakeWord** — default 0.5 threshold is for the *bundled* models; custom models
  need per-model tuning (0.3–0.6). Training tips from the Home Assistant community:
  phonetic spelling in the Colab, vary pitch/noise in the samples, and test with the
  TV on. The audio chunk cadence matters (80 ms frames; some report 1820-sample chunks
  work better for custom models — worth one experiment if false wakes annoy).
- **Windows audio exclusivity** — Microsoft: release the device promptly when not
  needed (we do) and offer a shared-mode fallback. If "microphone already in use"
  errors ever appear, the fix is unchecking "allow applications to take exclusive
  control" on the mic's Advanced properties.
- **The local stack (Raspberry Pi / N100 world)** — faster-whisper (tiny/base) +
  Ollama (gemma-3-4b) + Piper is the proven 2026 offline recipe; Piper specifically is
  the best RAM/quality trade for a local voice. Everything maps onto SENSEI's ladder
  architecture as extra fallback tiers.
- **Wake-word as a *verifier*, not a gate** — Porcupine-class engines brag about <1
  false accept / 10 h; openWakeWord is good but not that good. If false wakes ever
  annoy: two-stage detection (wake word → cheap speech gate → only then wake the
  agent), which the design doc already lists as a future option.

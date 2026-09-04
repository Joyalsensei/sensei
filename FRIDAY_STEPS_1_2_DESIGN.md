# FRIDAY Steps 1+2 — Approved Design (Background SENSEI + Wake Word)

> **Status:** ✅ Approved by user on 2026-08-14. Not yet built — this document is the
> source of truth for the build. If anything here disagrees with the code, trust the code.

---

## Vision

After login, the only visible thing is the HUD orb. SENSEI is **always present, never
demanding**: she listens quietly, you wake her by saying her name (Tony-style), and once
you're talking the conversation stays open — no wake-word ceremony, ever. She also knows
when to be off (crowds, meetings, "just don't want to be heard today").

## The interaction model (from the MCU)

How Tony actually uses JARVIS — the design reference:

- **Always present, no summoning ritual.** JARVIS runs 24/7 in the workshop/suit/house;
  Tony doesn't "wake" it with a phrase. (Realistically he *does* say "JARVIS," constantly —
  it's direct address, not a ceremony.)
- **Sessions stay open.** Ask, then ask again, then ask again — no re-addressing between.
  The "no wake word" feeling comes from this, not from mind-reading.
- **She initiates too.** Proactive status reports and alerts ("Sir, the Mark II is ready").
- **Multiple channels.** Voice is one input among several (holo-UI, gloves, earpiece, and
  by Infinity War: neural). Voice must never be the *only* way in.
- **Privacy is a mode.** JARVIS is told to back off / go dark when Tony wants — a commanded
  state, not a limitation.

## Modes

Three states, one Caps Lock + the LED tie it together:

| Mode | What SENSEI does | How to enter | How to leave |
|---|---|---|---|
| **🟣 Ambient** (default, at login) | Mic on; listens *locally* for the name "SENSEI". No cloud cost, ~1% CPU. Orb softly pulses. | Autostart / after session ends | Wake word, Caps Lock, or quiet mode |
| **💬 Session** | Full conversation — free talk, no re-wake. Orb goes live (blue → amber → green). | "SENSEI, ..." / "Hey SENSEI" / press Caps Lock | ~5 min silence, "goodbye, boss", or quiet mode |
| **⚫ Quiet** | Microphone completely off — hears nothing, no wake word, no accidents. | "goodnight, SENSEI" (in session) or hold Caps Lock ~2 s | Caps Lock or "good morning, SENSEI" |

## Triggers (multiple, JARVIS-style)

1. **"SENSEI"** — the primary summon. Custom-trained wake model on the name itself
   (plus "hey SENSEI" as a variant), so natural direct address wakes her — no "Hey Siri"
   ceremony.
2. **Caps Lock (press = start/stop talking)** — the **LED on the key is the indicator**:
   light on = she's listening to you right now. The always-available trigger for crowds,
   quiet rooms, or when you don't feel like saying the name. (Toggle, not hold — fits the
   key's nature.)
3. **Proactive nudges** — she speaks first for reminders / watchlist / memory review
   (the "Sir, the Mark II is ready" moments).
4. **Scheduled** — autostart at login brings her up in Ambient.

## All the scenarios (assume everything)

| You do this | What happens |
|---|---|
| "SENSEI, what's the weather?" | Wakes → answers → session stays open |
| "Hey SENSEI" | Same |
| (In a session) "And my stocks?" | Just answers — name never needed again |
| (Cold) "Hey, can you…" — no name, no key | Tiny one-time cue: *"Say 'SENSEI' or tap Caps Lock, boss"* (cooldown-gated, never naggy); no cloud quota spent |
| TV / other people talking | Name-specific model + speech gate → ignored (rare false wake, <0.5/hr) |
| Crowd — don't want to speak at all | Press Caps Lock, talk |
| Don't want her hearing anything | Quiet mode → mic off |
| Standby process crashes | Autostart + crash recovery; HUD shows error; login never blocked |

## Architecture

```
At login ──> SENSEI-STANDBY.vbs (autostart, reuses the fixed HUD pattern)
                 │
                 ▼
        standby process (headless, pythonw, ~150–250 MB idle)
        ├─ openWakeWord "SENSEI" model on the mic (16 kHz, 80 ms frames, sounddevice)
        ├─ global Caps Lock hook (new dep: pynput or keyboard)
        ├─ mode state machine (ambient / session / quiet)
        ├─ HUD state writer (orb: dim violet ambient / dark quiet / live session)
        └─ on wake:
            1. release the mic  (Windows exclusive WASAPI — the agent can't share it)
            2. spawn the full agent (hidden, same as `sensei-agent console` today)
            3. on session end (silence / goodbye / quiet): kill agent, re-grab mic
```

- **RAM:** ambient stays light by design; the full agent (~400 MB+) only loads during a
  session. Handoff cost on wake: ~2–5 s mic switchover. No cloud cost in ambient (wake
  model is fully local).
- **Mic contention** is the one real pitfall — standby must release before spawning the
  agent and re-acquire after. Gated in code.
- **No double-wake:** if a session is already live (state file / port), a second trigger
  is a no-op.

## Build map

| Piece | File |
|---|---|
| Wake-word mic listener (openWakeWord "SENSEI" + sounddevice + VAD gate) | new `src/sensei/wake_word.py` |
| Standby state machine (modes, spawn/kill agent, mic handoff, Caps Lock, quiet) | new `src/sensei/standby.py` |
| `sensei-agent standby` command | `src/sensei/__main__.py` |
| Standby autostart VBS (replaces the HUD-only one; HUD folded in) | `src/sensei/autostart.py` |
| Config: `SENSEI_WAKE_MODEL`, threshold, idle timeout, quiet defaults | `src/sensei/config.py` + `.env.example` |
| Orb states: ambient (dim violet) / quiet (dark) | `src/sensei/hud_state.py` + `src/sensei/dashboard.py` |
| Custom "SENSEI" wake model (openWakeWord Colab training, ~1 h, free) | `models/` (git-ignored, downloaded at first run) |

## Decisions recorded (approved 2026-08-14)

- Wake word = **"SENSEI"** (custom-trained model; matches her name — user requirement).
  "Hey SENSEI" trained as a variant.
- **Caps Lock** = talk toggle; **the Caps Lock LED is the "listening" indicator**.
- **Quiet mode** = mic fully off; enter with "goodnight, SENSEI" or hold Caps Lock ~2 s.
- Session ends on ~5 min silence or "goodbye, boss" → back to Ambient.
- Autostart: standby replaces the HUD-only autostart (standby starts the HUD itself).
- New dependency for the hotkey hook (`pynput` or `keyboard`) — accepted.

## Future / not in this build

- **Orb as its own always-on-top window** (Step 4) instead of a browser tab.
- Proactive *speak-up* while in Ambient (deep ambient voice) — Step 5 / new-laptop item.
- "Hey SENSEI" two-word model or voice-verifier second stage (openWakeWord custom
  verifier) if false wakes ever annoy.
- Offline/local LLM options (new laptop).

# SENSEI phone app

One screen, one brain. The phone thinks, speaks and acts on its own — and when
the laptop is reachable it also drives every laptop tool.

```
mic → Android STT → text → LLM chain (Groq → Gemini → OpenRouter) → text → speech → speaker
                                    ↕                ↕
                       phone tools (26)        pc_ tools (all 64, relayed)
```

Only text goes to the network. Speech recognition and synthesis are Android's
own, so no audio leaves the phone.

Current build: **0.32.0** (`versionCode` 32, `app/build.gradle.kts`).

## What works

- **Talk or type.** Bubbles keep the conversation; the orb shows state by
  colour and movement — idle, listening (green, breathing), thinking (amber),
  speaking (violet).
- **Three free providers, in order.** Groq first (fastest), Gemini as the
  fallback, OpenRouter last (it asks the catalogue which models are free and
  tool-capable right now, so no model list to maintain). Every field takes
  comma-separated keys: each free tier is per key, so two keys double the cap.
  A spent key sits out for three minutes instead of being retried every turn.
- **30 phone tools** — memory, notes, timers, alarms, reminders, calendar
  (read + add), volume, media, flashlight, app launch, contacts/dial, settings,
  weather, web search, directions, device status, morning briefing, recipe
  listing/running, unlock-question toggle.
- **Every laptop tool.** While the laptop answers, the phone offers the whole
  laptop catalogue with a `pc_` prefix (the prefix matters: the phone's
  `search_web` searches from the phone, the laptop's opens a desktop browser).
  Twelve common ones ride in every prompt; `pc_find_tools` finds the rest on
  demand, which cut the prompt from 20.6 KB to 2.5 KB per turn.
- **Memory shared both ways.** Facts saved on the phone push to the laptop and
  the laptop's facts pull down, throttled to once a minute and never blocking a
  turn. Nothing is lost while the laptop is asleep: writes go to an outbox.
- **Reminders that actually ring.** Exact alarms where Android allows it, a
  seeded inexact fallback where it doesn't, re-armed after reboot and after an
  app update.
- **She asks you things.** A daily check-in speaks a question built from a fact
  you gave her ("you said you'd finish the report — how's that going?"), inside
  quiet hours 9 pm–8 am, and goes silent for the day after two unanswered in a
  row. Set it by voice: "ask me how the report's going every evening at seven".
- **Unlock questions.** Pick the phone up and she may already have something
  waiting — a notification, not speech, built from a real fact. Four hours
  between questions, two a day at most, quiet hours shared with the check-in,
  and it stops after two ignored. A calendar event that just ended outranks the
  stored fact ("how did the stand-up go?"). "Stop asking me things when I
  unlock" ends it.
- **Automation recipes.** A named, recorded list of taps in one app (WhatsApp and
  Telegram messages, YouTube / Spotify / Netflix / Instagram / Maps search)
  replayed through an accessibility service. The model can
  choose a recipe and fill its blanks but cannot write one; a send/pay/delete
  step refuses to run until you say yes. Needs Settings → Accessibility →
  SENSEI. A changed screen breaks a recipe — she names the step she couldn't
  find instead of tapping something nearby.
- **Voice choice.** Pick one of Gemini's voices (needs a Gemini key and data)
  or any voice on the phone, including one from another installed speech
  engine (Voice → "Speech engine…").

## Setup

1. **Laptop side.** Put a shared secret in `.env` on the PC:

   ```
   SENSEI_PHONE_TOKEN=some-long-random-string
   ```

   Without it the phone surface is closed (503) and the dashboard binds
   localhost only; with it the dashboard binds `0.0.0.0` so the phone can reach
   it over the tailnet.
2. **Start the laptop.** `sensei-agent console` (or `standby`). The relay
   endpoints only exist in a dashboard that is actually running the current
   code — an old process left over from a previous session will 404.
3. **Install the APK** (below), launch, tap **Key** and paste at least one key
   — Groq from console.groq.com, Gemini from Google AI Studio, OpenRouter from
   openrouter.ai/keys. One is enough; three is a lot of headroom.
4. **Tap Sync** and enter the laptop's Tailscale address (`100.x.y.z` or its
   MagicDNS machine name). Then the easy way in: run `sensei-agent pair-code` on
   the laptop, long-press **Sync** → **Pair with code** → type the six digits.
   The code lasts five minutes and works once, so the token never crosses a
   phone keyboard. Pasting the token by hand still works if you prefer.
   The chip flips to `PC` and the status line reports how many laptop tools
   came back.

## Build and install (no Android SDK here)

This machine has no Android SDK/JDK, so the APK is built by GitHub Actions.

1. Push the repo (any push touching `android/**`), or run **Actions →
   android-apk → Run workflow** manually.
2. Open the run → download the **sensei-debug-apk** artifact.
3. On the phone: allow installing unknown apps, install `app-debug.apk` over
   the previous copy.
4. Launch it: the first transcript line prints the version. If that number is
   not the build you just downloaded, the install didn't take.

The Actions log is the only compiler this project has — if a build fails, the
failing task and `e:` lines are the whole error report.

## Tests

The recipe parser, the automation safety gate and the unlock-question rules are
plain JVM code, so they run without a device or an emulator (43 cases):

```bash
cd android && gradle :app:testDebugUnitTest
```

The `android-apk` workflow runs the same task **before** it builds the APK, so a
broken parser fails the build instead of shipping.

## Limits worth knowing

- **Recipes need the accessibility grant** (Settings → Accessibility → SENSEI).
  Without it, everything else works and `run_recipe` says the grant is off.
  Recipes are brittle by design: a renamed button aborts the run and reports
  the step, and nothing is ever tapped by coordinate or by guess.
- **Speech recognition needs the network** (Google's speech service). Typing and
  the phone's own tools work offline; thinking needs a network and a key.
- **Free tiers are per key, per model.** When every provider is spent she says
  so plainly instead of pretending.
- **The laptop must be awake** and running the current dashboard for `pc_`
  tools and sync. Asleep, the phone is on its own — she says so rather than
  claiming she opened something.
- **No Android tests.** The Python side now has a suite (`tests/`), but every
  Android fix is still reasoned from source and verified by compiling; behaviour
  is confirmed on the device by hand.

## Where things live

| File | Purpose |
|---|---|
| `MainActivity.kt` | Screen, insets, permissions, turn flow, relay + sync, bubbles, orb |
| `brain/PhoneBrain.kt` | Agent loop, history trimming, system prompt |
| `brain/LlmClient.kt` | Provider interface + `LlmChain` (order, cooldown on spent keys) |
| `brain/OpenAiCompatClient.kt` | Shared OpenAI-compatible transport (Groq, OpenRouter) |
| `brain/GeminiClient.kt` | Gemini REST: streaming, function calling, `thoughtSignature` echo |
| `brain/OpenRouterClient.kt` | Free tool-capable model discovery from the live catalogue |
| `brain/ToolRegistry.kt` | Phone tools, `pc_` remote tools, lazy catalogue + finder |
| `brain/PhoneBrain` / `Backend.kt` | `PC` / `PHONE` mode used by the chip and filtering |
| `control/` | Reminders, alarms, calendar, briefing, search, phone controls |
| `memory/MemoryStore.kt` | SQLite memories + append-only outbox |
| `sync/` | `SyncClient` (memory) and `RelayClient` (laptop tools) |
| `voice/` | Android STT/TTS, Gemini TTS voices, speech planning |

## Changing models

- **Groq:** `brain/GroqClient.kt` — `GROQ_MODELS`.
- **Gemini:** `brain/GeminiClient.kt` — `MODELS`. Keep only models proven to
  reply: one that accepts a request and then says nothing makes the app look
  frozen.
- **OpenRouter:** nothing to edit. It discovers free, tool-capable models at
  runtime and caches the list for ten minutes.

404/429/5xx moves to the next model or the next provider instead of failing the
turn; 404s are parked for the session.

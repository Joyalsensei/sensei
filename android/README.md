# SENSEI phone app (Phase 2)

A single-screen Android app that runs SENSEI's brain **on the phone**.

```
mic → Android STT → text → Gemini (function calling) → text → Android TTS → speaker
                                    ↕
                        local SQLite memory + outbox
```

Only text goes to the network. Speech recognition and synthesis are Android's
own, so no audio is shipped anywhere and no LiveKit minutes are used in this
mode.

## What works in this build

- Tap **Talk**, speak, and get a spoken reply (Android STT/TTS).
- Type instead if you prefer; the transcript keeps the conversation.
- Gemini function calling with a **tagged tool registry** (`pc` / `phone` /
  `both`). Only tools reachable on the active backend are sent to the model,
  so it can't call something that doesn't exist.
- Tools included now: `remember_fact`, `recall_facts`, `get_current_time`.
- Local SQLite memory, with every write also appended to an **outbox** journal
  for Phase 5's PC sync. Nothing is lost before sync exists.
- The `PHONE` chip shows which brain answered. It is always `PHONE` in this
  phase — the PC relay is Phase 5.

## What deliberately does not work yet

- **No PC control.** Desktop tools physically do not exist on the phone, and
  relay isn't wired. Ask for "open VS Code" and she says the PC is needed.
- **No assistant role / long-press gesture** (Phase 3).
- **No phone tools** like call/SMS/alarm/open-app (Phase 4).
- **No memory sync** back to the PC (Phase 5).
- Speech recognition needs the Google speech service and a network connection.

## Build and install (no Android SDK needed here)

The APK is built by GitHub Actions — this machine has no Android SDK/JDK/adb
and too little RAM for Android Studio.

1. Push the repo to GitHub (free).
2. The `android-apk` workflow runs on any push that touches `android/**`, or
   start it manually from **Actions → android-apk → Run workflow**.
3. Open the run → download the **sensei-debug-apk** artifact.
4. On the phone: allow installing unknown apps, install `app-debug.apk`.
5. Launch SENSEI → tap **Key** → paste a free-tier Gemini API key from Google
   AI Studio → tap **Talk**.

If the build fails, copy the failing task and error lines from the Actions log
— that log is the only compiler available for this project right now.

## Where things live

| File | Purpose |
|---|---|
| `MainActivity.kt` | Screen, permissions, turn flow |
| `brain/PhoneBrain.kt` | Agent loop, history, system prompt |
| `brain/GeminiClient.kt` | `generateContent` + function calling over REST |
| `brain/ToolRegistry.kt` | Tool definitions, `pc`/`phone`/`both` filtering |
| `brain/Backend.kt` | `PC` / `PHONE` enum used by the chip and filtering |
| `memory/MemoryStore.kt` | SQLite memories + append-only outbox |
| `voice/PhoneVoice.kt` | Android `SpeechRecognizer` + `TextToSpeech` |

## Changing the model

`GeminiClient.MODELS` is an ordered fallback list (`gemini-2.5-flash`, then
`gemini-2.0-flash`). 404/429/5xx moves to the next model instead of failing the
turn. Edit that list to pin a different model.

# SESSION NOTES — SENSEI (save point)

**Latest:** August 14, 2026 · HUD autostart fixed at login + Phase 4 complete (scratchpad + HUD reasoning panel) + **FRIDAY Steps 1+2 design APPROVED** (background SENSEI + "SENSEI" wake word — see `FRIDAY_STEPS_1_2_DESIGN.md`).
**Status:** working — memory live-tested; HUD redesigned around a live state orb (personal data hidden by default), `console` starts SENSEI + HUD together, HUD autostarts at Windows login (currently ENABLED on this machine). **Phase 4 is done. Next build: FRIDAY Steps 1+2** (ambient/session/quiet modes, Caps Lock talk-toggle w/ LED, custom "SENSEI" wake model).

---

## Google Calendar sync — OAuth client + read/create tools + ambient "up next" nudges (September 4, 2026)

> The "real calendar sync" item left open since the Phase 5 breadth round: SENSEI
> can now read and create Google Calendar events, and — when connected — the
> standby speaks upcoming events in ambient mode just like the other nudges.

### What was built
- **NEW `calendar_client.py`** — Google "installed app" OAuth:
  - `sensei-agent calendar-auth` (also `python -m sensei calendar-auth`)
    starts a loopback server, opens the browser once, and saves the refresh
    token to `Documents/sensei_notes/calendar_token.json` (next to the
    reminders/memory files, outside the repo). After that SENSEI silently
    refreshes forever — no re-consent.
  - Credentials: Google's `credentials.json` (Desktop app client) in the
    project root (or `SENSEI_CALENDAR_CREDENTIALS`), or
    `GOOGLE_CLIENT_ID` + `GOOGLE_CLIENT_SECRET` env vars. Scope is
    `calendar.events` (read + create, no calendar management).
  - Import-safe without network: the Google libs load lazily,
    `get_service()` returns None when not configured/authorized, and a
    revoked/expired refresh token degrades to "re-run calendar-auth"
    instead of crashing mid-turn.
- **NEW `tools/calendar.py`** — `get_upcoming_events(days, limit)` (speakable
  "Friday, 9:30 AM — Project review (1 hour, Room 2)" lines, all-day aware)
  + `create_calendar_event(summary, start, end, location, description)`
  with friendly not-connected / parse-error messages. 55 → **56 tools**.
- **`ambient_nudges.py`** — `upcoming_events()` (events starting within
  `SENSEI_AMBIENT_CALENDAR_WINDOW_MIN`, default 30 min; all-day skipped;
  per-event announced-state so a delivered nudge never repeats) +
  `mark_calendar_announced()`. `SENSEI_AMBIENT_CALENDAR=0` disables.
- **`standby.py`** — `_announce_ambient_nudges()` now speaks calendar
  events too (daylight hours, one per cycle, marked announced ONLY after
  `_speak_ambient()` succeeds — a failed TTS never loses a nudge).
- **Deps** — `google-auth-oauthlib>=1.4.1`, `google-api-python-client>=2.200.0`
  (uv add OK).

### Verified
- py_compile clean on all touched modules (calendar_client, tools/calendar,
  ambient_nudges, standby, __main__, tools/__init__).
- `sensei-agent calendar-auth` routes through both `run_agent` and the
  argparse dispatcher; `status()` reports not-configured → credentials-found
  → connected states correctly (no token on this machine yet).
- Nudge logic unit-checked via patched service: window filtering, all-day
  skip, announced-state de-dup, and mark-after-delivery ordering.

### Next / notes
- **User live test pending:** `uv run sensei-agent calendar-auth` (needs a
  Google OAuth client — Desktop app — in the Cloud Console), then ask
  "what's on my calendar?" and set a meeting in ~10 min to hear the ambient
  nudge from standby.
- Open items unchanged: wake-model training itself, adopting standby at
  login, ambient voice live test.

---

## Ambient watchlist + memory-review nudges — proactive voice finished (September 4, 2026)

> The last gap in the ambient-voice row of the roadmap: SENSEI in standby now
> also speaks up about the stock watchlist and her own memory, not just due
> reminders. Yahoo's silent API drift broke this mid-build — caught live.

### What was built
- **NEW `ambient_nudges.py`:**
  - `watchlist_lines()` — polls the configured tickers
    (`SENSEI_STOCK_WATCHLIST`, default AAPL/GOOGL/TSLA/MSFT) on the Yahoo
    chart endpoint and returns one spoken line per symbol with a NEW move
    past `SENSEI_AMBIENT_WATCHLIST_PCT` (default 2.0%). Persisted
    `ambient_nudge_state.json` remembers per-day last-announced pct, so
    restarts never repeat a nudge and a move only re-announces when it runs
    `1.5` points further (same or flipped sign). Capped at 2 lines/check —
    never drones. `SENSEI_AMBIENT_WATCHLIST=0` disables.
  - `memory_review_line()` + `mark_memory_review_done()` — gentle
    "my memory now holds N things" line when memory grows past the
    `SENSEI_MEMORY_NUDGE_EVERY` cadence, using its OWN meta counter
    (`last_ambient_nudge_count`) so a standby nudge never suppresses the
    in-session greeting nudge and vice versa.
- **`memory_store.py`:** `ambient_nudge_due()` / `mark_ambient_nudge_done()`
  — separate counter from the greeting's `nudge_due`.
- **`standby.py`:** `_announce_ambient_nudges()` on the announcer's slow
  clock (5 min) — watchlist first (break after one spoken line), then memory
  review; daylight hours only (07:00–22:59, no 2 AM nagging); all speech
  funnels through the existing `_speak_ambient()` (cooldown, mic handoff,
  HUD alert line, ambient-only).
- **Yahoo API drift fix (real bug, found live):** Yahoo's `range=1d` chart
  responses now OMIT `previousClose` — only `chartPreviousClose` is sent, so
  `_quote()` returned None for every ticker and the nudges could never fire.
  Both `ambient_nudges._quote()` and `tools/breadth.py`'s watchlist tool now
  fall back to `chartPreviousClose`. Also: Yahoo silently rejects the bare
  `sensei-agent/1.0` User-Agent (intermittent, no error body), so
  `tools/base.py` now sends a browser-like Chrome UA for all free-API
  fetches. `_pct()` was already guarded against a 0 prev close.

### Verified
- py_compile clean on all touched modules.
- **Watchlist LIVE (real Yahoo data):** with a 0.5% threshold, run 1 spoke
  "Apple Inc. is down 1.7 percent today" + "NVIDIA Corporation is up 2.6
  percent today" and persisted state; run 2 returned [] (no repeat). Default
  2% threshold correctly stays silent on quiet days.
- Memory review: real DB correctly silent at 3 facts (min threshold 10);
  firing path verified with a patched store (40 facts, last nudge 10 → line
  spoken; marker set after delivery).
- Breadth watchlist tool now returns real prices WITH change % (Apple
  322.84 vs prev 328.21, NVDA 233.81 vs 228.45).

### Next / notes
- Open: real calendar sync (OAuth), wake-model training, adopting standby at
  login, and the user's live test of the ambient voice (reminder + watchlist
  nudge while standing by).

---

## Follow-up round — small-fix batch, wake helper, breadth tools, ambient voice (September 4, 2026)

### 1. Small-fix batch (6 breakage-table follow-ups) — commit 8174941
- HUD: `/api/state` reports `wake_word`; ambient sub-text now says "wake word
  off (no trained model yet)" when no model exists — visible on the orb.
- HUD: new alert banner element — agent publishes `alert` events (low RAM
  watch: <350 MB free → amber line, once per episode; clears at 600 MB).
- Standby: singleton pid-file lock (`psutil.pid_exists`) — a second standby
  instance exits instead of double-spawning agents on wake.
- Idle watchdog: assistant output + tool-call activity now reset the idle
  clock (a long reply or long tool run can't end the session under her).
- STT: in-session LRU transcript cache keyed on audio-bytes hash — repeated
  phrases skip Groq entirely (verified: 2nd identical utterance costs 0
  quota).
- Memory DB: `compact_memory()` VACUUM tool + daily background auto-compact
  past 4 MB. Testing caught a real deadlock (`_set_meta` re-acquiring the
  non-reentrant module lock mid-VACUUM) — fixed by writing the meta row on
  the same connection.

### 2. Wake-model helper — `examples/record_wake_samples.py`
Interactive recorder for the custom "SENSEI" model: level-metered takes,
"too quiet — redo" logic, variation tips between takes, zips clips to
`voice_samples/wake_sensei.zip`, drops a README, opens the openWakeWord
Colab. `--check` does a mic sanity pass (verified live on this machine).
The training itself stays a user job (~1 h Colab) — the friction is gone.

### 3. Phase 5 breadth tools — `tools/breadth.py` (55 tools total)
`get_market_summary` (US+India indices, Yahoo), `get_watchlist_prices`,
`github_search_repos` + `github_user_profile` (public API, TTL-cached),
`days_until`, `timezone_now`, `utc_now` — all live-tested against the real
APIs. `tzdata` dep added (Windows zoneinfo needs it for non-local zones).
Real Google/Microsoft calendar sync = OAuth project → deferred (doc'd in
module); reminders stay the local schedule store.

### 4. Ambient proactive voice — NEW `ambient_voice.py` + standby announcer
SENSEI now SPEAKS in standby when a saved reminder falls due (the "Sir, the
Mark II is ready" moments), instead of only glowing:
- `ambient_voice.speak()` — edge-tts (her voice) → mp3 → soundfile →
  sounddevice playback, SAPI5 (pyttsx3) fallback when offline.
- Standby `_ambient_announcer` thread (8 s poll, 45 s cooldown): ambient
  mode only (never during sessions or quiet); pauses the wake listener
  while speaking (she can't trigger on her own voice) and re-arms after;
  removes the reminder ONLY after successful delivery (same rule as the
  in-session proactive agent); publishes a HUD alert line so the page shows
  it too. `SENSEI_AMBIENT_ANNOUNCE=0` disables.
- Watchlist / memory-review nudges deliberately not in this pass (need
  network polling + thresholds tuned so they never nag).

### Verified
- py_compile + node --check on all touched files.
- Compact round-trip on the real DB; STT cache (2nd call = 1 groq call);
  singleton lock (2nd acquire False); dashboard smoke (`wake_word` key +
  banner present); breadth tools called live (markets/GitHub/timezones all
  return sane data; fixed UTC-offset formatting `UTC+5:30` and added tzdata).
- Ambient announcer (patched speaker): due reminder spoken + cleared; 45 s
  cooldown suppresses repeats; quiet mode stays silent; failed speech keeps
  the reminder. All PASS. (Real audio out left for the user's live test.)

### Next / notes
- Ambient voice live test (user): set a reminder for 2 minutes out, keep the
  standby in ambient — she should speak it aloud once, and the HUD should
  show the amber "Reminder due" line.
- Open: watchlist/memory ambient nudges, real calendar sync, the wake-model
  training itself, and adopting standby at login (`hud-autostart on`).

---

## Hardening round — boot model probe + local deaf-proof STT + wake-mic resilience (September 4, 2026)

> FUTURE_PLANS breakage-table items #1, #2, #4 and #14. The theme: find
> problems at boot instead of mid-conversation, and never go deaf or die
> silently when a provider or the audio stack misbehaves.

### What was built
- **Boot probe for dead Gemini models (`llm_guard.py`) — NEW
  `probe_availability()`:** checks every Gemini engine in the chain against
  the account's `models.list` — a metadata call that burns ZERO generation
  quota, so it runs at every boot. Missing models are parked dead for the
  session up front (the same cooldown a live 404 gets), instead of wasting a
  rotation slot mid-turn. `voice_agent.py` runs it 3 s after startup on a
  background task — never delays the greeting. Verified live: 6/6 chain
  models listed (aliases like `gemini-flash-latest` DO appear in the list,
  so a miss really is a removal). Cross-provider engines (Groq/OpenRouter)
  are left to runtime rotation — the guard doesn't own their clients.
- **Local deaf-proof STT tier (`stt_guard.py` + faster-whisper dep):** when
  EVERY Groq Whisper model fails — 429s parked OR a full Groq outage —
  FallbackSTT now makes one local faster-whisper attempt (offline, free).
  `SENSEI_STT_LOCAL_MODEL` knob (`tiny`/`base`/`small`, default `tiny`, ~75 MB
  one-time download); int8 + CPU. RAM-gated at 800 MB free (like the local
  TTS tiers — seen live: at 570 MB free it correctly declined rather than
  crash the 4 GB machine). Model loads lazily on first fallback, never at
  boot. Bonus fix: non-quota Groq errors (5xx outage) now rotate to the next
  model instead of killing the turn immediately.
- **Wake-mic device resilience (`wake_word.py`):** the listener now logs the
  ACTUAL mic device name at start, and a monitor thread watches the stream —
  sounddevice gives no "device unplugged" event, so a headphone/Bluetooth
  swap used to kill wake-by-name silently. If the stream goes inactive while
  she's meant to be listening, it reopens with exponential backoff (3 s →
  60 s cap). Race-safe: a `stop()`/quiet that wins mid-reopen keeps the mic
  off, and replaced streams stand old monitors down (no duplicate opens).
- **Deps** — `faster-whisper>=1.1` (uv add OK). Config: `SENSEI_STT_LOCAL_MODEL`
  in `config.py` + `.env.example`.

### Verified
- py_compile clean on all touched modules.
- **LIVE probe** (real key): models.list returns all 6 chain models → all
  "ok", none parked, no quota spent.
- STT routing (patched network): outage path (non-quota errors rotate → 2
  Groq attempts → local) PASS; quota path (429s park → cycle → local) PASS;
  local-off path propagates the last Groq error cleanly; RAM gate observed
  live declining at 570 MB free.
- **REAL local transcription:** tiny model downloaded once and transcribed a
  sample wav correctly ("Good evening, boss…") — model now cached in the HF
  cache for production use.
- Wake monitor: reopen-with-backoff fires on a dead stream; identity guard
  stands down replaced streams.
- Console boot smoke (real LiveKit session): zero errors; log shows
  "FallbackSTT active … + local faster-whisper 'tiny' (RAM-gated)" and
  "Boot probe: 6/6 Gemini models verified; parked: none"; greeting spoken.

### Next / notes
- Local STT first-load latency is high (model load + download on this CPU) —
  it's an emergency deaf-proof tier, not a daily path. Groq stays primary.
- Live wake-cycle test pending (user): unplug/replug headphones while the
  standby is in ambient — the listener should recover within ~3-30 s.

---

## Session continuity BUILT — voice "goodbye" / "goodnight" now ends the session (September 4, 2026)

> FUTURE_PLANS near-term item. Previously the only session ends were the ~5 min
> silence timeout, the HUD button, or Caps Lock — saying "goodbye, boss" did
> nothing. Now SENSEI recognizes a real farewell, finishes her reply, then ends
> the session herself — and "goodnight" drops the standby into Quiet mode (mic
> off). (Also this session: finished the half-committed OpenRouter config that
> would have crashed voice_agent at startup, restored the .env.example docs,
> committed the whole FRIDAY 1+2 backlog + docs.)

### What was built
- **NEW `src/sensei/tools/session.py`** — MCP tool `end_session(reason)`
  (`'goodbye'` | `'quiet'`), registered → 47 tools. Docstring tells the model
  to call it silently ONLY on a clear farewell and to keep the farewell as its
  final reply. Routes through `hud_state.execute_command` (same path as the
  HUD's END SESSION button), so a standalone run without a live agent gets a
  clean "not running" message.
- **Graceful end, never a cut-off** (`voice_agent.py`) — `_end_after_turn()`:
  when an end is requested mid-conversation, SENSEI keeps talking; the session
  stops only once she's idle (2 s of quiet after finishing) — or 25 s deadline
  as a fail-safe. If the user speaks again during the wait, the end is
  cancelled (they changed their mind). `_request_end()` schedules it from any
  thread (tool call = FastMCP thread, keyword net = agent loop).
- **Two triggers, both land on the same graceful path:**
  1. The model calls `end_session` (natural-language farewell detection) —
     new "ENDING THE SESSION" block in the system prompt.
  2. Keyword safety net in the turn logger — strong phrases only
     (goodbye/bye/see you/goodnight/shut down/i'm done/that's all for now…),
     guarded against false positives: questions (ends with `?` or starts with
     what/why/can/tell me…), "remind me to…"/"say goodbye to…"-style
     requests, and turns > 60 chars never fire. Unit-checked over 21 cases.
- **Standby honors the reason** (`standby.py`) — the agent writes
  `sensei_end_request.json` (new `hud_state` helpers: `write_end_request` /
  `read_end_request` / `clear_end_request`) just before exiting. `_watch_agent`
  reads it on exit: `'quiet'` → session ends into Quiet (mic stays off, wake
  listener not re-acquired); anything else / no request → Ambient as before.
  Stale requests are cleared at every agent spawn so a leftover console-mode
  goodbye can never misfire.
- **Config** — none new; the HUD already renders quiet/ambient states.

### Verified
- py_compile clean on all touched modules (hud_state/voice_agent/standby/session).
- End-request file round-trip (write → read → overwrite → clear) passes.
- Farewell classifier: 21-case table — goodbye/goodnight/shut-up/i'm-done fire
  with the right reason; "what does quiet mode do?", "can you go to sleep",
  "remind me to say goodbye to grandma", "say goodbye to the team for me" and
  other questions/requests do NOT fire. PASS.
- **Standby integration (real subprocess):** a fake agent that writes
  `'quiet'` then exits → standby lands in quiet (state file quiet, mic off);
  `'goodbye'` and no-request → ambient. All three PASS.
- Tool registration: `end_session` present in the live FastMCP toolset (47
  tools) with the right description.
- Console boot smoke (real LiveKit session): clean startup, no errors, HUD
  serving, LLM chain + AEC warmup OK.

### Next / notes
- Live voice test pending (user): say "goodbye, boss" mid-conversation → she
  says farewell then the console exits; under standby she'd return to ambient.
  "goodnight, SENSEI" → quiet. The keyword net is the backstop if the model
  ever declines to call the tool.
- This makes the standby experience complete enough to adopt at login
  (`hud-autostart on`) — decision deferred by the user until the wake model
  is trained (still the one open FRIDAY item).

---

## FRIDAY Steps 1+2 BUILT — background standby + wake word (August 14, 2026)

> Design doc: `FRIDAY_STEPS_1_2_DESIGN.md` (approved). Build map followed.

### What was built
- **`wake_word.py`** — `WakeWordListener`: openWakeWord (0.6.0) ONNX model on
  the mic (sounddevice, 16 kHz / 80 ms frames), threshold + cooldown gating,
  `start()/stop()` = mic handoff. `available` is False until a model file
  exists (`models/sensei.onnx` or `SENSEI_WAKE_MODEL`) — no model = graceful
  skip, Caps Lock still works. Custom "SENSEI" model comes from the
  openWakeWord Colab (free, ~1 h, needs the user's voice samples).
- **`standby.py`** — `Standby` state machine (ambient / session / quiet):
  hosts the HUD (start_in_thread), listens for wake, hooks Caps Lock (tap =
  talk toggle, ~2 s hold = quiet; the key LED is forced via ctypes
  keybd_event counter-toggle, with a feedback guard for our own injection),
  spawns the agent hidden (`pythonw -m sensei console`, SENSEI_NO_HUD=1,
  CREATE_NO_WINDOW, idle env set) and watches it; on exit → ambient + mic
  re-acquire. No double-wake (live-proc check). A state-file watcher (1 s)
  re-publishes the agent's file writes onto the standby's in-process WS bus
  so the orb updates ~1 s live even though the agent is a separate process.
- **`voice_agent.py`** — opt-in idle watchdog: `SENSEI_SESSION_IDLE_MINUTES`
  (read from env directly → manual console stays 0/off); resets on every
  user turn, fires `stop_event` after N silent minutes → clean self-end.
- **`__main__.py`** — `standby` + `console` subcommands (`python -m sensei
  console` == `sensei-agent console`, needed for the hidden spawn).
- **`autostart.py`** — now writes `SENSEI-STANDBY.vbs` (`pythonw -m sensei
  standby`); `on` removes the legacy HUD-only VBS, `off`/`status` handle both.
- **Orb states** — ambient (dim violet, slow pulse) + quiet (dark, dim);
  `_agent_state` accepts them; page controls stay hidden in standby modes
  (LIVE_STATES whitelist).
- **Config** — `SENSEI_WAKE_MODEL`, `SENSEI_WAKE_THRESHOLD`, `SENSEI_WAKE_DEVICE`,
  `SENSEI_SESSION_IDLE_MINUTES` (default 5 for standby spawns), `SENSEI_QUIET_HOLD_SECONDS`.
- **Deps** — `openwakeword>=0.6.0`, `pynput>=1.8.2` (uv sync OK).

### Verified
- py_compile OK on all touched modules; standby boot smoke test: ambient
  start → wake gracefully skipped (no model) → Caps Lock hook active → ready.
- Unit-ish: session start releases mic + spawns agent (real subprocess),
  double-wake no-op, agent exit → ambient + mic re-acquire, quiet keeps mic
  off even if cleanup races it, caps-tap dispatch (ambient→session→end,
  quiet→ambient), state watcher publishes file changes to the bus,
  `/api/state` returns ambient/quiet, page has both labels + palettes,
  `python -m sensei standby --help` and `sensei-agent standby --help` route.

### User TODO (the one external dependency)
- Train the "SENSEI" wake model at the openWakeWord Colab
  (https://github.com/dscripka/openWakeWord): record ~15 × 3 s samples saying
  "SENSEI", download the .onnx, drop at `models/sensei.onnx` (or set
  `SENSEI_WAKE_MODEL`). Until then: Caps Lock only.
- To adopt: `uv run sensei-agent hud-autostart on` (standby starts at next
  login, replacing the HUD-only autostart).

---

## Live-test follow-ups — memory name fix, HUD hide bug, Gemini 503 rotation (August 14, 2026)

### 1. Memory correction that never landed (user's live console session)
- User tried to fix their name spelling mid-conversation; the turn died:
  gemini-3.6-flash 429 → QuotaGuard rotated to 3.5-flash → **503 "high
  demand" → unhandled → `Error in _llm_inference_task`** → the correction was
  never stored. The 503 was not classified by the guard (only 429/quota,
  404/dead, thought-signature were), so it re-raised and crashed the turn.
- **Fixed (`llm_guard.py`):** new `_is_server_busy_error()` (status 503 /
  "unavailable" / "high demand", walks the cause chain) included in the
  stream catch alongside quota errors → a busy model is parked ~60s and the
  turn continues on the next model (same path as 429). Rotation log message
  now says "unavailable (quota/busy)".
- **Memory fixed directly:** fact id=4 `User's name is Joel.` →
  `User's name is Joyal (J-O-Y-A-L).` (SQL update on the facts table).

### 2. HUD "Hide conversation & memory" was a no-op
- `.private` sets `display: grid`, which overrides the UA `[hidden]{display:none}`
  — so the panels were always visible and the toggle did nothing.
- **Fixed (`dashboard.py`):** added `[hidden] { display: none !important; }`
  at the top of the page CSS so the hidden attribute always wins.

### Verified
- Classifier unit checks: direct/chained/text-only 503 → True; unrelated 500
  → False; 429 still quota-not-busy; thought-signature untouched.
- Page HTML serves the `[hidden]` rule; py_compile OK on both files.

---

## HUD upgrade round — activity line, timestamps, bigger orb, page controls (August 14, 2026)

User picked: "Show what she's doing" + "Conversation with timestamps" +
"Bigger orb / bolder look" + "HUD controls".

### What was built
- **Live activity line** — `voice_agent.py` subscribes to LiveKit's
  `tool_execution_updated` (tool_call_started → tool_call_ended; call_id →
  name map) and publishes `tool` events through hud_state; the page shows
  "RUNNING · checking the weather…" under the status (humanized label map
  with snake_case fallback), fading after 3.5s. DONE/TOOL ERROR variants.
- **Conversation timestamps** — each turn shows HH:MM (`fmtTime`): from the
  DB row's `created_at` (snapshot/reconcile) or client time for live WS turns.
- **Bigger orb** — 180px → 240px, glow 90px/165px pulse, particles spawn
  further out (radius 138–180).
- **HUD controls** (console mode only; hidden when offline):
  - `hud_state.py`: `register_command_handler` / `execute_command` — the
    live agent registers a handler; standalone dashboards get
    `{"ok": false, "error": "SENSEI isn't running…"}` and the page hides
    the buttons.
  - `voice_agent.py`: `_command()` handles `mic` (session.input.
    set_audio_enabled), `speak` (session.output.set_audio_enabled), `status`,
    `end_session` (agent-loop `call_soon_threadsafe(stop_event.set)` → the
    entrypoint's `asyncio.Event().wait()` unblocks → clean shutdown → the
    worker exits; Ctrl+C path unchanged). Handler unregistered in `finally`.
  - `dashboard.py`: `POST /api/command`; page buttons MIC / SOUND / END
    SESSION call it; labels sync on wake (status round-trip).

### Verified
- py_compile clean (no SyntaxWarning — killed a `\b\w` Python-string-escape
  bug by replacing the regex with split/map/join); inline JS passes
  `node --check`; command registry round-trips with a fake handler;
  `/api/command` works over HTTP; page serves all new elements. The
  `[hidden]{display:none!important}` fix (earlier entry) also keeps the
  controls row hidden in standalone mode.

---

## HUD WebSocket zombie loop — endless `socket.send() raised exception` spam (August 14, 2026)

### Symptom (user: `uv run sensei-agent dashboard`)
- HUD tab opened but the page stayed blank/offline; the terminal spammed
  `asyncio: socket.send() raised exception.` every 2 s until Ctrl+C.

### Root cause
- The dashboard WS endpoint pushes a system-stats event every 2 s but **never
  consumes receive events**. When the browser's connection dies hard (RST —
  tab killed by AV/proxy/network), uvicorn's sansio protocol queues a
  `websocket.disconnect` event — but the endpoint never calls `receive()`, so
  it never learns.
- asyncio then marks the transport lost and silently drops every `write()`,
  logging `socket.send() raised exception.` from the 3rd write on (CPython
  `selector_events.py` `_conn_lost` branch). The endpoint keeps pushing every
  2 s → one warning per 2 s, forever. The browser never got its snapshot →
  blank page. (Clean WS closes were fine — those make the protocol raise, so
  the endpoint exited. Only hard kills zombied it.)
- Verified on this machine: the zombie reproduces — after an RST kill the
  endpoint stays subscribed and keeps sending into the void.

### Fix (`src/sensei/dashboard.py`)
- `ws_endpoint` now runs two tasks: `_pump` (the existing event/system push)
  + `_watch` (consumes `receive_text()`; raises on disconnect). First task to
  finish cancels the other, then unsubscribes. Dead connections now tear down
  within ~2 s: no zombie, no spam, and the page's 3 s reconnect gets a
  healthy socket.
- `main()` now checks `_port_free` first: if the HUD is already serving (e.g.
  the Windows autostart from login), it prints "already running" and opens
  the existing page instead of double-binding — Windows SO_REUSEADDR would
  let a second uvicorn bind 8090 and split/misroute incoming connections.

### Verified
- py_compile OK; happy path (snapshot + 2 s system events) still flows; clean
  close AND raw-RST kill both tear down (subscribers → 0); zero asyncio
  warnings; real headless Chrome holds the page (renders OFFLINE + CPU chip)
  and exits clean.
- Standalone `main()` with a busy port prints the "already running" line and
  returns without binding.

---

## HUD "Show reasoning" panel (August 14, 2026 — after the scratchpad)

### What was built
- **The scratchpad is now visible on demand**: a new opt-in "Show reasoning"
  button on the HUD reveals SENSEI's silent reasoning, streamed live while she
  thinks (dim italic "THOUGHTS · HH:MM" blocks, one per turn, violet pulse on
  the live block). Never persisted, only shown while the page is open and the
  button is on.

### How (plumbing)
- `llm_guard.py`: new `_ThinkingGoogleLLM` (google.LLM subclass) that injects
  `thinking_config` per-request via `extra_kwargs` (the plugin's own path
  rebuilds it to a bare `{thinking_level}` dict, dropping `include_thoughts`),
  and wraps each returned stream's `_parse_part` with `_thought_capture` —
  peeks at `part.thought` parts (streamed to the callback), then lets the
  plugin drop them. Thoughts never enter the stream → never spoken, never in
  the conversation context/memory. `QuotaGuardLLM(on_thought=...)` wires it;
  capture engines only for gemini-3 models (unchanged for the rest).
- `voice_agent.py`: `on_thought` → `hud_state.publish_event("reasoning", …)`.
- `dashboard.py`: reasoning button/panel + `case "reasoning"` handling;
  blocks close on each conversation item (turn boundary), capped at 8.

### Verified
- Units: chat() injects `{thinking_level, include_thoughts}` only when a
  callback is set; thought parts are captured AND dropped; non-thought parts
  untouched; guard builds capture engines only for gemini-3.
- **Live (1 req, gemini-3-flash-preview, thinking=low):** thought part arrived
  (`part.thought=True`, ~350 chars captured chunk-wise), the thought never
  produced a TEXT CHUNK (dropped), and the spoken reply stayed clean.
  NOTE: at `minimal` level + trivial turns the model often emits NO visible
  thoughts (that's by design) — set `SENSEI_THINKING_LEVEL=low` for more.
- Page renders button/panel; inline JS passes `node --check` (caught + fixed
  a Python-string-escape bug where `\'` vanished into a bare apostrophe).

---

## Phase 4 complete — internal scratchpad (August 14, 2026)

### Design: native Gemini thinking (NOT prompt/text-hacking)
- Chosen path: `thinking_config` → `thinking_level` (minimal/low/high) on the
  LiveKit google plugin. Gemini reasons silently; the plugin streams the
  thinking parts and **drops them before they reach the spoken stream**
  (it literally has a `part.thought → return None` guard). Zero prompt changes,
  zero text-stripping, zero TTS-leak risk, and the existing thought-signature
  machinery keeps function calling working.

### Implementation
- `config.py`: `SENSEI_THINKING_LEVEL` → `cfg.sensei_thinking_level`
  (default `minimal`, empty/`off`/`none` disables; invalid values → `minimal`).
- `llm_guard.py`: `QuotaGuardLLM(thinking_level=...)` passes
  `thinking_config` ONLY to engines whose model name contains `gemini-3` —
  the plugin raises ValueError for `thinking_level` on non-Gemini-3 models
  (that would break a rotated turn on `gemini-flash-latest`). Gemini 2.5-class
  models think by default anyway.
- `voice_agent.py`: wires `thinking_level=cfg.sensei_thinking_level`.
- `.env.example`: documented.

### Verified
- py_compile OK; unit check — `low` lands on all 5 gemini-3.* engines,
  `gemini-flash-latest` untouched; `None` → nothing.
- Config parse: env `high`→high, empty→None, absent→`minimal`.
- **Live probe (1 request on gemini-3-flash-preview — 3.6/3.5-flash were
  daily-quota-exhausted, which itself confirmed the rotation design):**
  `thinking_level=minimal` accepted (no 400) and "17 × 23" returned exactly
  `'391'` — reasoning happened and never leaked into the stream. PASS.

### Notes / next
- Latency: minimal adds little; if it ever feels slow, drop
  `SENSEI_THINKING_LEVEL=` (empty) in `.env`.
- Future: surface the (hidden) reasoning in the HUD as an optional
  "show reasoning" panel — would need include_thoughts plumbing.
- **FRIDAY Steps 1+2 (background agent + wake word) — design now APPROVED
  (see `FRIDAY_STEPS_1_2_DESIGN.md`) and is the next build.** (User picked the
  scratchpad first, which closed out Phase 4.)

---

## HUD autostart fix — died at login (August 14, 2026)

### Symptom (user: "built it to run at login, it didn't work")
- `SENSEI-HUD.vbs` was in the Startup folder and `hud-autostart status` said ENABLED,
  but after a shutdown/reboot nothing ever appeared on http://127.0.0.1:8090.
- Manual repro: `cscript SENSEI-HUD.vbs` spawned pythonw (2 procs = venv redirector
  + real interpreter) but the real one **died within ~1s**, port never served.

### Root cause (found via sitecustomize exception hook — 1 line)
- pythonw.exe (no console) gives the process **sys.stdout/sys.stderr = None**.
- uvicorn 0.51.0's `DefaultFormatter.__init__` calls `sys.stdout.isatty()`
  unguarded → `AttributeError: 'NoneType' object has no attribute 'isatty'` →
  `ValueError: Unable to configure formatter 'default'` inside `uvicorn.run()` →
  process exits. No WER event, no console — a totally silent death.
- Why it worked in tests from bash: bash/python gave pythonw real file handles,
  so `sys.stdout` was never None there. WScript.Shell.Run gives it nothing.

### Fix (`src/sensei/__main__.py` → `_setup_logging()`)
- Before the stream-reconfigure loop: if `sys.stdout`/`sys.stderr` is None, point
  it at `os.devnull` (real file, has `.isatty()`/`.write()`/`.reconfigure()`).
  Runs before every entry point (dashboard/agent/server); console launches are
  untouched because their streams are already real. Version-proof — works no
  matter what uvicorn does with the streams.

### Verified
- `cscript SENSEI-HUD.vbs` (the exact login path, no PYTHONPATH/sitecustomize):
  pythonw stays alive, **port 8090 → 200**, page serves, `/api/state` works.
- py_compile OK; no regression to console (streams real there → no-op).
- Diagnostics cleaned up (sitecustomize/launcher/log files all removed).

---

## FRIDAY roadmap — agreed direction (design APPROVED 2026-08-14 → next build)

> **The full approved design lives in [`FRIDAY_STEPS_1_2_DESIGN.md`](FRIDAY_STEPS_1_2_DESIGN.md)** —
> interaction model (from the MCU), modes (Ambient/Session/Quiet), triggers
> ("SENSEI" wake model + Caps Lock talk-toggle w/ LED + proactive nudges), the
> full scenario table, architecture (standby process → spawn agent, mic handoff),
> build map, and recorded decisions. Build against that doc; this section is the short form.

### The vision + steps (agreed with user)
FRIDAY feel = ambient, invisible, always there — you never open anything, you just talk.

1. **Background SENSEI** — the voice agent itself runs headless at login (like the
   HUD autostart), no terminal window; boots into quiet standby; the HUD orb is
   the only visible surface. Foundation for everything below. **Approved — build next.**
2. **Wake word — "SENSEI"** (custom-trained, matches her name; user rejected
   "hey jarvis"). Local engine: openWakeWord (free, no key, CPU, small RAM —
   preferred; Picovoice Porcupine free tier is the alternative). **Approved — build next.**
3. **Hold-to-talk hotkey** — **chosen: Caps Lock as a talk TOGGLE, the key LED is the
   "listening" indicator.** **Approved — build with Steps 1+2.**
4. **Orb as the surface** — small always-on-top orb window (click-to-talk, shows
   state) instead of a browser tab. (Future.)
5. **Voice/brain upgrades on the NEW laptop** — jane local voice, faster
   responses, local-LLM options so she works offline. This laptop (4 GB) stops at 4.

### User decisions captured in the design
- Wake phrase = **"SENSEI"** (name must match — "Hey Jarvis" rejected).
- **Quiet mode** = mic fully off (crowds / don't-want-it days): "goodnight, SENSEI"
  or hold Caps Lock ~2 s; re-enter with Caps Lock or "good morning, SENSEI".
- Sessions stay open (no re-wake); cold-start speech gets a one-time gentle cue.
- Autostart: standby replaces the HUD-only autostart (HUD folded in).
- New dep for the hotkey hook (pynput or keyboard) — accepted.

### Questions user asked (answered, worth remembering)
- **Autostart runs at EVERY login** — yes, that's its job; `hud-autostart off` removes it.
- **No internet at login?** — HUD is fully local (gray orb, system stats, memory
  read all work offline). SENSEI needs internet for everything (Groq STT / Gemini
  LLM / Edge TTS) — she goes quiet, never crashes. Honest cloud-design limit.
- **"Terminal runs commands when browser opens"** — that terminal IS SENSEI
  (LiveKit console mode = mic/speaker + logs). Expected, not a bug; Step 1 moves
  her behind the scenes so only the orb shows.

---

## HUD redesign — orb + privacy + one-command start (this session)

### What was built
- **NEW `src/sensei/hud_state.py`** — tiny JSON state file (`Documents/sensei_notes/sensei_hud_state.json`) shared by the voice agent (writer) and HUD (reader). Atomic write-then-rename; deleted on session end.
- **`src/sensei/dashboard.py` redesigned** — single centered column, big state orb on top (data-state driven), one-line status + sub-text under it, compact SYSTEM chips (CPU/RAM/DISK/BATT) below. CONVERSATION + MEMORY are **hidden by default** behind a "Show conversation & memory" reveal button (privacy) and only render while the page is open.
  - Orb colors: idle=soft blue pulse, listening=cyan (fast pulse), thinking=amber, speaking=green (+ expanding wave ring), initializing=purple, offline=dim gray, error=red.
  - `/api/state` now returns `agent_state` read from the state file (stale after 120s → offline, covers hard-killed consoles).
  - NEW `start_in_thread()` — runs uvicorn in a daemon thread, auto-opens the browser after 1.5s, returns False if the port is busy (existing HUD already serving).
- **`src/sensei/voice_agent.py`** — subscribes to LiveKit's `agent_state_changed` (states: idle/listening/thinking/speaking/initializing) and mirrors each to the state file; clears it in the `finally` block on session end.
- **`src/sensei/__main__.py`** — one-command start: `sensei-agent console` now auto-starts the HUD thread + opens the browser before handing control to LiveKit. Opt out with `SENSEI_NO_HUD=1` or `--no-hud` (token stripped from argv so LiveKit doesn't choke on it).

### Verified
- py_compile OK on all touched modules.
- State file write/read/clear round-trip works; `/api/state` returns agent_state (offline when absent/stale).
- `start_in_thread()` serves the page on a free port; returns False (no crash) when the port is already in use.
- `--no-hud` stripping doesn't break the `console` argv.

### Docs updated
- `.env.example`: `SENSEI_NO_HUD` documented.
- `README.md`: Development section now shows `console` as the one-command start (HUD included) with standalone `dashboard` still available.

## HUD Windows autostart (this session)

- **NEW `src/sensei/autostart.py`** — writes `SENSEI-HUD.vbs` into the per-user
  Windows Startup folder (`%APPDATA%\...\Startup`). The VBS runs
  `pythonw.exe -m sensei dashboard` headless (no window) at login, so the HUD
  is always up at http://127.0.0.1:8090; the orb stays gray until `console` runs.
- CLI: `uv run sensei-agent hud-autostart on|off|status` (also `python -m sensei
  hud-autostart ...`). Regenerate with `on` after moving the project folder.
- `dashboard.start_in_thread()` now opens the browser even when the port is
  already in use (the autostart HUD) — so `console` always lands you on the page.
- pythonw-safety: `print()` calls in `dashboard.main()` / console HUD block are
  guarded for `sys.stdout is None` (headless launch), and log messages are ASCII.

### Next session
1. **User live test** (autostart — they couldn't reboot today, so it's unverified until
   their next login):
   a. After next login the HUD should already be up on http://127.0.0.1:8090.
   b. `uv run sensei-agent console` should say "already running - opening existing page" and pop the browser.
   c. Watch the orb cycle: gray → purple (boot) → blue (idle) → cyan (talking) → amber (thinking) → green (speaking).
   d. "Show conversation & memory" — personal data appears only when clicked.
   e. `uv run sensei-agent hud-autostart off` removes the login entry (keep it ON for now).
2. **PENDING DECISION — FRIDAY Steps 1+2** (background SENSEI + wake word): user
   asked for the concrete design before anything is built. When they say go:
   - Step 1: run the agent headless at login (same autostart pattern as the HUD),
     no terminal, standby state, orb as the only surface.
   - Step 2: local wake word "Hey SENSEI" (openWakeWord preferred — free, no key,
     CPU-only; check RAM cost on the 4 GB machine before committing).
   - Keep `console` mode working as-is (it's the fallback/backup).

---

## Dashboard v1 + STT rotation bump (earlier session)

### Live test result (user, 19:07–19:09 log)
- Memory WORKED end-to-end: "name is Joyal (J-O-Y-A-L)" + "lives in Kottayam" stored
  and recalled (after Fix 2 let the spelling correction overwrite the wrong
  "Joel" fact). User confirmed: "it remembered my name and spelling and where I live".
- Thought-signature fix (previous entry) also held.

### 1. Third Groq STT model (fewer deaf moments)
- `.env` + `.env.example`: `GROQ_STT_MODELS` now
  `whisper-large-v3,whisper-large-v3-turbo,distil-whisper-large-v3-en` — each
  model has its own per-minute quota bucket. Verified config parses 3 models.

### 2. Phase 6 — Dashboard v1 (NEW `src/sensei/dashboard.py`)
- Local web HUD, run on demand (NOT a background service):
  `uv run sensei-agent dashboard` (or `uv run python -m sensei dashboard`,
  or the new `sensei-dashboard` console script) → http://127.0.0.1:8090.
  Args: `--host` (default 127.0.0.1, local only), `--port` (default 8090;
  8000 belongs to FastMCP SSE).
- Panels: CONVERSATION (live turns from the memory DB — updates while SENSEI
  talks), MEMORY (facts list w/ category tags), SYSTEM (CPU/RAM/disk/battery
  via psutil). Dark theme, animated orb; live WebSocket events (state / conversation / memory / system pushed by the server) with a 5s HTTP fallback poll for standalone HUDs.
  Read-only DB access (URI mode=ro); works even when SENSEI isn't running
  (shows last session).
- ZERO new deps: FastAPI + uvicorn already installed (transitive via fastmcp),
  psutil is a declared dep.
- CLI wiring — **all three forms work**: `uv run sensei-agent dashboard`
  (routed in `run_agent` before LiveKit CLI takes over), `uv run sensei-dashboard`
  (console script in pyproject), `python -m sensei dashboard` (subcommand).
- **Bugs found & fixed during test:** ① the `🚀` in the startup print crashed
  on Windows cp1252 consoles (`UnicodeEncodeError`) before uvicorn started —
  replaced with ASCII-only output. ② `sensei-agent dashboard` originally
  failed with "No such command" (LiveKit CLI doesn't know our subcommand) —
  `run_agent` now routes argv[1]=="dashboard" to the dashboard, stripping the
  token before the dashboard's own argparse (same strip added to the
  `python -m sensei dashboard` dispatcher + `--host`/`--port` accepted there).
- Verified: py_compile OK; live smoke test — `/api/state` returns
  conversation/facts/system (real DB: 2 facts, 17 turns), `/` serves the page;
  `uv run sensei-dashboard --help` works.

### Docs updated
- `SENSEI_Master_Document.md`: tech-stack table (STT 3 models; memory +
  backend + frontend rows now Built), architecture block (memory/dashboard out
  of "planned", wake word stays planned), Phase 3 → ✅ Built (v1), Phase 6 →
  🚧 in progress (dashboard built), key-files table + dashboard/memory rows.
- `README.md`: roadmap table (Phase 3 ✅, Phase 6 🚧) + dashboard command in
  Development section.

### Next session (from here, historical)
- The v1 tweaks (auto-open browser, live speaking state) were all superseded by
  the HUD redesign above; remaining optional: `--host 0.0.0.0` for phone access.
3. Remaining roadmap: Phase 5 breadth (markets/GitHub/calendar), wake word,
   internal scratchpad (Phase 4), demo video.

---

## Fixes applied — thought-signature crash + memory correction (this session)

### Live log findings (user's paste, 19:07–19:09)
- Clean startup (no paging error), EdgeTTS (Aria) all session, smooth. Memory
  WORKED: "name is Joel (J-O-Y-E-L)" + "lives in Kottayam" both stored via
  `store_memory`, tool calls visible in log. Endpointing delay now 1.0s as
  configured. Quota guard rotated models on the frequent 429s (free tier is
  now 5 req/min/model) — that part worked.
- **Crash:** user corrected the name → `store_memory` skipped it as a
  near-duplicate → then the turn died with `400 Bad Request: Function call
  is missing a thought_signature` (position 9, function `default_api:store_memory`).

### Fix 1 — Gemini 3 thought-signature crash on model rotation (`llm_guard.py`)
- **Root cause:** Gemini 3 requires every function call replayed in a
  conversation to carry the `thought_signature` the calling model attached
  to it. The LiveKit google plugin stores these per-LLM-instance
  (`google.LLM._thought_signatures`), but `QuotaGuardLLM` keeps a SEPARATE
  `google.LLM` per model — so when a turn rotated mid-conversation (3.6-flash
  429 → 3.5-flash), the new engine had an empty signature store and Google
  rejected the history with the 400 above. Known Gemini 3 issue (livekit
  agents#4767, n8n/adk threads); the trigger here is our rotation design.
- **Fix (a):** one shared `_thought_signatures` dict is now assigned to every
  guard engine at construction, so a signature captured on any model is
  available to whichever model continues the turn.
- **Fix (b):** new `_is_thought_signature_error()` classifier + `_next_available()`
  (scan without parking). In `_QuotaGuardStream.__anext__`, a thought-signature
  error now routes to the next model instead of crashing; if every model
  rejects, the turn speaks the short fallback line. Models are NOT parked for
  this error (it's context-bound, not a model fault). Quota path unchanged.

### Fix 2 — corrections now overwrite, not get swallowed (`memory_store.py`)
- **Root cause:** `add_fact` Jaccard dedupe flagged "Joel (J-O-Y-E-L)" vs
  "Joyal (J-O-Y-A-L)" as a duplicate (shared letters j-o-y-l → 0.70, and 'a'
  is a stopword so it never counted) and silently dropped the correction.
  The wrong name stayed stored; the right one was lost.
- **Fix:** `add_fact` now updates the existing fact in place when a
  near-duplicate's TEXT DIFFERS (correction wins, category preserved unless
  the correction names one); identical repeats still skip silently. The
  `store_memory` tool docstring updated to match.

### Verified
- py_compile OK (llm_guard, memory_store, tools/memory).
- Tests: correction updates in place (1 fact, new text, category kept),
  identical repeat skips, unrelated fact stored new; guard shares ONE
  signature store across all 3 engines (sig on engine 0 visible on engine 1);
  thought-signature classifier; routing test — thought-sig error goes via
  `_next_available` and the turn continues, quota error still via
  `_pick_available` (no regression).

### Next session
1. Live test: after tools are used and a rotation happens, the turn must
   NOT 400-crash. Say "remember, my name is Joyal J-O-Y-A-L", then ask
   "what do you remember about me?" — SENSEI must now say **Joyal** (the
   stored "Joel" fact will be corrected once re-stated, thanks to Fix 2).
2. Remaining knobs: `SENSEI_EDGE_VOICE` (try `en-US-JennyNeural` if Aria
   sounds robotic), `SENSEI_ENDPOINTING_DELAY`, 3rd Groq STT model
   (`distil-whisper-large-v3-en`) to reduce deaf moments. ElevenLabs key
   still rejected by the server.

---

## Save point — August 13, 2026 session (earlier)

### Docs now match the code (source of truth = the code)
- `SENSEI_Master_Document.md` + `README.md` updated: Gemini LLM + QuotaGuardLLM,
  Groq Whisper rotation, 4-tier voice ladder + PocketTTS jane, memory/dashboard
  marked planned (not built). `.sensei-rules.md` status section refreshed
  (rate-limit fallback checkbox ticked).
- NEW `/.env.example` (placeholders only — README's `cp .env.example .env` now works).
- Cleanup: deleted empty junk dir `D…senseisrcsenseitools`, stale duplicate
  `.sensei_rules.md` (underscore), and its `.gitignore` line.

### Fixes applied (this session)
1. **Mid-turn TTS crash → continue on fallback** (`tts_fallback.py`):
   - Edge/Kokoro/Pocket SynthesizeStreams now record completed sentences into
     a shared `progress` list (new `progress=` kwarg on their `stream()`).
   - `FallbackSynthesizeStream._continue_on_fallback()`: on a mid-stream crash
     after partial audio it cancels the feed task, drains remaining LLM text
     (≤1.5s `_FALLBACK_DRAIN_TIMEOUT`), strips already-spoken sentences
     (`_strip_spoken_prefix`), and speaks the unspoken remainder on the next
     tier. Falls to EdgeTTS at the same 24 kHz (no pitch issue); a SAPI5
     22 kHz tail would be slightly pitch-shifted in a rare double-failure.
   - `_reset_pocket_after_crash()`: a crashed PocketTTS model is dropped
     (`engine.close()`) and lazily reloaded on the next utterance (~10s once).
2. **Endpointing** (`voice_agent.py`): `turn_handling={"endpointing": {"min_delay": 1.0}}`
   (was 0.3s default) so SENSEI waits for the user to finish — fixes cut/merged
   sentences. Tune via `SENSEI_ENDPOINTING_DELAY` in `.env` (try 0.7–1.5s).
- Verified: py_compile OK (tts_fallback/voice_agent/tts_engine); smoke tests
  passed (prefix-strip logic, progress wiring ×3 engines, foreign-engine
  isolation, ladder stream wiring).

### Resolved — voice stutter → hybrid mode (implemented this session)
- jane decodes slower than real-time on this CPU → `flush audio emitter` +
  `inference slower than realtime` on long replies. User decided: **use what
  works now; design the ideal voice on the future laptop.**
- Chosen + implemented: **hybrid** — `HybridTTS`/`HybridSynthesizeStream` in
  `tts_fallback.py` routes each completed sentence by length: short (≤
  `SENSEI_HYBRID_MAX_CHARS`, default 80) → jane (streaming local), long →
  EdgeTTS (cloud, never stutters). Voice switches only at sentence boundaries.
  Progress tracked (crash continuation still works). Preflight preloads the
  Pocket model when HybridTTS leads.
- **`SENSEI_TTS_ENGINE` in `.env` is now `hybrid`** (was `pocket`). To revert:
  `pocket` = jane always, empty = EdgeTTS default ladder.
- Verified: py_compile OK; smoke tests — routing (short→jane, long→EdgeTTS),
  progress tracking, hybrid ladder shape (HybridTTS leads).

### Live log findings (user's paste, 21:25–21:29)
- 3+ minute session; quota guard + STT guard both worked (gemini-3.6-flash +
  3.5-flash hit daily 20-request budgets → rotated to 3-flash-preview).
- PocketTTS crashed once with `could not execute a primitive` (torch quantized
  linear_dynamic — likely RAM pressure right after Chrome opened) → now handled
  by fix 1.
- STT misheard one utterance as Punjabi script; endpointing cut/merged turns →
  addressed by fix 2.

### Phase 3 — Memory & Context (implemented this session)
- **NEW `src/sensei/memory_store.py`** — SQLite store at
  `Documents/sensei_notes/sensei_memory.db` (same folder as reminders; WAL
  mode; stdlib sqlite3 only, no new dependency):
  - `conversation_log` table — every user/assistant turn (logged via the
    session's `conversation_item_added` event hook in `voice_agent.py`).
  - `facts` table — durable facts with category + usage counters; keyword
    search (`search_facts`) with Jaccard-based near-duplicate skip; recent
    facts; list; clear.
  - `build_context_block()` — small prompt digest (top facts + last turns),
    injected into the system prompt at session start; empty memory adds 0
    tokens.
  - Review nudge: `nudge_due()`/`mark_nudge_done()` via a `meta` table;
    wired into the greeting (env `SENSEI_MEMORY_NUDGE_EVERY`, default 25).
- **NEW `src/sensei/tools/memory.py`** — MCP tools: `store_memory`,
  `search_memory`, `list_memories`, `clear_memory(confirm)` (registered in
  `tools/__init__.py`). System prompt now tells the LLM to call
  `store_memory()` silently for things worth remembering, `search_memory()`
  for pre-session context, and to only list/clear on explicit ask.
- No extra LLM quota: facts are stored via the normal tool-calling flow, no
  separate extraction calls. No embeddings (keyword recall only, by design).
- Verified: py_compile OK; store unit tests (log/search/dedupe/nudge/clear),
  context block, and tool registration (46 tools) all pass.
- TODO next session: live test — say something worth remembering, then ask
  "what do you remember?" in a later turn.

### Session outcome — low-RAM crash → guard + EdgeTTS default
- User's live run failed to start: PocketTTS model load threw Windows
  **os error 1455 "paging file is too small"** (machine out of memory), then
  LiveKit's own task crashed on a 372 KiB allocation, session collapsed.
  Root cause: 4 GB laptop + torch + ~1 GB PocketTTS + other apps = no RAM.
- The preflight safety net worked (tier disabled, fell back) — but the load
  attempt itself starved the machine, so the model must not even be tried.
- **Fixed:** `_memory_ok_for_local_tts()` in `tts_fallback.py` — preflight
  checks free RAM via `psutil` (already a dep) and skips the local model
  entirely when free < `_LOCAL_TTS_MIN_FREE_MB` (1500 MB), marking the tier
  broken for the session. Also guards the successful-load path unchanged.
- **`.env`: `SENSEI_TTS_ENGINE` is now empty** (default EdgeTTS ladder — no
  local model at startup). User chose EdgeTTS for now; jane/hybrid code is
  intact for the future laptop (flip the env var to re-enable).
- Verified: py_compile OK; guard tests — low-RAM skips preload + disables
  tier, enough-RAM preloads, default ladder builds with EdgeTTS lead.
- Note: on this machine jane needs more free RAM (close Chrome etc.) or a
  bigger Windows pagefile; otherwise the guard keeps it off automatically.

### Next session
1. Live test `uv run sensei-agent console` (EdgeTTS default — no local
   model): (a) startup should be clean and quick now; (b) voice = EdgeTTS
   (Aria) — user may want to try a softer `SENSEI_EDGE_VOICE`; (c) check
   endpointing feels natural (tune `SENSEI_ENDPOINTING_DELAY`); (d)
   **memory** — say "remember that …", then in a later turn ask SENSEI
   what it remembers.
2. Optional: voice cloning from ~10s `.wav` (closest to a FRIDAY-like voice);
   convert fake-sounddevice tests to pytest.
3. ElevenLabs key in `.env` is rejected by the server — renew or leave disabled.

---

## History — earlier sessions (below)

## What exists now

| Path | Status | Notes |
|---|---|---|
| `src/sensei/tts_engine.py` | **NEW (this session)** | Standalone Kyutai PocketTTS engine — see API below |
| `examples/tts_demo.py` | **NEW (this session)** | Run: `.venv\Scripts\python examples\tts_demo.py --voice jane --llm` |
| `pyproject.toml` | modified (this session) | added `pocket-tts>=0.1`, `sounddevice>=0.5` |
| `uv.lock` | updated | `uv sync` installed pocket-tts==2.1.0, torch, scipy, safetensors, … |

Pre-existing uncommitted work from an earlier session (NOT ours, leave alone):
`.gitignore`, `src/sensei/__main__.py`, `src/sensei/config.py`,
`src/sensei/tts_fallback.py`, `src/sensei/voice_agent.py`,
`src/sensei/llm_guard.py` (untracked). These are the 4-tier voice ladder
(EdgeTTS → ElevenLabs → Kokoro → SAPI5) + Gemini quota guard.

## tts_engine.py public API (all local/offline, CPU-only)

```python
from sensei.tts_engine import PocketTTSEngine, get_engine

engine = PocketTTSEngine()      # voice="jane" default (FRIDAY-style pick)
engine.load()                   # model loads once, stays resident (~95MB int8 + torch runtime)
engine.speak("Good morning, boss.")
engine.set_voice("cosette")     # instant — cached .safetensors reload
engine.stream_llm_response(llm_text_chunks)   # sentence-level streaming
engine.save_wav(text, "out.wav")
```

Env knobs (`.env` or shell): `SENSEI_POCKET_VOICE`, `SENSEI_POCKET_QUANTIZE`,
`SENSEI_POCKET_LANGUAGE`, `SENSEI_POCKET_CACHE_DIR`, `SENSEI_POCKET_TEMP`,
`SENSEI_POCKET_EOS_THRESHOLD`, `SENSEI_POCKET_PREBUFFER_MS` (250),
`SENSEI_POCKET_LATENCY_MS` (200).

## Anti-stutter design (the point of this session)

Playback is **pipelined**: synthesis runs in a background thread feeding a
bounded queue (64 chunks) while playback runs in the caller thread. The next
sentence decodes *while* the current one plays — the structural fix for
stammering when the local CPU decodes slower than real-time. Plus ~250ms
prebuffer + deep ring buffer. `stream_llm_response` plays the whole reply
through ONE audio stream (no per-sentence gaps). First audio ≈ 300–450ms.

## Validated (all green, fake-sounddevice tests, no model download needed)

- compile: `py_compile` OK on both new files
- pipeline: long/short playback, pre-audio + mid-playback synthesis errors,
  device-error path (no hang), short-utterance sentinel (was a real deadlock,
  fixed), single-stream LLM replies, set_voice no-op + rollback
- default voice = jane

## TODO / next session plan

1. **DONE — user ran the live audio test: smooth, no stutter, jane approved.**
2. **DONE — PocketTTS wired into the LiveKit agent** (this session):
   `PocketTTS` / `PocketChunkedStream` / `PocketSynthesizeStream` added to
   `src/sensei/tts_fallback.py`; `build_voice_ladder()` now honours
   `SENSEI_TTS_ENGINE=pocket` (PocketTTS leads + Kokoro skipped) and
   `preflight_voice_ladder()` preloads the model (with safe fallback if the
   load fails). `.env` now has `SENSEI_TTS_ENGINE=pocket`. Validated: compile
   OK, ladder = PocketTTS → ElevenLabs → EdgeTTS → SAPI5, real synthesis OK
   (first load ~20s, then resident). NOTE: preflight reported the ElevenLabs
   key in `.env` is **rejected by the server** — tier auto-disabled, falls
   back to EdgeTTS. Consider renewing it or leaving it disabled.
3. Optional: voice cloning from a ~10s `.wav` sample (closest path to an
   actual FRIDAY-like voice); convert fake-sounddevice tests to pytest.
   Live test of the agent itself is still pending (launch + agents-playground).
4. **DONE — voice polish round (this session), user is running `console` mode:**
   - `SENSEI` pronunciation fixed: the SentencePiece tokenizer garbled the
     word (user heard it as something else). `_normalize_speech_text()` now
     rewrites SENSEI/SENSEI's → "sen say"/"sen say's" (word-boundary safe;
     "sense", "senses", "sensitive" untouched). User chose the "sen-say"
     (Japanese-style) pronunciation.
   - **Root cause of the "voice feels off" — whole-sentence buffering:**
     `PocketSynthesizeStream._speak` previously synthesised each sentence in
     ONE blocking executor call and only pushed audio when it finished — the
     log showed `tts_ttfb: 8680ms` (8.7s of silence on long replies) plus
     repeated `flush audio emitter due to slow audio generation` while the
     slow CPU ground through the rest. New `_pocket_stream_synthesize()`
     async generator runs the blocking generator on a worker thread and
     hands each decoded PCM chunk to the event loop via
     `call_soon_threadsafe` + unbounded `asyncio.Queue`; `_speak` pushes each
     chunk to the LiveKit emitter the moment it arrives. First chunk now
     ≈0.47s warm (was 8.7s); audio flows continuously instead of stalling.
     `_pocket_synthesize` (buffered) retained for the non-streaming
     `PocketChunkedStream` path. Validated: compile OK, normalizer regressions
     OK, streaming smoke test OK.
   - Voice direction settled: **jane stays** (user explicitly rejected
     EdgeTTS/Neerja as robotic). No .env changes needed this round.
5. Known remaining nits: `inference is slower than realtime` warnings will
   still appear on very long replies on this CPU (inherent to local
   synthesis), but words are no longer cut off mid-sentence by emitter
   flushes. Gemini free-tier 429 quota errors are handled by QuotaGuardLLM
   (auto-rotates to next fallback model).
6. **DONE — Gemini 429 fix (this session).** Root cause found via live
   probe: the free tier is ~5 requests/min PER MODEL, and the old guard
   rotated one-way and never came back — so a long conversation hit the
   "burned through the budget" wall even though each model's clock resets
   in ~60s. Rewrote `src/sensei/llm_guard.py`:
   - Cyclic rotation: `_pick_available()` scans the chain and returns to a
     model once its per-model cooldown expires (server retry delay floored
     at 30s, default 60s). Models come back — no more permanent wall.
   - Dead-model detection: 404 models are parked for the whole session
     (monotonic max() so a later re-park can't downgrade the infinite
     cooldown — reviewer-found bug, regression-tested).
   - `chat()` starts on the first healthy model instead of the parked one.
   - Fallback text now says "about a minute" (was "a few hours").
   - `config.py` fallback chain updated to verified models (probe OK):
     gemini-3.5-flash, gemini-3-flash-preview, gemini-3.1-flash-lite,
     gemini-3.5-flash-lite, gemini-flash-latest. **gemini-2.5-flash was
     dropped — it now returns 404 (dead).** Validated: compile OK, 17-unit
     logic tests OK, dead-cooldown regression OK, real chain loads OK.

7. **DONE — "back-to-back errors + deaf agent + log flood" fix (this session).**
   User log showed the LLM guard WORKING (rotations visible: 3.6-flash →
   3.5-flash → 3-flash-preview → 3.1-flash-lite) but the session still died
   because **Groq STT (whisper-large-v3) hit its own 20 requests/min free
   tier** — SENSEI went deaf, so no replies ("voice broke"). Also the
   terminal flooded with pocket_tts decode lines + SSE pings ("endless
   commands"). Fixed:
   - NEW `src/sensei/stt_guard.py` — `FallbackSTT`: non-streaming `stt.STT`
     that rotates Groq Whisper models (whisper-large-v3 ↔
     whisper-large-v3-turbo, separate quota buckets) on 429, parking the
     exhausted model ~60s. Implements `_recognize_impl` (base wraps with
     retry/metrics); uses `openai.OpenAI` sync client on a dedicated
     ThreadPoolExecutor (so STT never queues behind TTS on the shared pool);
     empty model list raises a clear error; all-cooling cycles each model
     once. Live-verified: BOTH models reachable with the real key.
   - `voice_agent.py` now uses `FallbackSTT(models=cfg.groq_stt_models)`.
   - `config.py` added `GROQ_STT_MODELS` (default
     whisper-large-v3,whisper-large-v3-turbo).
   - `__main__.py` quiets pocket_tts/sse_starlette/mcp.server → WARNING and
     livekit.agents.inference → ERROR (kills the console flood).
   - `llm_guard.py`: **daily-quota detection** — the 3.6-flash error in the
     user's log was a *daily* limit (quotaId …PerDay…, limit 20); the guard
     was parking it only ~30s and retrying all day, burning requests. Such
     models are now parked for the session (like 404s). Retry-delay regex
     widened to also match Groq's "try again in Xs".
   - Reviewer feedback all applied (empty-models guard, all-cooling cycle,
     daily-quota park, dedicated executor, constant reuse). Validated:
     compile OK, 12 unit checks OK, daily/per-minute classification OK,
     real 2-model STT smoke OK.

## Live audio test (do this now)

```bash
.venv\Scripts\python examples\tts_demo.py --voice jane --llm
```

Type a prompt, hear SENSEI reply. Type `quit` to exit. **Bring back next
session:** ① smooth or still stuttery? ② first-audio feel (snappy/sluggish)?
③ voice pick confirmed (jane)? ④ any console warnings/errors? ⑤ paste the
console output if anything looks off.

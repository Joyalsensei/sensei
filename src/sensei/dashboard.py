"""SENSEI dashboard — the HUD orb + a small local web page.

Run it on demand (it is NOT a background service):::

    uv run sensei-agent dashboard          # standalone, or:
    uv run sensei-agent console            # console auto-starts the HUD too
    # then open http://127.0.0.1:8090 in a browser

What the page shows, live:

* **The orb** — SENSEI's current state, pushed over a WebSocket the moment
  it changes (``console`` mode runs the HUD in-process with the voice agent,
  so ``state`` / ``conversation`` / ``memory`` events stream straight from
  SENSEI to the page):

      idle → soft blue pulse (waiting for you)
      listening → cyan (you're speaking)
      thinking → amber (LLM / tool work)
      speaking → green (TTS playing)
      booting → purple (session starting)
      offline → dim gray (agent not running)
      error → red (rare)

* **System chips** — CPU / RAM / disk / battery (via psutil, already a dep);
  the server pushes these over the same socket every 2 s.

* **Conversation + memory** — *hidden by default* (privacy). They only appear
  when you click the "show" button, and only while the page is open.

Event flow: ``hud_state.publish_event()`` (called by the voice agent and the
memory tools) → an in-process subscriber in the WebSocket endpoint → the
browser. No polling in the normal ``console`` mode. For a *standalone* HUD
watching a separate agent process, the page keeps a slow 5 s fallback poll of
``/api/state`` so it still sees file-based state changes.

Deliberately lightweight: FastAPI + uvicorn are already installed (transitive
deps of fastmcp); the memory DB is opened read-only. Run with ``--port`` to
change the port (default 8090 — 8000 belongs to the FastMCP server) and
``--host`` to bind elsewhere (default 127.0.0.1 — local only).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import socket
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any

import psutil
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import HTMLResponse

from sensei import hud_state
from sensei.memory_store import _DB_PATH

logger = logging.getLogger(__name__)

_DEFAULT_HOST = "127.0.0.1"
_DEFAULT_PORT = 8090
# After this long without a heartbeat the state file is treated as stale —
# covers a hard-killed console where the "session ended" cleanup never ran.
_STALE_AFTER_S = 120

app = FastAPI(title="SENSEI Dashboard", docs_url=None, redoc_url=None)


# ── Data ─────────────────────────────────────────────────────────────────────

def _read_db() -> sqlite3.Connection | None:
    """Open the memory DB read-only (None when it doesn't exist yet)."""
    path: Path = _DB_PATH
    if not path.exists():
        return None
    try:
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return None


def _recent_conversation(limit: int = 40) -> list[dict[str, Any]]:
    conn = _read_db()
    if conn is None:
        return []
    try:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT role, text, created_at FROM conversation_log "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in reversed(rows)]


def _facts() -> list[dict[str, Any]]:
    conn = _read_db()
    if conn is None:
        return []
    try:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT text, category, created_at, times_used FROM facts ORDER BY id DESC LIMIT 50"
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def _agent_state() -> str:
    """SENSEI's live state, or ``offline`` when she isn't running/stale."""
    raw = hud_state.read_state()
    ts = raw.get("ts")
    if not ts or time.time() - float(ts) > _STALE_AFTER_S:
        return "offline"
    state = str(raw.get("state", "offline"))
    return state if state in ("idle", "listening", "thinking", "speaking", "initializing", "ambient", "quiet") else "offline"


def _wake_model_present() -> bool:
    """True when a trained wake-word model file exists (wake-by-name on).

    Resolves SENSEI_WAKE_MODEL (env) or the default models/sensei.onnx next
    to the project. Deliberately env/file-based — importing ``cfg`` here
    would force LiveKit credentials even for the standalone offline HUD.
    """
    import os

    raw = os.environ.get("SENSEI_WAKE_MODEL", "").strip()
    if raw:
        return Path(raw).exists()
    return (Path(__file__).resolve().parent.parent.parent / "models" / "sensei.onnx").exists()


def _system_stats() -> dict[str, Any]:
    vm = psutil.virtual_memory()
    disk = psutil.disk_usage(str(Path.home().drive + "\\") if Path.home().drive else "/")
    stats: dict[str, Any] = {
        "cpu_percent": psutil.cpu_percent(interval=None),
        "ram_percent": vm.percent,
        "ram_used_gb": round(vm.used / 1e9, 1),
        "ram_total_gb": round(vm.total / 1e9, 1),
        "disk_percent": disk.percent,
    }
    try:
        battery = psutil.sensors_battery()
        if battery is not None:
            stats["battery_percent"] = int(battery.percent)
            stats["battery_charging"] = bool(battery.power_plugged)
    except Exception:
        pass  # desktop without a battery — chip just hides
    return stats


@app.get("/api/state")
def api_state() -> dict[str, Any]:
    return {
        "agent_state": _agent_state(),
        "system": _system_stats(),
        "conversation": _recent_conversation(),
        "facts": _facts(),
        "wake_word": _wake_model_present(),
    }


@app.post("/api/command")
async def api_command(request: Request) -> dict[str, Any]:
    """Page controls → the live agent (console mode).

    Actions: ``mic`` / ``speak`` / ``status`` / ``end_session``. When SENSEI
    isn't running (standalone dashboard) the handler is absent and this
    returns ``{"ok": False, "error": ...}`` — the page disables its buttons.
    """
    try:
        body = await request.json()
    except Exception:
        body = {}
    return hud_state.execute_command(
        str(body.get("action", "")), body.get("payload") or {}
    )


# ── Live WebSocket stream ────────────────────────────────────────────────────
# Every connection gets an asyncio.Queue fed from the hud_state in-process
# event bus (published by the voice agent on any thread — hence
# call_soon_threadsafe). While nothing is happening the endpoint pushes a
# fresh system-stats event every 2 s, so the chips stay live with no polling.

_WS_SYSTEM_INTERVAL_S = 2.0


@app.websocket("/ws")
async def ws_endpoint(websocket: WebSocket) -> None:
    await websocket.accept()
    loop = asyncio.get_running_loop()
    q: asyncio.Queue[dict] = asyncio.Queue()

    def _push(event: dict) -> None:
        # Called from the voice agent's thread — hop onto this connection's
        # event loop to enqueue.
        try:
            loop.call_soon_threadsafe(q.put_nowait, event)
        except RuntimeError:
            pass  # loop closed (server shutting down)

    hud_state.subscribe(_push)
    try:
        logger.info("HUD WebSocket client connected")
        # Initial snapshot so the page doesn't need a separate fetch.
        await websocket.send_json({"type": "snapshot", "data": api_state()})

        async def _pump() -> None:
            # Push HUD events as they arrive; every 2 s of silence push a
            # fresh system-stats event so the chips stay live with no polling.
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), timeout=_WS_SYSTEM_INTERVAL_S)
                except asyncio.TimeoutError:
                    event = {"type": "system", "data": _system_stats()}
                await websocket.send_json(event)

        async def _watch() -> None:
            # The page never sends anything, but the endpoint MUST keep
            # consuming receive events: when the client drops the connection
            # (tab closed, RST, lost Wi-Fi...) uvicorn queues a disconnect
            # event here. Without this loop the pump would keep pushing into
            # the dead socket forever — asyncio swallows those writes and
            # logs `socket.send() raised exception.` every 2 s (the endless
            # warning spam seen when a browser connection dies). Consuming
            # receives means the pump is torn down the moment the client goes.
            while True:
                await websocket.receive_text()

        pump = asyncio.create_task(_pump())
        watch = asyncio.create_task(_watch())
        done, pending = await asyncio.wait(
            {pump, watch}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:  # client gone / send failed — stop the other side
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:  # retrieve exceptions so nothing is logged as unhandled
            try:
                task.exception()
            except Exception:
                pass
    except Exception:
        pass  # client disconnected / server shutting down
    finally:
        hud_state.unsubscribe(_push)


# ── Page ─────────────────────────────────────────────────────────────────────

_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>SENSEI — HUD</title>
<style>
  :root {
    --bg: #0b0e14; --panel: #121722; --line: #1f2a3d; --txt: #dbe4f0; --dim: #64748b;
    --idle: #4a9eff; --listening: #38e1c4; --thinking: #f0b45c; --speaking: #4ade80;
    --init: #a78bfa; --offline: #5a6472; --error: #ef4444;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  /* The hidden attribute must always win: panels like .private set display:grid,
     which would otherwise override the UA's `[hidden]{display:none}` and make
     "Hide conversation & memory" a no-op. !important beats any class rule. */
  [hidden] { display: none !important; }
  body { background: var(--bg); color: var(--txt); font-family: "Segoe UI", system-ui, sans-serif;
         min-height: 100vh; display: flex; align-items: center; justify-content: center; }
  .stage { width: min(600px, 92vw); text-align: center; padding: 44px 0; }

  /* ── The orb ───────────────────────────────────────────
     Colors + pulse speed are driven by the JS animation engine (targets→lerp,
     see script) through CSS variables — CSS only provides the shape, the
     pulse keyframes and the one-shot pop. */
  .orb { width: 240px; height: 240px; border-radius: 50%; margin: 0 auto 32px; position: relative;
         background: radial-gradient(circle at 35% 35%, #242e44, #0d121c 72%);
         box-shadow: 0 0 90px var(--orb-glow), inset 0 0 42px rgba(0,0,0,.55);
         animation: pulse var(--pulse-s, 4s) ease-in-out infinite; }
  .orb::after { content: ""; position: absolute; inset: 16%; border-radius: 50%;
         background: radial-gradient(circle, var(--orb-core), transparent 70%); opacity: .55; }
  .orb[data-state="offline"] { animation: none; }
  .orb[data-state="speaking"]::before { content: ""; position: absolute; inset: 0; border-radius: 50%;
                                   border: 2px solid var(--orb-core);
                                   animation: wave 1.6s ease-out infinite; }
  /* Particle layer — origin is the orb centre; flecks are absolutely placed */
  #fx { position: absolute; left: 50%; top: 50%; pointer-events: none; }
  #fx i { position: absolute; width: 5px; height: 5px; border-radius: 50%;
          background: #a7c4ff; box-shadow: 0 0 6px #a7c4ff; }
  /* One-shot pop on live events (class is added+removed by JS) */
  .orb.pop { animation: pop .45s ease; }
  @keyframes pop { 0% { transform: scale(1); } 35% { transform: scale(1.14); } 100% { transform: scale(1); } }
  @keyframes pulse {
    0%, 100% { box-shadow: 0 0 42px var(--orb-glow), inset 0 0 42px rgba(0,0,0,.55); }
    50%      { box-shadow: 0 0 165px var(--orb-glow), inset 0 0 42px rgba(0,0,0,.55); }
  }
  @keyframes wave { 0% { transform: scale(1); opacity: .8; } 100% { transform: scale(1.6); opacity: 0; } }

  .status { font-size: 22px; letter-spacing: 8px; font-weight: 600; }
  .sub { color: var(--dim); font-size: 13px; margin-top: 8px; }
  /* Live activity line — which tool SENSEI is running right now */
  .activity { margin-top: 16px; font-size: 13px; letter-spacing: 1px; min-height: 18px;
              color: var(--thinking); font-weight: 600; }
  .activity.done { color: var(--speaking); }
  .activity.error { color: var(--error); }

  /* ── Page controls: mute / mic / end session ─────────────────────── */
  .controls { display: flex; flex-wrap: wrap; gap: 10px; justify-content: center; margin-top: 24px; }
  .controls button { background: var(--panel); color: var(--dim); border: 1px solid var(--line);
                     border-radius: 999px; padding: 9px 18px; font-size: 12px; letter-spacing: 1px;
                     cursor: pointer; }
  .controls button:hover { color: var(--txt); border-color: #2e3d55; }
  .controls button.on { color: var(--listening); border-color: var(--listening); }
  .controls button.end:hover { color: var(--error); border-color: var(--error); }
  .controls button:disabled { opacity: .45; cursor: default; }

  /* ── System chips ─────────────────────────────────────── */
  .sys { display: flex; flex-wrap: wrap; gap: 10px; justify-content: center; margin-top: 38px; }
  .chip { background: var(--panel); border: 1px solid var(--line); border-radius: 10px;
          padding: 10px 14px; min-width: 92px; }
  .chip span { display: block; font-size: 10px; letter-spacing: 2px; color: var(--dim); margin-bottom: 4px; }
  .chip b { font-size: 17px; font-variant-numeric: tabular-nums; }
  .chip .mini { height: 4px; background: #0e1420; border-radius: 2px; overflow: hidden; margin-top: 6px; }
  .chip .mini > div { height: 100%; background: var(--listening); }
  .chip.warn .mini > div { background: var(--thinking); }

  /* ── Privacy: hidden until the reveal button is clicked ── */
  .reveal { margin-top: 30px; background: transparent; color: var(--dim);
            border: 1px solid var(--line); padding: 9px 20px; border-radius: 999px;
            font-size: 12px; letter-spacing: 1px; cursor: pointer; }
  .reveal:hover { color: var(--txt); border-color: #2e3d55; }
  .private { margin-top: 26px; display: grid; grid-template-columns: 1fr 1fr; gap: 14px; text-align: left; }
  .panel { background: var(--panel); border: 1px solid var(--line); border-radius: 12px; padding: 14px; }
  .panel h2 { font-size: 10px; letter-spacing: 3px; color: var(--dim); margin-bottom: 10px; font-weight: 600; }
  #conv { max-height: 42vh; overflow-y: auto; display: flex; flex-direction: column; gap: 8px; }
  .turn { padding: 8px 10px; border-radius: 8px; border: 1px solid var(--line); font-size: 13px; line-height: 1.45; }
  .turn .who { font-size: 10px; letter-spacing: 2px; margin-bottom: 3px; }
  .turn .who .when { color: var(--dim); font-size: 9px; letter-spacing: 1px; margin-left: 8px; font-weight: 400; }
  .turn.user { border-left: 3px solid var(--listening); }  .turn.user .who { color: var(--listening); }
  .turn.sensei { border-left: 3px solid var(--thinking); } .turn.sensei .who { color: var(--thinking); }
  #facts { display: flex; flex-direction: column; gap: 6px; max-height: 42vh; overflow-y: auto; }
  .fact { font-size: 12px; padding: 6px 8px; border-radius: 6px; background: #0e1420; }
  .fact .cat { color: var(--speaking); font-size: 9px; letter-spacing: 1px; margin-right: 6px; }
  .empty { color: var(--dim); font-size: 12px; font-style: italic; }
  /* ── Reasoning panel (opt-in "Show reasoning") ────────────────────── */
  #reasoningPanel { margin-top: 14px; text-align: left; }
  #reasoning { max-height: 34vh; overflow-y: auto; display: flex; flex-direction: column; gap: 10px; }
  .thought { font-size: 12px; line-height: 1.6; color: var(--dim); font-style: italic;
             border-left: 2px solid var(--thinking); padding: 7px 11px;
             background: #0e1420; border-radius: 0 8px 8px 0; }
  .thought .when { display: block; font-style: normal; font-size: 9px; letter-spacing: 2px;
                   color: var(--thinking); margin-bottom: 3px; }
  .thought.live { border-color: var(--init); animation: thinkPulse 1.2s ease-in-out infinite; }
  @keyframes thinkPulse { 0%, 100% { border-color: var(--init); } 50% { border-color: var(--thinking); } }
  #alertBanner { margin-top: 12px; max-width: 420px; padding: 8px 14px; font-size: 12px;
    color: #f0b45c; background: rgba(240,180,92,.08); border: 1px solid rgba(240,180,92,.35);
    border-radius: 999px; text-align: center; }
  @media (max-width: 640px) { .private { grid-template-columns: 1fr; } }
</style>
</head>
<body>
<div class="stage">
  <div class="orb" id="orb" data-state="offline"><div id="fx"></div></div>
  <div class="status" id="status">OFFLINE</div>
  <div class="sub" id="sub">SENSEI isn't running — start the console to wake her</div>
  <div class="alert" id="alertBanner" hidden></div>
  <div class="activity" id="activity"></div>
  <div class="sys" id="sys"></div>
  <div class="controls" id="controls" hidden>
    <button id="btnMic" class="on">MIC ON</button>
    <button id="btnSpeak" class="on">SOUND ON</button>
    <button id="btnEnd" class="end">END SESSION</button>
  </div>
  <button id="reveal" class="reveal">Show conversation &amp; memory</button>
  <div id="private" class="private" hidden>
    <section class="panel"><h2>CONVERSATION</h2><div id="conv"></div></section>
    <section class="panel"><h2>MEMORY</h2><div id="facts"></div></section>
  </div>
  <button id="revealReasoning" class="reveal">Show reasoning</button>
  <div id="reasoningPanel" class="panel" hidden>
    <h2>SILENT REASONING</h2>
    <div id="reasoning"></div>
  </div>
</div>
<script>
  const esc = s => s.replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const orb = document.getElementById("orb");
  const statusEl = document.getElementById("status");
  const subEl = document.getElementById("sub");
  const alertEl = document.getElementById("alertBanner");
  let alertTimer = null;
  function showAlert(text) {
    alertEl.textContent = text;
    alertEl.hidden = false;
    clearTimeout(alertTimer);
    alertTimer = setTimeout(() => { alertEl.hidden = true; }, 15000);
  }
  const sysEl = document.getElementById("sys");
  const revealBtn = document.getElementById("reveal");
  const privateEl = document.getElementById("private");
  const convEl = document.getElementById("conv");
  const factsEl = document.getElementById("facts");
  const revealReasoningBtn = document.getElementById("revealReasoning");
  const reasoningPanelEl = document.getElementById("reasoningPanel");
  const reasoningEl = document.getElementById("reasoning");
  const activityEl = document.getElementById("activity");
  const controlsEl = document.getElementById("controls");
  const btnMic = document.getElementById("btnMic");
  const btnSpeak = document.getElementById("btnSpeak");
  const btnEnd = document.getElementById("btnEnd");

  const LABELS = {
    idle:         ["STANDBY",   "Waiting for you, boss"],
    listening:    ["LISTENING", "I can hear you"],
    thinking:     ["THINKING",  "Working on it"],
    speaking:     ["SPEAKING",  "On it, boss"],
    initializing: ["BOOTING",   "Starting up"],
    ambient:      ["AMBIENT",   "Listening for you, boss — say \\"SENSEI\\" or tap Caps Lock"],
    quiet:        ["QUIET",     "Microphone off — tap Caps Lock to wake me"],
    offline:      ["OFFLINE",   "SENSEI isn't running — start the console to wake her"],
    error:        ["ERROR",     "Something went wrong"],
  };

  let last = null;
  let revealed = false;
  // Reasoning panel state: SENSEI's silent scratchpad, streamed live while
  // she thinks. Opt-in display only — events are never persisted anywhere.
  let reasoningOn = false;
  let thoughtBlocks = [];   // completed reasoning blocks [{text, ts}]
  let currentThought = "";  // reasoning streaming in right now
  let currentThoughtTs = 0;
  // Bumped by every live in-process event (state/conversation/memory). System
  // pushes don't count — they also flow in standalone mode where the WS has
  // no agent events, and there the slow poll must keep running.
  let lastLiveTs = 0;

  // ── Animation engine — the Jarvis-Orb “targets → lerp” pattern ─────────
  // Each frame we nudge a small set of animated values (glow colour, core
  // colour, alphas, pulse speed, scale) toward *targets* at a fixed lerp
  // factor, then write them onto CSS variables. State changes set the base
  // targets; one-shot events (memory saved, turn added, …) override them for
  // a moment with a flash profile, then fall back to base — the lerp smooths
  // the whole journey (same trick as the original orb.js render loop).
  const PALETTE = {
    idle:         { glow: [74,158,255],   core: [74,158,255],   glowA: .35, coreA: .50, pulse: 4.0, scale: 1.00 },
    listening:    { glow: [56,225,196],   core: [56,225,196],   glowA: .50, coreA: .65, pulse: 1.1, scale: 1.00 },
    thinking:     { glow: [240,180,92],   core: [240,180,92],   glowA: .45, coreA: .60, pulse: 2.0, scale: 1.00 },
    speaking:     { glow: [74,222,128],   core: [74,222,128],   glowA: .50, coreA: .65, pulse: 1.4, scale: 1.00 },
    initializing: { glow: [167,139,250],  core: [167,139,250],  glowA: .40, coreA: .55, pulse: 2.6, scale: 1.00 },
    ambient:      { glow: [124,92,201],   core: [147,112,222],  glowA: .32, coreA: .45, pulse: 5.5, scale: 1.00 },
    quiet:        { glow: [58,64,78],     core: [70,76,92],     glowA: .22, coreA: .30, pulse: 0.0, scale: .92 },
    offline:      { glow: [90,100,114],   core: [90,100,114],   glowA: .28, coreA: .40, pulse: 0.0, scale: 1.00 },
    error:        { glow: [239,68,68],    core: [239,68,68],    glowA: .50, coreA: .65, pulse: 0.6, scale: 1.00 },
  };
  // One-shot event triggers — jarvis style: violet flash + absorb particles
  // on memory save, cyan ripple on a new turn, dim shrink on memory clear.
  const FX = {
    memory:       { glow: [186,150,255], core: [186,120,255], glowA: .85, coreA: .80, pulse: .9, scale: 1.12, dur: 1500, particles: true },
    memoryClear:  { glow: [130,140,158], core: [110,120,140], glowA: .45, coreA: .45, pulse: 1.6, scale: .88,  dur: 900 },
    conversation: { glow: [56,225,196],  core: [56,225,196],  glowA: .75, coreA: .70, pulse: 1.0, scale: 1.06, dur: 800 },
  };

  const lerp = (a, b, k) => a + (b - a) * k;
  const lerpV = (a, b, k) => [lerp(a[0], b[0], k), lerp(a[1], b[1], k), lerp(a[2], b[2], k)];
  const copyOf = o => ({ glow: o.glow.slice(), core: o.core.slice(), glowA: o.glowA, coreA: o.coreA, pulse: o.pulse, scale: o.scale });

  let baseState = "offline";
  // Wake-word availability (from /api/state): drives the ambient sub-text so
  // a missing trained model is visible on the orb, not just in logs.
  let wakeWordOn = false;
  let anim = copyOf(PALETTE.offline);
  let targets = copyOf(PALETTE.offline);
  let oneShot = null;

  // Controls only make sense while the voice agent is live in this process.
  // ambient/quiet are standby modes (wake word listening) — no controls.
  const LIVE_STATES = ["idle", "listening", "thinking", "speaking", "initializing"];
  let wasLive = false;
  function setState(state) {
    baseState = state;
    orb.dataset.state = state;
    const [lbl, sub] = LABELS[state] || LABELS.offline;
    statusEl.textContent = lbl;
    subEl.textContent = (state === "ambient")
      ? (wakeWordOn ? "Listening for you - say SENSEI or tap Caps Lock"
                    : "Listening for Caps Lock - wake word off (no trained model yet)")
      : sub;
    if (!oneShot) targets = copyOf(PALETTE[state] || PALETTE.offline);
    const live = LIVE_STATES.indexOf(state) >= 0;
    if (live && !wasLive) sendCommand("status");
    wasLive = live;
    controlsEl.hidden = !live;
  }

  // One-shot event trigger: override targets for `dur` ms, then fall back to
  // the current state's base targets (jarvis's animationTime → resetToIdle).
  function trigger(name) {
    const fx = FX[name];
    if (!fx) return;
    targets = copyOf(fx);
    if (fx.particles) spawnAbsorb();
    oneShot = { t: fx.dur };
    popOrb();
  }

  function popOrb() {
    // Instant scale bump so a state change is visible even between pulses.
    orb.classList.remove("pop");
    void orb.offsetWidth;  // force reflow so the animation restarts
    orb.classList.add("pop");
    setTimeout(() => orb.classList.remove("pop"), 500);
  }

  // ── Absorb particles — memory saved → flecks drawn into the orb ─────────
  const fxEl = document.getElementById("fx");
  let particles = [];
  function spawnAbsorb(n) {
    n = n || 14;
    for (let i = 0; i < n; i++) {
      const el = document.createElement("i");
      fxEl.appendChild(el);
      const ang = Math.random() * Math.PI * 2;
      const r = 138 + Math.random() * 42;  // just outside the 120px orb radius
      particles.push({
        x: Math.cos(ang) * r, y: Math.sin(ang) * r,
        vx: -Math.cos(ang) * r * 1.2, vy: -Math.sin(ang) * r * 1.2,  // inward, jarvis-style
        opacity: 0.8, el,
      });
    }
  }
  function updateParticles(dt) {
    const damp = Math.pow(0.985, dt * 60);   // jarvis's per-frame position damp
    for (let i = particles.length - 1; i >= 0; i--) {
      const p = particles[i];
      p.x += p.vx * dt; p.y += p.vy * dt;
      p.x *= damp; p.y *= damp;
      p.opacity *= Math.pow(0.992, dt * 60);
      p.el.style.left = p.x + "px";
      p.el.style.top = p.y + "px";
      p.el.style.opacity = p.opacity.toFixed(3);
      if (Math.hypot(p.x, p.y) < 4 || p.opacity < 0.02) { p.el.remove(); particles.splice(i, 1); }
    }
  }

  // ── Render loop: nudge anim toward targets, write CSS vars, render FX ───
  let lastFrame = performance.now();
  function tick(now) {
    const dt = Math.min(0.05, (now - lastFrame) / 1000);
    lastFrame = now;
    const k = 1 - Math.pow(0.97, dt * 60);   // ~0.03/frame at 60fps — smooth
    anim.glow = lerpV(anim.glow, targets.glow, k);
    anim.core = lerpV(anim.core, targets.core, k);
    anim.glowA = lerp(anim.glowA, targets.glowA, k);
    anim.coreA = lerp(anim.coreA, targets.coreA, k);
    anim.pulse = lerp(anim.pulse, targets.pulse, k);
    anim.scale = lerp(anim.scale, targets.scale, k);
    orb.style.setProperty("--orb-glow", "rgba(" + anim.glow.join(",") + "," + anim.glowA.toFixed(3) + ")");
    orb.style.setProperty("--orb-core", "rgba(" + anim.core.join(",") + "," + anim.coreA.toFixed(3) + ")");
    orb.style.setProperty("--pulse-s", anim.pulse.toFixed(2) + "s");
    orb.style.transform = "scale(" + anim.scale.toFixed(3) + ")";
    updateParticles(dt);
    if (oneShot) {
      oneShot.t -= dt * 1000;
      if (oneShot.t <= 0) { oneShot = null; targets = copyOf(PALETTE[baseState] || PALETTE.offline); }
    }
    requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);

  function chipsHTML(s) {
    const mk = (label, pct, val) => {
      const cls = pct > 85 ? ' class="warn"' : "";
      return '<div class="chip' + (pct > 85 ? " warn" : "") + '"><span>' + label + '</span><b' + cls + '>' +
             val + '</b><div class="mini"><div style="width:' + Math.min(100, Math.max(0, pct)) + '%"></div></div></div>';
    };
    let h = mk("CPU", s.cpu_percent, s.cpu_percent + "%");
    h += mk("RAM", s.ram_percent, s.ram_used_gb + " / " + s.ram_total_gb + " GB");
    h += mk("DISK", s.disk_percent, s.disk_percent + "%");
    if (s.battery_percent != null)
      h += mk("BATT", s.battery_percent, s.battery_percent + "%" + (s.battery_charging ? " +" : ""));
    return h;
  }

  function fmtTime(ts) {
    if (!ts) return "";
    const d = new Date(ts);
    if (isNaN(d.getTime())) return "";
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  function convHTML(items) {
    if (!items.length) return '<div class="empty">No conversation yet this session.</div>';
    return items.map(t => {
      const who = t.role === "user" ? "YOU" : "SENSEI";
      const cls = t.role === "user" ? "user" : "sensei";
      const when = fmtTime(t.ts || t.created_at);
      return '<div class="turn ' + cls + '"><div class="who">' + who +
             (when ? '<span class="when">' + when + "</span>" : "") +
             "</div>" + esc(t.text) + "</div>";
    }).join("");
  }

  function factsHTML(items) {
    if (!items.length) return '<div class="empty">Nothing remembered yet.</div>';
    return items.map(f =>
      '<div class="fact"><span class="cat">' + esc((f.category || "fact").toUpperCase()) + '</span>' +
      esc(f.text) + "</div>").join("");
  }

  function renderPrivate() {
    const pinned = convEl.scrollHeight - convEl.scrollTop - convEl.clientHeight < 40;
    convEl.innerHTML = convHTML(last.conversation || []);
    factsEl.innerHTML = factsHTML(last.facts || []);
    if (pinned) convEl.scrollTop = convEl.scrollHeight;
  }

  revealBtn.onclick = () => {
    revealed = !revealed;
    privateEl.hidden = !revealed;
    revealBtn.textContent = revealed ? "Hide conversation & memory" : "Show conversation & memory";
    if (revealed && last) renderPrivate();
  };

  // ── Reasoning panel ───────────────────────────────────────────────────
  function closeThoughtBlock() {
    if (currentThought) {
      thoughtBlocks.push({ text: currentThought, ts: currentThoughtTs || Date.now() });
      if (thoughtBlocks.length > 8) thoughtBlocks.shift();
      currentThought = "";
      currentThoughtTs = 0;
      if (reasoningOn) renderReasoning();
    }
  }

  function renderReasoning() {
    let html = "";
    for (const b of thoughtBlocks) {
      const when = new Date(b.ts).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
      html += '<div class="thought"><span class="when">THOUGHTS · ' + when + '</span>' + esc(b.text) + "</div>";
    }
    if (currentThought) {
      html += '<div class="thought live"><span class="when">THOUGHTS · NOW</span>' + esc(currentThought) + "</div>";
    }
    if (!html) {
      html = '<div class="empty">Reasoning streams here while SENSEI thinks — opt-in, never stored.</div>';
    }
    reasoningEl.innerHTML = html;
    reasoningEl.scrollTop = reasoningEl.scrollHeight;
  }

  revealReasoningBtn.onclick = () => {
    reasoningOn = !reasoningOn;
    reasoningPanelEl.hidden = !reasoningOn;
    revealReasoningBtn.textContent = reasoningOn ? "Hide reasoning" : "Show reasoning";
    if (reasoningOn) renderReasoning();
  };

  // ── Live activity line — the tool SENSEI is running right now ──────
  const TOOL_LABELS = {
    get_weather: "checking the weather",
    get_stock_price: "checking a stock price",
    get_news_headlines: "fetching the news",
    search_wikipedia: "looking something up",
    search_web: "searching the web",
    convert_currency: "checking an exchange rate",
    detect_my_location: "finding your location",
    get_local_time: "checking the time",
    set_reminder: "setting a reminder",
    set_timer: "setting a timer",
    take_note: "saving a note",
    read_notes: "reading your notes",
    search_memory: "searching memory",
    store_memory: "saving a memory",
    list_memories: "listing memories",
    open_browser_tabs: "opening browser tabs",
    open_application: "opening an app",
    generate_password: "generating a password",
    get_system_info: "checking your system",
  };
  function humanizeTool(name) {
    const label = TOOL_LABELS[name];
    if (label) return label;
    return name.replace(/_/g, " ")
             .split(" ")
             .map(w => w ? w[0].toUpperCase() + w.slice(1) : w)
             .join(" ");
  }
  let activityTimer = null;
  function showActivity(text, cls) {
    activityEl.textContent = text;
    activityEl.className = "activity" + (cls ? " " + cls : "");
    if (activityTimer) clearTimeout(activityTimer);
    activityTimer = setTimeout(() => {
      activityEl.textContent = "";
      activityEl.className = "activity";
    }, 3500);
  }

  // ── Page controls — only when SENSEI runs in this process (console) ─
  let micOn = true;
  let speakOn = true;
  function setControlState(mic, speak) {
    micOn = mic;
    speakOn = speak;
    btnMic.textContent = micOn ? "MIC ON" : "MIC OFF";
    btnMic.classList.toggle("on", micOn);
    btnSpeak.textContent = speakOn ? "SOUND ON" : "MUTED";
    btnSpeak.classList.toggle("on", speakOn);
  }
  async function sendCommand(action, payload) {
    try {
      const r = await fetch("/api/command", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: action, payload: payload || {} }),
      });
      const data = await r.json();
      if (data.ok && (data.mic !== undefined || data.speak !== undefined)) {
        setControlState(
          data.mic !== undefined ? data.mic : micOn,
          data.speak !== undefined ? data.speak : speakOn
        );
      }
      return data;
    } catch (e) {
      return { ok: false, error: "network" };
    }
  }
  btnMic.onclick = () => sendCommand("mic", { enabled: !micOn });
  btnSpeak.onclick = () => sendCommand("speak", { enabled: !speakOn });
  btnEnd.onclick = async () => {
    btnEnd.disabled = true;
    btnEnd.textContent = "ENDING...";
    await sendCommand("end_session");
  };

  // ── Live WebSocket stream (the fast path) ──────────────────────────────
  // The dashboard server pushes events as they happen: a snapshot on connect,
  // SENSEI's state / conversation turns / memory events when the agent runs
  // in this process (console mode), and system stats every 2 s.
  function handleEvent(ev) {
    switch (ev.type) {
      case "snapshot":
        lastLiveTs = Date.now();
        last = ev.data;
        wakeWordOn = !!(ev.data && ev.data.wake_word);
        setState(last.agent_state);
        sysEl.innerHTML = chipsHTML(last.system);
        if (revealed) renderPrivate();
        break;
      case "state":
        lastLiveTs = Date.now();
        setState(ev.state);
        popOrb();
        if (last) last.agent_state = ev.state;
        break;
      case "system":
        // System stats don't count as "live" — they arrive every 2s even
        // when SENSEI isn't running, which prevents reconcile() from
        // falling back to /api/state when the agent stops publishing.
        if (last) last.system = ev.data;
        sysEl.innerHTML = chipsHTML(ev.data);
        break;
      case "conversation":
        // A turn item landed — the reasoning for that turn is complete.
        closeThoughtBlock();
        lastLiveTs = Date.now();
        trigger("conversation");
        if (last) (last.conversation = last.conversation || []).push({ role: ev.role, text: ev.text, ts: Date.now() });
        if (revealed) renderPrivate();
        break;
      case "tool":
        // Live activity line — which tool SENSEI is running.
        if (ev.status === "started") showActivity("RUNNING · " + humanizeTool(ev.name || "tool"));
        else if (ev.status === "done") showActivity("DONE · " + humanizeTool(ev.name || "tool"), "done");
        else if (ev.status === "error") showActivity("TOOL ERROR · " + humanizeTool(ev.name || "tool"), "error");
        break;
      case "reasoning":
        // Live scratchpad chunks from the LLM (in-process console mode only).
        lastLiveTs = Date.now();
        currentThought += ev.text || "";
        currentThoughtTs = currentThoughtTs || Date.now();
        if (reasoningOn) renderReasoning();
        break;
      case "memory":
        lastLiveTs = Date.now();
        trigger("memory");   // violet flash + absorb particles
        if (last) (last.facts = last.facts || []).unshift({ text: ev.text, category: ev.category || "" });
        if (revealed) renderPrivate();
        break;
      case "memory_clear":
        lastLiveTs = Date.now();
        trigger("memoryClear");
        if (last) { last.conversation = []; last.facts = []; }
        if (revealed) renderPrivate();
        thoughtBlocks = [];
        currentThought = "";
        currentThoughtTs = 0;
        if (reasoningOn) renderReasoning();
        break;
      case "alert":
        // Non-fatal warning from the agent (e.g. low memory) — amber line.
        showAlert(ev.text || "Heads up, boss.");
        break;
    }
  }

  function connectWS() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(proto + "//" + location.host + "/ws");
    ws.onopen = () => { setWSStatus(true); };
    ws.onmessage = (e) => { try { handleEvent(JSON.parse(e.data)); } catch (_) {} };
    ws.onclose = () => { setWSStatus(false); setTimeout(connectWS, 3000); };
    ws.onerror = () => { setWSStatus(false); };
  }

  // ── HTTP fallback poll ────────────────────────────────────────────────
  // Always poll /api/state every 3s.  In console mode the WebSocket is
  // the fast path, but if the WS fails to connect or drops, the HTTP
  // poll keeps the page alive.  On the first call, force-fetch regardless
  // of lastLiveTs so the page shows the real state immediately.
  // Always poll when state is OFFLINE — the snapshot might arrive before
  // the voice agent has written the state file, so we need to keep
  // checking until a real state appears.
  let _firstReconcile = true;
  async function reconcile() {
    if (!_firstReconcile && baseState !== "offline" && Date.now() - lastLiveTs < 10000) return;
    _firstReconcile = false;
    try {
      const r = await fetch("/api/state?_=" + Date.now());
      const data = await r.json();
      last = data;
      wakeWordOn = !!data.wake_word;
      setState(data.agent_state);
      sysEl.innerHTML = chipsHTML(data.system);
      if (revealed) renderPrivate();
    } catch (e) { /* WS owns the live view; transient errors are fine */ }
  }
  reconcile();
  setInterval(reconcile, 3000);
  connectWS();

  // ── Connection status indicator ───────────────────────────────────────
  // Small dot (top-right corner) shows WebSocket connection health.
  const statusDot = document.createElement("div");
  statusDot.style.cssText = "position:fixed;top:12px;right:12px;width:10px;height:10px;border-radius:50%;background:#ef4444;z-index:999;transition:background .3s";
  statusDot.title = "WebSocket: disconnected";
  document.body.appendChild(statusDot);
  function setWSStatus(connected) {
    statusDot.style.background = connected ? "#4ade80" : "#ef4444";
    statusDot.title = "WebSocket: " + (connected ? "connected" : "disconnected");
  }
</script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    # Force browser to reload — embed a unique version string so the
    # browser can never serve a stale cached copy.
    import time as _time
    _v = str(int(_time.time()))
    page = _PAGE.replace("</head>", f'<meta http-equiv="Cache-Control" content="no-cache"><!--v{_v}--></head>')
    resp = HTMLResponse(page)
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    resp.headers["X-Version"] = _v
    return resp


# ── Running modes ────────────────────────────────────────────────────────────

def _port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def _kill_stale_hud(host: str, port: int) -> bool:
    """Kill a stale process holding ``host:port`` so a fresh HUD can start.

    On Windows, uses ``netstat -ano`` + ``taskkill /PID``.  On other
    platforms, ``fuser -k`` (best-effort).  Returns True when the port
    became free (or was already free).
    """
    import platform
    import subprocess

    if platform.system() == "Windows":
        try:
            # netstat -ano lists PID in the last column for LISTENING TCP ports
            out = subprocess.check_output(
                ["netstat", "-ano"], text=True, stderr=subprocess.DEVNULL,
            )
            for line in out.splitlines():
                parts = line.split()
                # lines like:  TCP  127.0.0.1:8090  0.0.0.0:0  LISTENING  12345
                if (
                    len(parts) >= 5
                    and f":{port}" in parts[1]
                    and "LISTENING" in parts[3]
                ):
                    pid = int(parts[4])
                    # Don't kill our own process
                    if pid == os.getpid():
                        continue
                    logger.warning(
                        "Killing stale HUD process on port %s (PID %d)", port, pid,
                    )
                    subprocess.run(
                        ["taskkill", "/F", "/PID", str(pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    # Brief pause so the OS releases the socket
                    time.sleep(0.3)
                    return _port_free(host, port)
        except Exception:
            logger.debug("_kill_stale_hud: Windows netstat/taskkill failed", exc_info=True)
    else:
        # Best-effort on Linux/macOS
        try:
            subprocess.run(
                ["fuser", "-k", f"{port}/tcp"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            time.sleep(0.3)
            return _port_free(host, port)
        except Exception:
            logger.debug("_kill_stale_hud: fuser failed", exc_info=True)
    return _port_free(host, port)


def _open_browser(host: str, port: int) -> None:
    try:
        import webbrowser

        webbrowser.open(f"http://{host}:{port}")
    except Exception:
        pass


def _open_browser_when_ready(host: str, port: int, timeout: float = 10.0) -> None:
    """Open the browser only once uvicorn is actually accepting connections.

    Polls with a short sleep instead of a fixed delay so the tab opens as
    soon as the server is ready — not after an arbitrary wait that may be
    too short on slow Windows machines or too long on fast ones.
    """
    import urllib.request
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(f"http://{host}:{port}/api/state", timeout=1)
            break  # server responded — open now
        except Exception:
            time.sleep(0.2)
    _open_browser(host, port)


def start_in_thread(
    host: str = _DEFAULT_HOST,
    port: int = _DEFAULT_PORT,
    open_browser: bool = True,
) -> bool:
    """Start the HUD in a background daemon thread — used by ``console``.

    The thread dies with the process, so SENSEI and her HUD start and stop
    together. When the port is already in use by a stale process (e.g. a
    previous session that didn't clean up), the stale process is killed and
    a fresh HUD is started. Only when the port is genuinely occupied by
    another *live* process does it fall back to opening the existing page.
    """
    # Clear any stale state file left by a previous session that didn't
    # clean up properly (e.g. killed with taskkill).  Without this, the
    # HUD shows OFFLINE with a 120 s stale timestamp instead of the
    # live state that the voice agent is about to publish.
    try:
        hud_state.clear_state()
    except Exception:
        pass

    if not _port_free(host, port):
        # Port occupied — try to kill the stale process first
        if _kill_stale_hud(host, port):
            logger.info("Stale HUD killed — starting fresh HUD on %s:%s", host, port)
        else:
            # Couldn't free the port — fall back to opening the existing page
            logger.warning("HUD already running on %s:%s - opening existing page", host, port)
            if open_browser:
                _open_browser(host, port)
            return False
    import uvicorn

    config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, daemon=True, name="sensei-hud").start()
    if open_browser:
        threading.Thread(
            target=_open_browser_when_ready,
            args=(host, port),
            daemon=True,
            name="sensei-hud-browser",
        ).start()
    return True


def main() -> None:
    parser = argparse.ArgumentParser(prog="sensei-dashboard", description="SENSEI HUD")
    parser.add_argument("--host", default=_DEFAULT_HOST, help=f"bind address (default {_DEFAULT_HOST})")
    parser.add_argument("--port", type=int, default=_DEFAULT_PORT, help=f"port (default {_DEFAULT_PORT})")
    args = parser.parse_args()

    # If a HUD is already serving this port (e.g. the Windows autostart from
    # login), don't try to bind again. On Windows SO_REUSEADDR lets a second
    # uvicorn bind the same port, splitting incoming connections between two
    # servers — which shows up as dead WebSocket connections and endless
    # `socket.send() raised exception` warnings. Just open the existing page.
    if not _port_free(args.host, args.port):
        if sys.stdout is not None:
            print(f"SENSEI dashboard already running on http://{args.host}:{args.port} - opening it")
        _open_browser(args.host, args.port)
        return

    import uvicorn

    # ASCII-only on purpose: Windows cp1252 consoles can't encode emoji and
    # would crash the server before it starts. sys.stdout can be None when
    # launched headless via pythonw.exe (the Windows autostart), so guard it.
    if sys.stdout is not None:
        print(f"SENSEI dashboard: http://{args.host}:{args.port}")

    # Open the browser once the server is accepting connections.
    # _open_browser_when_ready polls /api/state so the tab opens as soon as
    # uvicorn is live — not after an arbitrary delay.
    threading.Thread(
        target=_open_browser_when_ready,
        args=(args.host, args.port),
        daemon=True,
        name="sensei-hud-browser",
    ).start()

    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

"""Always-on-top orb — the HUD without a browser tab.

A small frameless window that mirrors the state file the agent and standby
already write (``Documents/sensei_notes/sensei_hud_state.json``). No WebSocket,
no server, no account: if the file says "listening", the ring turns green.

Drag it anywhere, click it to open the full control room, right-click for the
menu. Tkinter on purpose — it ships with Python on Windows, adds no dependency,
and a 148 px circle repainting five times a second is nothing on a 4 GB laptop.

A stale state file is treated as offline: after a crash the last thing written
may still say "speaking", and a violet orb forever is a worse lie than grey.
"""

from __future__ import annotations

import argparse
import logging
import time
import webbrowser

from sensei import hud_state

logger = logging.getLogger(__name__)

#: Repaint cadence. Five a second is smooth enough to read as breathing and
#: cheap enough to leave running all day.
POLL_MS = 200

DEFAULT_SIZE = 148
DEFAULT_HUD = "http://127.0.0.1:8090"

#: How old the state file may be before the orb says offline. Longer than the
#: agent's slowest gap between states (a long "thinking" pause writes nothing
#: new, but the file is refreshed on every pipeline event) and short enough to
#: notice a crash.
STALE_AFTER_S = 120.0

#: Same palette as the control room's orb, so the two never disagree.
STATE_COLORS: dict[str, str] = {
    "idle": "#4C8DFF",
    "listening": "#37D67A",
    "thinking": "#F5A524",
    "speaking": "#A78BFA",
    "ambient": "#2DD4BF",
    "quiet": "#475569",
    "initializing": "#F5A524",
    "error": "#F04438",
    "offline": "#3F4A57",
}

STATE_LABELS: dict[str, str] = {
    "idle": "ready",
    "listening": "listening",
    "thinking": "thinking",
    "speaking": "speaking",
    "ambient": "standing by",
    "quiet": "quiet",
    "initializing": "starting",
    "error": "error",
    "offline": "offline",
}


def color_for(state: str) -> str:
    """Ring colour for a state name; unknown states read as offline."""
    return STATE_COLORS.get((state or "").strip().lower(), STATE_COLORS["offline"])


def label_for(state: str) -> str:
    """Short human label for a state name."""
    return STATE_LABELS.get((state or "").strip().lower(), "offline")


def current_state(now: float | None = None) -> str:
    """The live state, or ``"offline"`` when nothing is running / it's stale."""
    try:
        data = hud_state.read_state()
    except Exception:
        return "offline"
    if not data:
        return "offline"
    try:
        age = (now if now is not None else time.time()) - float(data.get("ts", 0))
    except (TypeError, ValueError):
        return "offline"
    if age > STALE_AFTER_S:
        return "offline"
    state = str(data.get("state", "") or "").strip().lower()
    return state or "offline"


def main(argv: list[str] | None = None) -> int:
    """Run the orb until the user quits. Returns a process exit code."""
    parser = argparse.ArgumentParser(
        prog="sensei-agent orb",
        description="Always-on-top SENSEI orb (frameless, click to open the HUD)",
    )
    parser.add_argument("--size", type=int, default=DEFAULT_SIZE, help="window size in px")
    parser.add_argument("--x", type=int, default=None, help="screen x (default: bottom right)")
    parser.add_argument("--y", type=int, default=None, help="screen y (default: bottom right)")
    parser.add_argument(
        "--hud",
        default=DEFAULT_HUD,
        help="what a click opens (default: the local control room)",
    )
    args = parser.parse_args(argv)

    try:
        import tkinter as tk
    except Exception as exc:  # missing Tk in this Python build
        print(f"Tkinter isn't available in this Python ({exc}).")
        return 1

    size = max(90, min(args.size, 400))

    root = tk.Tk()
    root.title("SENSEI")
    root.overrideredirect(True)  # frameless: an orb, not a window
    root.attributes("-topmost", True)
    try:
        root.attributes("-alpha", 0.94)
    except Exception:
        pass  # some window managers refuse alpha; the orb still works

    if args.x is None or args.y is None:
        screen_w = root.winfo_screenwidth()
        screen_h = root.winfo_screenheight()
        args.x = args.x if args.x is not None else screen_w - size - 40
        args.y = args.y if args.y is not None else screen_h - size - 96
    root.geometry(f"{size}x{size}+{args.x}+{args.y}")

    canvas = tk.Canvas(
        root,
        width=size,
        height=size,
        highlightthickness=0,
        bg="#06090D",
        cursor="hand2",
    )
    canvas.pack(fill="both", expand=True)

    centre = size / 2
    # Three rings read as a glow without an image asset: a faint halo, a
    # brighter ring, then the core.
    halo = canvas.create_oval(
        centre - size * 0.46, centre - size * 0.46,
        centre + size * 0.46, centre + size * 0.46,
        outline="#1B2430", width=max(1, size // 60),
    )
    ring = canvas.create_oval(
        centre - size * 0.33, centre - size * 0.33,
        centre + size * 0.33, centre + size * 0.33,
        outline=color_for("offline"), width=max(2, size // 26),
    )
    core = canvas.create_oval(
        centre - size * 0.13, centre - size * 0.13,
        centre + size * 0.13, centre + size * 0.13,
        fill=color_for("offline"), outline="",
    )
    caption = canvas.create_text(
        centre,
        size * 0.84,
        text=label_for("offline"),
        fill="#8A98A8",
        font=("Segoe UI", max(8, size // 16)),
    )
    title = canvas.create_text(
        centre,
        size * 0.16,
        text="SENSEI",
        fill="#6B7A8B",
        font=("Segoe UI", max(8, size // 17)),
    )

    state = {"shown": "", "drag": None, "moved": False}

    def open_hud(_event=None) -> None:
        try:
            webbrowser.open(args.hud)
        except Exception:
            logger.debug("Could not open the HUD", exc_info=True)

    def quit_orb(_event=None) -> None:
        root.destroy()

    def on_press(event) -> None:
        state["drag"] = (event.x_root, event.y_root, root.winfo_x(), root.winfo_y())
        state["moved"] = False

    def on_drag(event) -> None:
        start = state["drag"]
        if not start:
            return
        x0, y0, wx, wy = start
        dx, dy = event.x_root - x0, event.y_root - y0
        if abs(dx) > 3 or abs(dy) > 3:
            state["moved"] = True
        root.geometry(f"+{wx + dx}+{wy + dy}")

    def on_release(_event) -> None:
        state["drag"] = None
        if not state["moved"]:
            open_hud()

    menu = tk.Menu(root, tearoff=0)
    menu.add_command(label="Open control room", command=open_hud)
    menu.add_separator()
    menu.add_command(label="Quit", command=quit_orb)

    def on_menu(event) -> None:
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    canvas.bind("<ButtonPress-1>", on_press)
    canvas.bind("<B1-Motion>", on_drag)
    canvas.bind("<ButtonRelease-1>", on_release)
    canvas.bind("<Button-3>", on_menu)
    root.bind("<Escape>", quit_orb)

    ticks = {"n": 0}

    def tick() -> None:
        try:
            live = current_state()
            if live != state["shown"]:
                state["shown"] = live
                colour = color_for(live)
                canvas.itemconfigure(ring, outline=colour)
                canvas.itemconfigure(core, fill=colour)
                canvas.itemconfigure(caption, text=label_for(live))
            # Some window managers quietly drop "always on top" when another
            # window goes fullscreen; re-asserting is one cheap call.
            ticks["n"] = (ticks["n"] + 1) % 25
            if ticks["n"] == 0:
                root.attributes("-topmost", True)
            root.after(POLL_MS, tick)
        except Exception:
            logger.debug("Orb tick failed", exc_info=True)
            root.after(POLL_MS, tick)

    tick()
    try:
        root.mainloop()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            root.destroy()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

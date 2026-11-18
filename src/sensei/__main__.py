"""CLI entry points — invoked by ``sensei-server`` and ``sensei-agent`` commands.

Usage:
    sensei-server          # Start the FastMCP tool server
    sensei-agent           # Start the LiveKit voice agent worker
"""

import argparse
import logging
import os
import sys

logger = logging.getLogger(__name__)


class _DropInferenceSpam(logging.Filter):
    """Silence LiveKit's once-a-second "slower than realtime" warning.

    On a slow CPU every audio chunk logs it, burying real warnings. Nothing is
    lost: the per-turn summary line still reports the same latency figures.
    Only this message is dropped — every other ``livekit.agents`` warning keeps
    flowing.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        # Read the raw template, not getMessage(): a record whose args don't
        # match its format string would raise inside the logging machinery.
        msg = record.msg if isinstance(record.msg, str) else ""
        return "inference is slower than realtime" not in msg


def _setup_logging() -> None:
    # Headless safety: pythonw.exe (the HUD Windows autostart) starts the
    # process with sys.stdout/sys.stderr = None (no console handles).
    # uvicorn's log formatter calls sys.stdout.isatty() while configuring
    # and dies with AttributeError — which silently killed the HUD at login.
    # Give the process real (devnull) streams so any headless launch boots;
    # console launches are untouched (streams are already real).
    if sys.stdout is None or sys.stderr is None:
        _devnull = open(os.devnull, "w", encoding="utf-8", errors="replace")
        if sys.stdout is None:
            sys.stdout = _devnull
        if sys.stderr is None:
            sys.stderr = _devnull
    # Windows consoles default to cp1252 and raise UnicodeEncodeError the
    # moment a library prints a non-cp1252 glyph (the LiveKit CLI's emoji
    # banner crashed `sensei-agent console` before the agent even booted).
    # Run everything as UTF-8 with replace-fallback so a glyph can never
    # kill SENSEI mid-boot. Guards: streams are None under pythonw.exe.
    for _stream in (sys.stdout, sys.stderr):
        try:
            if _stream is not None:
                _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    # comtypes floods DEBUG lines while pyttsx3 (SAPI5 fallback) initialises
    logging.getLogger("comtypes").setLevel(logging.WARNING)
    # ── Tame third-party chatter so the console stays readable ──────────
    # pocket_tts logs ~10 DEBUG lines/second while synthesising
    logging.getLogger("pocket_tts").setLevel(logging.WARNING)
    # sse_starlette / mcp.server print every SSE chunk and MCP request
    logging.getLogger("sse_starlette").setLevel(logging.WARNING)
    logging.getLogger("mcp.server").setLevel(logging.WARNING)
    # "inference is slower than realtime" fires repeatedly on slow CPUs. The
    # library logs it from ``livekit.agents`` itself (not a sub-logger), so a
    # level change misses it — filter the message instead.
    logging.getLogger("livekit.agents.inference").setLevel(logging.ERROR)
    logging.getLogger("livekit.agents").addFilter(_DropInferenceSpam())


def run_server() -> None:
    """Start the FastMCP server."""
    _setup_logging()
    from sensei.mcp_server import main as server_main

    sys.exit(server_main())


def run_agent() -> None:
    """Start the LiveKit voice agent worker (or ``sensei-agent dashboard``).

    ``sensei-agent`` is the LiveKit CLI, which doesn't know about our own
    ``dashboard`` subcommand — so route it here before handing control over.
    """
    _setup_logging()
    args = sys.argv[1:]
    if args and args[0] == "dashboard":
        from sensei.dashboard import main as dashboard_main

        # Strip the "dashboard" token so the dashboard's own argparse only
        # sees its flags (--host/--port), not the subcommand word itself.
        sys.argv = [sys.argv[0], *args[1:]]
        sys.exit(dashboard_main())

    if args and args[0] == "orb":
        from sensei.orb_window import main as orb_main

        # The orb owns its own flags (--size/--x/--y/--hud), same strip as
        # dashboard/standby: drop the command word, keep everything after it.
        sys.argv = [sys.argv[0], *args[1:]]
        sys.exit(orb_main())

    if args and args[0] == "hud-autostart":
        from sensei.autostart import main as autostart_main

        # Same argv-strip as dashboard: drop the command word, keep its args.
        sys.argv = [sys.argv[0], *args[1:]]
        sys.exit(autostart_main())

    if args and args[0] == "standby":
        from sensei.standby import main as standby_main

        # Same argv-strip pattern: drop the command word, keep its flags.
        sys.argv = [sys.argv[0], *args[1:]]
        sys.exit(standby_main())

    if args and args[0] == "calendar-auth":
        from sensei import calendar_client

        print(calendar_client.status())
        try:
            print(calendar_client.authorize())
        except RuntimeError as exc:
            print(f"Calendar auth failed: {exc}")
        sys.exit(0)

    # Pairing the phone: print a one-time code instead of asking the user to
    # copy a 32-character secret onto a phone keyboard.
    if args and args[0] == "pair-code":
        from sensei import pairing

        try:
            code = pairing.issue()
        except pairing.PairError as exc:
            print(exc)
            sys.exit(1)
        print(f"Pairing code: {code}")
        print("Valid for 5 minutes, single use.")
        print("On the phone: long-press Sync -> Pair with code -> type these six digits.")
        sys.exit(0)

    # Phase 1 of the phone project: a token that summons SENSEI into a real
    # room, and the worker that answers the summons.
    if args and args[0] == "room-token":
        from sensei.room_token import main as room_token_main

        sys.exit(room_token_main(args[1:]))

    if args and args[0] == "serve":
        from sensei.voice_agent import serve as serve_main

        sys.exit(serve_main())

    # One-command start: `sensei-agent console` boots SENSEI AND her HUD
    # together — the HUD runs as a background thread in this same process and
    # the browser opens to it automatically, so she's already talking when
    # the page comes up. Opt out with SENSEI_NO_HUD=1 or `--no-hud`.
    if args and args[0] == "console":
        no_hud = os.environ.get("SENSEI_NO_HUD", "").strip() == "1" or "--no-hud" in args
        if "--no-hud" in sys.argv:
            sys.argv = [a for a in sys.argv if a != "--no-hud"]
        if not no_hud:
            try:
                from sensei.dashboard import start_in_thread

                # Opens (or re-opens) the HUD page; safe when the autostart
                # HUD from Windows login is already serving on 8090.
                start_in_thread()
                if sys.stdout is not None:
                    print("SENSEI HUD: http://127.0.0.1:8090")
            except Exception as exc:  # HUD must never block SENSEI from starting
                logger.warning("HUD auto-start failed: %s", exc)

    from sensei.voice_agent import main as agent_main

    sys.exit(agent_main())


def main() -> None:
    """Dispatcher for ``python -m sensei``."""
    _setup_logging()

    # These two own their flags, so route them before argparse (same pattern as
    # run_agent) — the subparsers below exist only to list them in --help.
    if sys.argv[1:2] == ["room-token"]:
        from sensei.room_token import main as room_token_main

        sys.exit(room_token_main(sys.argv[2:]))
    if sys.argv[1:2] == ["serve"]:
        from sensei.voice_agent import serve as serve_main

        sys.exit(serve_main())
    if sys.argv[1:2] == ["orb"]:
        from sensei.orb_window import main as orb_main

        sys.exit(orb_main(sys.argv[2:]))

    parser = argparse.ArgumentParser(prog="sensei", description="SENSEI — Personal AI Assistant")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("server", help="Run the FastMCP tool server")
    sub.add_parser("agent", help="Run the LiveKit voice agent worker")
    sub.add_parser("serve", help="Run SENSEI as a registered LiveKit worker (login autostart)")
    sub.add_parser("room-token", help="Print a LiveKit join token for the phone app")
    _dash = sub.add_parser("dashboard", help="Run the local SENSEI HUD web page")
    _dash.add_argument("--host", default=None, help="bind address (default 127.0.0.1)")
    _dash.add_argument("--port", type=int, default=None, help="port (default 8090)")
    _console = sub.add_parser("console", help="Run SENSEI in LiveKit console mode (with the HUD)")
    _console.add_argument("--no-hud", action="store_true", help="do not auto-start the HUD")
    _standby = sub.add_parser("standby", help="Run the background standby (wake word + Caps Lock + HUD)")
    _standby.add_argument("--idle-minutes", type=float, default=None, help="end a session after N silent minutes")
    _standby.add_argument("--no-hud", action="store_true", help="do not host the HUD (testing)")
    sub.add_parser("orb", help="Always-on-top orb window (frameless, click to open the HUD)")
    _auto = sub.add_parser("hud-autostart", help="Enable/disable the standby Windows autostart")
    _auto.add_argument("action", nargs="?", default="status", choices=["on", "off", "status"])
    sub.add_parser("pair-code", help="Print a one-time code to pair the phone")
    sub.add_parser("calendar-auth", help="One-time Google Calendar OAuth sign-in")

    args = parser.parse_args()

    if args.command == "server":
        from sensei.mcp_server import main as server_main

        server_main()
    elif args.command == "agent":
        from sensei.voice_agent import main as agent_main

        agent_main()
    elif args.command == "dashboard":
        from sensei.dashboard import main as dashboard_main

        # Same argv-strip as run_agent(): drop the "dashboard" token so the
        # dashboard's own argparse only sees its flags.
        sys.argv = [sys.argv[0], *sys.argv[2:]]
        dashboard_main()
    elif args.command == "standby":
        from sensei.standby import main as standby_main

        sys.argv = [sys.argv[0], *sys.argv[2:]]
        standby_main()
    elif args.command == "console":
        # `python -m sensei console` == `sensei-agent console`: LiveKit's
        # console mode, with the HUD started alongside. Delegating to run_agent
        # keeps one implementation (it reads sys.argv, which still has
        # "console" — argparse doesn't strip it).
        run_agent()
    elif args.command == "hud-autostart":
        from sensei.autostart import enable, disable, status

        print({"on": enable, "off": disable, "status": status}[args.action]())
    elif args.command == "pair-code":
        from sensei import pairing

        try:
            code = pairing.issue()
        except pairing.PairError as exc:
            print(exc)
            sys.exit(1)
        print(f"Pairing code: {code}")
        print("Valid for 5 minutes, single use.")
        print("On the phone: long-press Sync -> Pair with code -> type these six digits.")
    elif args.command == "calendar-auth":
        from sensei import calendar_client

        print(calendar_client.status())
        try:
            print(calendar_client.authorize())
        except RuntimeError as exc:
            print(f"Calendar auth failed: {exc}")


if __name__ == "__main__":
    main()

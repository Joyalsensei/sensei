"""CLI entry points — invoked by ``sensei-server`` and ``sensei-agent`` commands.

Usage:
    sensei-server          # Start the FastMCP tool server
    sensei-agent           # Start the LiveKit voice agent worker
"""

import argparse
import logging
import sys


def _setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def run_server() -> None:
    """Start the FastMCP server."""
    _setup_logging()
    from sensei.mcp_server import main as server_main

    sys.exit(server_main())


def run_agent() -> None:
    """Start the LiveKit voice agent worker."""
    _setup_logging()
    from sensei.voice_agent import main as agent_main

    sys.exit(agent_main())


def main() -> None:
    """Dispatcher for ``python -m sensei``."""
    _setup_logging()
    parser = argparse.ArgumentParser(prog="sensei", description="SENSEI — Personal AI Assistant")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("server", help="Run the FastMCP tool server")
    sub.add_parser("agent", help="Run the LiveKit voice agent worker")

    args = parser.parse_args()

    if args.command == "server":
        from sensei.mcp_server import main as server_main

        server_main()
    elif args.command == "agent":
        from sensei.voice_agent import main as agent_main

        agent_main()


if __name__ == "__main__":
    main()

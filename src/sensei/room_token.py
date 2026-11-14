"""Room tokens for the phone app (Phase 1 of the split-brain plan).

A token is the whole pairing story for now. It names the room and device, sets
how long it is valid, and asks LiveKit to dispatch the SENSEI worker
(``agent_name="sensei-voice"``) into that room when the device joins — so
"the phone is in room X" means "SENSEI is in room X", with no manual job
dispatch and no second command to run.

Only text crosses the wire (Design B), so the token grants data publishing and
subscription but **no** microphone/camera publishing.

The API *secret* stays on the PC: this command signs with it and prints the
result. A token is not money and expires on its own.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone

from livekit import api

from sensei.config import cfg

# Must match the ``agent_name`` in ``voice_agent.main()`` — that pairing is
# what makes an explicit dispatch land on this worker.
AGENT_NAME = "sensei-voice"
DEFAULT_ROOM = "sensei-phone"
DEFAULT_TTL = "6h"

_TTL_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*$", re.IGNORECASE)
_TTL_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_ttl(text: str) -> timedelta:
    """Parse ``90`` / ``30m`` / ``6h`` / ``7d`` into a timedelta.

    Also accepts the forms ``timedelta`` users type by habit (``1h30m`` is not
    supported — one magnitude and one unit, deliberately).
    """
    match = _TTL_RE.match(text or "")
    if not match:
        raise ValueError(
            f"invalid TTL {text!r} — use a number with an optional unit, e.g. 90s, 30m, 6h, 7d"
        )
    amount = float(match.group(1))
    unit = (match.group(2) or "s").lower()
    seconds = amount * _TTL_UNITS[unit]
    if seconds <= 0:
        raise ValueError("TTL must be greater than zero")
    return timedelta(seconds=seconds)


def build_token(
    *,
    room: str = DEFAULT_ROOM,
    identity: str = "phone",
    ttl: timedelta | None = None,
    dispatch: bool = True,
) -> str:
    """Sign a join token for ``room``, optionally dispatching SENSEI into it."""
    token = api.AccessToken(cfg.livekit_api_key, cfg.livekit_api_secret)
    token.with_identity(identity)
    token.with_name(identity)
    token.with_ttl(ttl or parse_ttl(DEFAULT_TTL))
    token.with_grants(
        api.VideoGrants(
            room_join=True,
            room=room,
            # Text-only device: it may send/receive data packets and read,
            # but never publishes audio or video.
            can_publish=False,
            can_subscribe=True,
            can_publish_data=True,
        )
    )
    if dispatch:
        token.with_room_config(
            api.RoomConfiguration(
                agents=[api.RoomAgentDispatch(agent_name=AGENT_NAME)]
            )
        )
    return token.to_jwt()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sensei-agent room-token",
        description="Print a LiveKit join token for the SENSEI phone app.",
    )
    parser.add_argument("--room", default=DEFAULT_ROOM, help=f"room name (default {DEFAULT_ROOM})")
    parser.add_argument("--identity", default="phone", help="participant identity (default phone)")
    parser.add_argument("--ttl", default=DEFAULT_TTL, help="lifetime, e.g. 30m, 6h, 7d (default 6h)")
    parser.add_argument(
        "--no-dispatch",
        action="store_true",
        help="do not summon the SENSEI worker into the room",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print one JSON object (token + metadata) instead of the bare token",
    )
    args = parser.parse_args(argv)

    try:
        ttl = parse_ttl(args.ttl)
    except ValueError as exc:
        parser.error(str(exc))
        return 2  # unreachable; keeps type checkers happy

    room = args.room.strip()
    identity = args.identity.strip()
    if not room or not identity:
        parser.error("--room and --identity must not be empty")

    token = build_token(room=room, identity=identity, ttl=ttl, dispatch=not args.no_dispatch)
    expires_at = datetime.now(timezone.utc) + ttl

    if args.json:
        print(
            json.dumps(
                {
                    "token": token,
                    "url": cfg.livekit_url,
                    "room": room,
                    "identity": identity,
                    "dispatch": not args.no_dispatch,
                    "agent_name": AGENT_NAME,
                    "expires_at": expires_at.isoformat(timespec="seconds"),
                }
            )
        )
        return 0

    # Token on stdout so `room-token > token.txt` / `| pbcopy` stays clean;
    # the human-readable summary goes to stderr.
    print(token)
    print(
        f"room={room} identity={identity} url={cfg.livekit_url} "
        f"expires={expires_at.isoformat(timespec='seconds')} "
        f"dispatch={'yes' if not args.no_dispatch else 'no'}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

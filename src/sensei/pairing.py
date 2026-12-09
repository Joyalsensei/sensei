"""Pairing the phone with the laptop using a short code.

The phone needs one secret: ``SENSEI_PHONE_TOKEN`` from the laptop's ``.env``.
Typing 32 random characters on a phone keyboard is where the "bad token — the
phone sent 35 characters" errors came from: a paste that appended to the old
value, or one character mangled by autocorrect.

So the laptop can instead print a **six-digit code** that lasts five minutes and
works once. The phone posts it to ``/phone/pair`` and gets the real token back,
which means the secret only ever travels machine-to-machine.

Two details that matter:

* The code lives in ``Documents/sensei_notes/phone_pair.json`` rather than in
  memory, because ``sensei-agent pair-code`` is a *different process* from the
  dashboard that redeems it.
* Five wrong tries delete the code. A six-digit number is only 10^6 wide, and a
  code with no attempt limit is a code that can be guessed by a script on the
  tailnet.
* Redemption runs under a lock file. "Read, compare, unlink" lets two
  simultaneous right codes both pass the compare; an atomic rename does not fix
  it on Windows, where two concurrent renames of one file can both report
  success (measured, not assumed). A real file lock is the only thing that
  holds on both platforms.
"""

from __future__ import annotations

import json
import os
import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

_STORE_DIR = Path.home() / "Documents" / "sensei_notes"
_CODE_FILE = _STORE_DIR / "phone_pair.json"

TOKEN_ENV = "SENSEI_PHONE_TOKEN"

# Long enough to walk to the phone, short enough that a leaked code goes stale.
CODE_TTL_S = 300

# A code that can be guessed forever is not a secret.
MAX_ATTEMPTS = 5

_ENV_LOADED = False


class PairError(Exception):
    """A refusal with a sentence the user can act on."""


def _token() -> str:
    """The laptop's phone token, from the environment or ``.env``.

    A bare ``sensei-agent pair-code`` process doesn't import ``sensei.config``,
    so it would otherwise see an empty environment and report "no token set" on
    a machine that has one. ``override=False`` on purpose: an explicit
    environment variable wins over the file, which is what tests and shell
    overrides expect.
    """
    global _ENV_LOADED
    if not _ENV_LOADED:
        _ENV_LOADED = True
        try:
            from dotenv import load_dotenv

            load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env", override=False)
        except Exception:  # python-dotenv is a dependency, but never fatal here
            pass
    return os.environ.get(TOKEN_ENV, "").strip()


def status() -> dict[str, object]:
    """Is a code waiting, and is the surface even open? For the CLI/HUD."""
    token = _token()
    state = _read()
    waiting = bool(state) and time.time() < float(state.get("expires_at", 0))
    return {
        "surface_open": bool(token),
        "pairing_ready": waiting,
        "expires_in_s": max(0, int(float(state.get("expires_at", 0)) - time.time())) if waiting else 0,
    }


def issue(ttl_s: int = CODE_TTL_S) -> str:
    """Create a fresh single-use code and return it.

    Refuses when the surface is closed: a code for a laptop that will reject
    the redeemed token is a code that only produces a confusing failure.
    """
    if not _token():
        raise PairError(
            f"Set {TOKEN_ENV} in .env first — without it the phone surface is closed.",
        )
    code = f"{secrets.randbelow(1_000_000):06d}"
    _STORE_DIR.mkdir(parents=True, exist_ok=True)
    _CODE_FILE.write_text(
        json.dumps({"code": code, "expires_at": time.time() + ttl_s, "attempts": 0}),
        encoding="utf-8",
    )
    return code


def redeem(raw_code: str) -> str:
    """Check a code and hand back the phone token. Consumes the code.

    Redemptions are serialised by a lock file: when two requests carry the right
    code, only one may be answered with the token. Without the lock,
    "read, compare, unlink" lets both pass the compare; a rename is not a
    substitute on Windows, where two concurrent renames of one file can both
    report success.
    """
    expected = _token()
    if not expected:
        raise PairError(
            f"The laptop has no {TOKEN_ENV} set, so there is nothing to pair with.",
        )

    with _pairing_lock():
        state = _read()
        if not state:
            raise PairError(
                "No pairing code is waiting — run `sensei-agent pair-code` on the laptop.",
            )
        if time.time() >= float(state.get("expires_at", 0) or 0):
            _unlink(_CODE_FILE)
            raise PairError(
                "That code has expired — run `sensei-agent pair-code` again for a new one.",
            )

        attempts = int(state.get("attempts", 0) or 0) + 1
        if attempts > MAX_ATTEMPTS:
            _unlink(_CODE_FILE)
            raise PairError(
                "Too many wrong codes — run `sensei-agent pair-code` on the laptop for a new one.",
            )

        code = "".join(character for character in str(raw_code) if character.isdigit())
        if not secrets.compare_digest(code, str(state.get("code", ""))):
            state["attempts"] = attempts
            _write(state)
            raise PairError(f"Wrong code ({attempts} of {MAX_ATTEMPTS}).")

        _unlink(_CODE_FILE)
        return expected


@contextmanager
def _pairing_lock() -> Iterator[None]:
    """Serialise redemptions across threads *and* processes.

    A byte-range lock on ``phone_pair.json.lock``: ``msvcrt`` on Windows,
    ``fcntl`` everywhere else, both stdlib. The code file itself stays where the
    CLI wrote it, so a crash mid-redemption can leave the lock file behind but
    never a half-consumed code.
    """
    lock_path = _CODE_FILE.with_name(_CODE_FILE.name + ".lock")
    try:
        handle = open(lock_path, "a+b")
    except OSError as exc:
        raise PairError(f"Couldn't open the pairing lock: {exc}") from None
    try:
        # msvcrt locks a byte range, so there has to be a byte to lock.
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        except OSError as exc:
            raise PairError(f"Couldn't lock the pairing code: {exc}") from None
        try:
            yield
        finally:
            try:
                if os.name == "nt":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        handle.close()


def _read() -> dict[str, object] | None:
    return _read_path(_CODE_FILE)


def _read_path(path: Path) -> dict[str, object] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _write(state: dict[str, object]) -> None:
    try:
        _CODE_FILE.write_text(json.dumps(state), encoding="utf-8")
    except Exception:
        pass


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except Exception:
        pass

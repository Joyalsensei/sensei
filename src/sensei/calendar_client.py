"""Google Calendar OAuth client — one-time loopback auth + local token store.

SENSEI's calendar integration uses Google's "installed app" OAuth flow:

* ``sensei-agent calendar-auth`` (or ``python -m sensei calendar-auth``)
  starts a local loopback server and opens the browser once. The user signs
  in and consents; Google redirects to ``http://127.0.0.1:<port>``, which the
  flow catches and trades for a refresh token.
* The refresh token is stored in ``Documents/sensei_notes/calendar_token.json``
  next to the reminders/memory files. After that SENSEI silently refreshes
  it forever — no re-consent, no secrets in the repo.

Credentials — pick ONE:

1. Download Google's ``credentials.json`` (OAuth client, type *Desktop app*)
   from the Cloud Console and drop it at the path in
   ``SENSEI_CALENDAR_CREDENTIALS`` (default: ``<project root>/credentials.json``).
2. Or set ``GOOGLE_CLIENT_ID`` + ``GOOGLE_CLIENT_SECRET`` in ``.env`` — the
   client config is built from those (no file needed).

Scope: ``calendar.events`` — read and create events on the user's calendars,
no calendar-level management (no deleting calendars, changing settings, etc).

Every public function is import-safe without network access: the heavy Google
libraries are imported lazily inside the functions, and ``get_service()``
returns ``None`` when not configured / not authorized — callers degrade
gracefully instead of crashing.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

# `.env` is the documented home for GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET, but
# `sensei-agent calendar-auth` reaches this module without importing
# sensei.config — the one module that loads the file. The vars were then
# invisible and auth reported "not configured" despite them being set. Load it
# here too; idempotent, and a no-op when python-dotenv is absent.
try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env", override=False)
except Exception:  # pragma: no cover - optional at runtime
    pass

logger = logging.getLogger(__name__)

# Read + create events on the user's calendars (no calendar management).
SCOPES = ["https://www.googleapis.com/auth/calendar.events"]

# Stored next to the reminders / memory files, outside the repo.
_STORE_DIR = Path.home() / "Documents" / "sensei_notes"
TOKEN_PATH = _STORE_DIR / "calendar_token.json"

# Default location of Google's desktop-client credentials.json.
_CREDENTIALS_DEFAULT = str(Path(__file__).resolve().parent.parent.parent / "credentials.json")

_service = None  # lazy googleapiclient service singleton


# ── Credentials configuration ───────────────────────────────────────────────


def credentials_available() -> bool:
    """True when the user has set up OAuth credentials (file or env vars)."""
    return _client_config() is not None


def _client_config() -> dict | None:
    """The Google client config dict, or None when nothing is configured.

    Prefers ``SENSEI_CALENDAR_CREDENTIALS`` / ``<project>/credentials.json``;
    falls back to ``GOOGLE_CLIENT_ID`` + ``GOOGLE_CLIENT_SECRET`` env vars.
    """
    path = os.environ.get("SENSEI_CALENDAR_CREDENTIALS", "").strip() or _CREDENTIALS_DEFAULT
    if path and Path(path).exists():
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            if "installed" in data or "web" in data:
                return data
            logger.warning("credentials.json at %s has no 'installed'/'web' key", path)
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Could not read calendar credentials at %s: %s", path, exc)

    client_id = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    client_secret = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
    if client_id and client_secret:
        return {
            "installed": {
                "client_id": client_id,
                "client_secret": client_secret,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "redirect_uris": ["http://localhost"],
            }
        }
    return None


# ── Token store ─────────────────────────────────────────────────────────────


def has_token() -> bool:
    """True when a saved token exists (may still be expired — we refresh)."""
    try:
        data = json.loads(TOKEN_PATH.read_text(encoding="utf-8"))
        return bool(data.get("refresh_token") or data.get("token"))
    except (OSError, json.JSONDecodeError):
        return False


def _save_token(credentials) -> None:
    _STORE_DIR.mkdir(parents=True, exist_ok=True)
    TOKEN_PATH.write_text(credentials.to_json(), encoding="utf-8")


def _load_token():
    """Load saved credentials, or None."""
    from google.oauth2.credentials import Credentials

    try:
        return Credentials.from_authorized_user_file(str(TOKEN_PATH), SCOPES)
    except (OSError, json.JSONDecodeError, ValueError):
        return None


# ── Auth flow ───────────────────────────────────────────────────────────────


def authorize(timeout_seconds: int = 120) -> str:
    """Run the one-time browser consent flow. Returns a human status line.

    Opens the default browser to Google's consent page, starts a loopback
    server on a free port, saves the resulting refresh token, and returns.
    Raises a friendly ``RuntimeError`` when credentials aren't configured.
    """
    client_config = _client_config()
    if client_config is None:
        raise RuntimeError(
            "No Google Calendar credentials configured. Put Google's "
            "credentials.json (Desktop app OAuth client) in the project root, "
            "or set GOOGLE_CLIENT_ID + GOOGLE_CLIENT_SECRET in .env."
        )
    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_config(
        client_config, SCOPES, redirect_uri="http://localhost"
    )
    credentials = flow.run_local_server(
        port=0,
        open_browser=True,
        access_type="offline",
        prompt="consent",
        timeout_seconds=timeout_seconds,
    )
    if not credentials.refresh_token:
        # Offline access was denied or unavailable — we cannot refresh later.
        raise RuntimeError("Google did not return a refresh token; re-run calendar-auth and approve the consent.")
    _save_token(credentials)
    global _service
    _service = None  # drop any stale singleton so the fresh token is used
    return (
        "Calendar authorized and saved. You can close that browser tab — "
        "SENSEI will use your calendar from now on."
    )


def status() -> str:
    """Human-readable auth status for the CLI / HUD."""
    if not credentials_available():
        return (
            "Calendar: not configured — put Google's credentials.json (Desktop "
            "app OAuth client) in the project root, or set GOOGLE_CLIENT_ID + "
            "GOOGLE_CLIENT_SECRET in .env, then run `sensei-agent calendar-auth`."
        )
    if has_token():
        return "Calendar: connected (Google account authorized, token saved)."
    return (
        "Calendar: credentials found but not authorized yet — run "
        "`sensei-agent calendar-auth` to sign in once."
    )


# ── Service access ──────────────────────────────────────────────────────────


def _get_token_or_refresh():
    """Load saved credentials, refreshing if expired. None when unavailable.

    A revoked/expired refresh token returns None so callers can tell the
    user to re-run ``calendar-auth`` instead of crashing mid-turn.
    """
    credentials = _load_token()
    if credentials is None:
        return None
    if credentials.expired:
        try:
            from google.auth.transport.requests import Request

            credentials.refresh(Request())
            _save_token(credentials)  # persist the new access token
        except Exception as exc:
            logger.warning("Calendar token refresh failed: %s", exc)
            return None
    return credentials


def get_service():
    """Lazy googleapiclient Calendar service, or None when not usable."""
    global _service
    if _service is not None:
        return _service
    if not has_token():
        return None
    credentials = _get_token_or_refresh()
    if credentials is None:
        return None
    try:
        from googleapiclient.discovery import build

        _service = build("calendar", "v3", credentials=credentials, cache_discovery=False)
        return _service
    except Exception as exc:
        logger.warning("Could not build Calendar service: %s", exc)
        return None


def reset_service() -> None:
    """Drop the cached service (used by tests and after re-auth)."""
    global _service
    _service = None
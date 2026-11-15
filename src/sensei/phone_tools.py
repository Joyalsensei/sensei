"""Laptop actions the phone is allowed to ask for — the phone↔PC relay.

The phone runs its own tools, but a few things only exist on the laptop:
opening a tab in the desktop browser, or launching a search from there. Those
implementations live inside the MCP tool closures (``tools/web.py``), which
aren't importable as plain functions, so this module keeps the small whitelist
the relay needs.

Only what is listed in ``ACTIONS`` can run. The phone sends an action *name*
and its arguments, never a command, so a leaked token can turn the relay into
a browser remote — not a remote shell.
"""

from __future__ import annotations

import logging
import time
import urllib.parse
import webbrowser
from typing import Any, Callable

logger = logging.getLogger(__name__)

# Matches tools/web.py: the browser's own audio can feed back into the mic, so
# a turn that opened a tab waits before listening again.
_BROWSER_PAUSE_S = 1.5

# A phone request shouldn't be able to open an unbounded pile of tabs.
_MAX_TABS = 5


class ToolError(ValueError):
    """The action exists but the arguments don't make sense."""


class UnknownTool(LookupError):
    """No such action on the whitelist."""


def _url(raw: Any) -> str:
    url = str(raw or "").strip()
    if not url:
        raise ToolError("No URL given.")
    if "://" in url:
        if not url.startswith(("http://", "https://")):
            raise ToolError(f"Only http and https links can be opened, not {url.split('://')[0]}.")
        return url
    return "https://" + url


def _query(raw: Any) -> str:
    query = str(raw or "").strip()
    if not query:
        raise ToolError("No search text given.")
    return query


def open_url(args: dict[str, Any]) -> str:
    """Open one link in the laptop's default browser."""
    url = _url(args.get("url"))
    webbrowser.open(url)
    time.sleep(_BROWSER_PAUSE_S)
    return f"Opened {url} on the laptop."


def open_tabs(args: dict[str, Any]) -> str:
    """Open several links, newest last, capped so this stays a small favour."""
    raw = args.get("urls")
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        raise ToolError("Expected a list of URLs.")
    urls = [_url(item) for item in raw[:_MAX_TABS]]
    if not urls:
        raise ToolError("No URLs given.")
    for url in urls:
        webbrowser.open(url)
    time.sleep(_BROWSER_PAUSE_S)
    return f"Opened {len(urls)} tab(s) on the laptop."


def search_web(args: dict[str, Any]) -> str:
    """Run a Google search in the laptop's browser."""
    query = _query(args.get("query"))
    webbrowser.open(f"https://www.google.com/search?q={urllib.parse.quote(query)}")
    return f"Opened Google results for '{query}' on the laptop."


def search_youtube(args: dict[str, Any]) -> str:
    """Run a YouTube search in the laptop's browser."""
    query = _query(args.get("query"))
    webbrowser.open(f"https://www.youtube.com/results?search_query={urllib.parse.quote(query)}")
    return f"Opened YouTube results for '{query}' on the laptop."


ACTIONS: dict[str, Callable[[dict[str, Any]], str]] = {
    "open_url": open_url,
    "open_tabs": open_tabs,
    "search_web": search_web,
    "search_youtube": search_youtube,
}


def run(tool: str, args: dict[str, Any] | None = None) -> str:
    """Run one whitelisted action, or raise for the endpoint to report."""
    action = ACTIONS.get(tool)
    if action is None:
        known = ", ".join(sorted(ACTIONS))
        raise UnknownTool(f"The laptop has no action {tool!r}. It knows: {known}.")
    return action(args or {})

"""Laptop actions the phone is allowed to ask for — the phone↔PC relay.

The phone runs its own tools, but the laptop has the whole SENSEI tool set:
weather, finance, notes, skills, calendar, the desktop browser and more. Those
live inside MCP tool closures (``sensei/tools/*.py``), which aren't importable
as plain functions, so this module builds a catalogue out of the same modules
the server registers — the phone sees exactly the tools the laptop has, with
their real signatures and docstrings.

Only names in that catalogue (plus the small ``ACTIONS`` map kept for older
phone builds) can run. The phone sends a tool *name* and its arguments, never a
command, so a leaked token can't turn the relay into a remote shell.
"""

from __future__ import annotations

import importlib
import inspect
import json
import logging
import time
import types
import typing
import urllib.parse
import webbrowser
from functools import lru_cache
from typing import Any, Callable, Union, get_args, get_origin, get_type_hints

logger = logging.getLogger(__name__)

# The catalogue is built from the very same modules the MCP server registers,
# so "every laptop tool" stays true without a second list to keep in step.
_TOOL_MODULES = (
    "breadth",
    "calendar",
    "desktop",
    "finance",
    "memory",
    "productivity",
    "reminders",
    "scheduler",
    "session",
    "skills",
    "system",
    "utils",
    "weather",
    "web",
)

# A spoken answer can't be a wall of JSON. Long results are cut, not summarised
# here — the model reading them out is what shortens them.
_MAX_RESULT_CHARS = 1800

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


# ── The catalogue ────────────────────────────────────────────────────────────
#
# Every tool module defines its tools inside ``register(mcp)`` as closures, so
# there is no importable function to call. This recorder stands in for the MCP
# server: ``register`` decorates its functions against it and we keep them all.
# That means the phone gets the laptop's real tools — signatures, docstrings and
# behaviour — rather than a hand-written copy that drifts.


class _Recorder:
    """A stand-in MCP server that keeps the functions instead of publishing them."""

    def __init__(self, into: dict[str, Callable[..., Any]]) -> None:
        self._into = into

    def tool(self, *args: Any, **kwargs: Any) -> Callable[..., Any]:
        def decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
            self._into[fn.__name__] = fn
            return fn

        # Both @mcp.tool and @mcp.tool() appear in the tool modules.
        if len(args) == 1 and callable(args[0]) and not kwargs:
            return decorate(args[0])
        return decorate


@lru_cache(maxsize=1)
def _laptop_tools() -> dict[str, Callable[..., Any]]:
    """name -> function for every tool the laptop registers, built once."""
    found: dict[str, Callable[..., Any]] = {}
    for module_name in _TOOL_MODULES:
        try:
            module = importlib.import_module(f"sensei.tools.{module_name}")
            register = getattr(module, "register", None)
            if register is None:
                continue
            register(_Recorder(found))
        except Exception as exc:  # one broken module must not empty the relay
            logger.warning("Relay: tool module %s unavailable (%s)", module_name, exc)
    return found


def _docstring(fn: Callable[..., Any]) -> tuple[str, dict[str, str]]:
    """Split a Google-style docstring into a summary and per-argument notes."""
    raw = inspect.cleandoc(fn.__doc__ or "")
    if not raw:
        return "", {}

    summary: list[str] = []
    params: dict[str, str] = {}
    section = "summary"
    current: str | None = None
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped.lower() in ("parameters:", "args:", "arguments:"):
            section = "params"
            continue
        if stripped.lower() in ("returns:", "raises:", "yields:", "notes:"):
            section = "other"
            continue
        if section == "summary":
            summary.append(stripped)
        elif section == "params" and stripped:
            # "name: what it is" — continuation lines belong to the same name.
            if ":" in stripped and not stripped.startswith(" "):
                key, _, detail = stripped.partition(":")
                if key and " " not in key.strip():
                    current = key.strip()
                    params[current] = detail.strip()
                    continue
            if current is not None:
                params[current] = (params[current] + " " + stripped).strip()

    text = " ".join(part for part in summary if part).strip()
    return text, params


def _json_type(hint: Any) -> dict[str, Any]:
    """A rough JSON-schema type for one annotation; STRING when unsure."""
    origin = get_origin(hint)
    args = get_args(hint)

    if origin in (Union, getattr(types, "UnionType", Union)):
        options = [item for item in args if item is not type(None)]
        return _json_type(options[0]) if options else {"type": "STRING"}
    if origin in (list, tuple, set):
        item = _json_type(args[0]) if args else {"type": "STRING"}
        return {"type": "ARRAY", "items": item}
    if hint is int:
        return {"type": "INTEGER"}
    if hint is float:
        return {"type": "NUMBER"}
    if hint is bool:
        return {"type": "BOOLEAN"}
    return {"type": "STRING"}


def _schema(fn: Callable[..., Any], notes: dict[str, str]) -> dict[str, Any]:
    """The functionParameters object Gemini expects, from the real signature."""
    try:
        hints = get_type_hints(fn)
    except Exception:
        hints = {}
    properties: dict[str, Any] = {}
    required: list[str] = []
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        return {"type": "OBJECT", "properties": properties}

    for name, parameter in signature.parameters.items():
        if parameter.kind in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD):
            continue
        prop = _json_type(hints.get(name, str))
        if notes.get(name):
            prop["description"] = notes[name]
        properties[name] = prop
        if parameter.default is parameter.empty:
            required.append(name)

    schema: dict[str, Any] = {"type": "OBJECT", "properties": properties}
    if required:
        schema["required"] = required
    return schema


def catalog() -> list[dict[str, Any]]:
    """What the phone is allowed to call, described well enough to choose from."""
    items: list[dict[str, Any]] = []
    for name, fn in sorted(_laptop_tools().items()):
        summary, notes = _docstring(fn)
        items.append(
            {
                "name": name,
                "description": summary or name.replace("_", " "),
                "parameters": _schema(fn, notes),
            }
        )
    return items


def _coerce(hint: Any, value: Any) -> Any:
    """Turn what the model sent into what the signature wants.

    JSON has no int/bool distinction to speak of and models happily send "3"
    for an int or "yes" for a bool, so the types are repaired here rather than
    letting a TypeError look like a broken laptop.
    """
    if value is None:
        return None
    origin = get_origin(hint)
    args = get_args(hint)
    if origin in (Union, getattr(types, "UnionType", Union)):
        options = [item for item in args if item is not type(None)]
        return _coerce(options[0], value) if options else value
    if origin in (list, tuple, set):
        items = value if isinstance(value, list) else [value]
        inner = args[0] if args else str
        return [_coerce(inner, item) for item in items]
    if hint is bool:
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "y", "on")
        return bool(value)
    if hint is int:
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return value
    if hint is float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return value
    if hint is str:
        if isinstance(value, str):
            return value
        if isinstance(value, (dict, list)):
            return json.dumps(value)
        return str(value)
    return value


def _arguments(fn: Callable[..., Any], args: dict[str, Any]) -> dict[str, Any]:
    """Keep only real parameters, coerced, and complain about a missing one."""
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        return dict(args)
    try:
        hints = get_type_hints(fn)
    except Exception:
        hints = {}

    kwargs: dict[str, Any] = {}
    missing: list[str] = []
    for name, parameter in signature.parameters.items():
        if parameter.kind in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD):
            continue
        if name in args:
            kwargs[name] = _coerce(hints.get(name, str), args[name])
        elif parameter.default is parameter.empty:
            missing.append(name)
    if missing:
        raise ToolError(f"{fn.__name__} needs {', '.join(missing)}.")
    return kwargs


def _shorten(text: Any) -> str:
    result = text if isinstance(text, str) else str(text if text is not None else "")
    result = result.strip()
    if len(result) > _MAX_RESULT_CHARS:
        result = result[:_MAX_RESULT_CHARS].rstrip() + " …(cut)"
    return result or "The laptop did it."


def run(tool: str, args: dict[str, Any] | None = None) -> str:
    """Run one laptop tool, or raise for the endpoint to report."""
    payload = args or {}

    # The original four stay: older builds of the phone only know those names.
    action = ACTIONS.get(tool)
    if action is not None:
        return action(payload)

    fn = _laptop_tools().get(tool)
    if fn is None:
        raise UnknownTool(f"The laptop has no tool {tool!r}.")
    if inspect.iscoroutinefunction(fn):
        raise ToolError(f"{tool} is async and can't be relayed yet.")

    try:
        return _shorten(fn(**_arguments(fn, payload)))
    except ToolError:
        raise
    except TypeError as exc:
        raise ToolError(str(exc)) from exc
    except Exception as exc:
        logger.warning("Phone relay: %s failed (%s)", tool, exc)
        raise ToolError(f"That failed on the laptop: {exc}") from exc

"""Breadth tools — Phase 5: markets summary, GitHub, and light calendar.

All free, no key required:

* **Markets** — Yahoo Finance chart API (same source as ``get_stock_price``),
  batched for a market-wide summary instead of one ticker at a time.
* **GitHub** — the public REST API (unauthenticated: 60 req/h core, 10
  req/min search). Polite: every lookup is cached for a few minutes so SENSEI
  never hammers the endpoint on repeat questions.
* **Calendar** — real Google/Microsoft calendar sync needs OAuth, which is a
  bigger project for the future laptop. What ships here are the two most
  asked no-auth date questions: \"how many days until X\" and \"what time is
  it in <timezone>\" (stdlib zoneinfo). Reminders (set_reminder / list) are
  the local schedule store.

Keep outputs short and speakable — SENSEI reads these aloud.
"""

from __future__ import annotations

import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sensei.tools.base import _fetch_json

# GitHub public API is rate-limited when unauthenticated — cache every answer.
_GH_CACHE_TTL_S = 300
_gh_cache: dict[str, tuple[float, object]] = {}


def _cached_json(url: str, key: str, ttl: float = _GH_CACHE_TTL_S):
    now = time.monotonic()
    hit = _gh_cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    data = _fetch_json(url)
    _gh_cache[key] = (now, data)
    return data


def _pct(market: float, prev_close: float) -> str:
    if not prev_close:
        return ""
    change = market - prev_close
    sign = "+" if change >= 0 else ""
    return f"({sign}{change:.2f} / {sign}{change / prev_close * 100:.2f}%)"


def register(mcp):
    @mcp.tool()
    def get_market_summary(
        indices: str = "^GSPC,^DJI,^IXIC,^NSEI,^BSESN",
    ) -> str:
        """Summary of major stock indices right now (US + India by default).

        Parameters:
            indices: comma-separated Yahoo index symbols. Common ones:
                ^GSPC (S&P 500), ^DJI (Dow), ^IXIC (Nasdaq), ^NSEI (Nifty 50),
                ^BSESN (Sensex), ^FTSE, ^N225, BTC-USD for bitcoin.

        Call this when the user asks how the markets are doing, \"market
        update\", or wants a broad read across indices.
        """
        out: list[str] = []
        for sym in [s.strip() for s in indices.split(",") if s.strip()]:
            try:
                data = _fetch_json(
                    f"https://query1.finance.yahoo.com/v8/finance/chart/"
                    f"{urllib.parse.quote(sym.upper())}?interval=1d&range=1d"
                )
                result = data.get("chart", {}).get("result")
                if not result:
                    out.append(f"{sym.upper()}: unavailable")
                    continue
                meta = result[0].get("meta", {})
                price = meta.get("regularMarketPrice")
                prev = meta.get("previousClose", 0)
                state = "open" if meta.get("marketState") == "REGULAR" else "closed"
                line = f"{sym.upper()} {price} {_pct(price, prev)} market {state}"
                out.append(line)
            except Exception as exc:
                out.append(f"{sym.upper()}: error ({exc})")
        return "Market summary:\n" + "\n".join(out)

    @mcp.tool()
    def get_watchlist_prices(symbols: str = "") -> str:
        """Current prices for the user's stock watchlist (one line each).

        Parameters:
            symbols: optional comma-separated tickers (AAPL, GOOGL...). When
                empty, uses the configured SENSEI_STOCK_WATCHLIST (.env).

        Call this when the user asks \"how are my stocks doing\" or wants the
        watchlist checked — more natural than asking one symbol at a time.
        """
        import os

        raw = symbols.strip() or os.environ.get("SENSEI_STOCK_WATCHLIST", "AAPL,GOOGL,TSLA,MSFT")
        tickers = [s.strip().upper() for s in raw.split(",") if s.strip()]
        out: list[str] = []
        for sym in tickers:
            try:
                data = _fetch_json(
                    f"https://query1.finance.yahoo.com/v8/finance/chart/"
                    f"{urllib.parse.quote(sym)}?interval=1d&range=1d"
                )
                result = data.get("chart", {}).get("result")
                if not result:
                    out.append(f"{sym}: not found")
                    continue
                meta = result[0].get("meta", {})
                price = meta.get("regularMarketPrice")
                # range=1d responses carry only ``chartPreviousClose``.
                prev = meta.get("previousClose") or meta.get("chartPreviousClose") or 0
                name = (meta.get("shortName") or sym)[:22]
                out.append(f"{name}: {price} {_pct(price, prev)}")
            except Exception as exc:
                out.append(f"{sym}: error ({exc})")
        return "Watchlist:\n" + "\n".join(out)

    @mcp.tool()
    def github_search_repos(query: str, limit: int = 5) -> str:
        """Search public GitHub repositories by keyword.

        Parameters:
            query: what to look for (e.g. 'voice assistant', 'home automation').
            limit: max results to return (1-5).

        Returns name, star count, language and a one-line description for
        each repo. Useful when the user asks to find an open-source project.
        """
        limit = max(1, min(int(limit or 5), 5))
        try:
            data = _cached_json(
                "https://api.github.com/search/repositories?q="
                + urllib.parse.quote(query)
                + f"&sort=stars&order=desc&per_page={limit}",
                f"repo:{query}:{limit}",
            )
        except Exception as exc:
            return f"Could not search GitHub: {exc}"
        items = data.get("items", []) if isinstance(data, dict) else []
        if not items:
            return f"No GitHub repos found for '{query}'."
        out = [f"Top GitHub repos for '{query}':"]
        for it in items:
            desc = (it.get("description") or "").strip().replace("\n", " ")
            line = f"- {it.get('full_name')} ({it.get('stargazers_count', 0)} stars, {it.get('language') or '?'})"
            if desc:
                line += f" — {desc[:90]}"
            out.append(line)
        return "\n".join(out)

    @mcp.tool()
    def github_user_profile(username: str) -> str:
        """Public profile summary for a GitHub username.

        Returns name, bio, follower/repo counts, location and top languages.
        Use when the user asks about a person or organization on GitHub.
        """
        try:
            user = _cached_json(
                f"https://api.github.com/users/{urllib.parse.quote(username.strip())}",
                f"user:{username.strip().lower()}",
            )
        except Exception as exc:
            return f"Could not fetch GitHub user '{username}': {exc}"
        if not isinstance(user, dict) or "login" not in user:
            return f"GitHub user '{username}' not found."
        parts = [
            f"{user.get('name') or user.get('login')} (@{user.get('login')})",
        ]
        if user.get("bio"):
            parts.append(user["bio"].replace("\n", " ")[:120])
        if user.get("location"):
            parts.append(f"based in {user['location']}")
        parts.append(
            f"{user.get('followers', 0)} followers, {user.get('following', 0)} "
            f"following, {user.get('public_repos', 0)} public repos"
        )
        if user.get("blog"):
            parts.append(f"site: {user['blog']}")
        return ". ".join(parts)

    @mcp.tool()
    def days_until(date_text: str) -> str:
        """How many days until a date (deadline / birthday / event planning).

        Parameters:
            date_text: date in YYYY-MM-DD (or a natural form like '2026-12-25'
                or 'tomorrow' / 'next monday').

        Uses SENSEI's local time. Call for countdown questions the user asks
        instead of doing the math yourself.
        """
        from datetime import date, timedelta

        today = date.today()
        target: date | None = None
        text = date_text.strip().lower()
        try:
            if text in ("tomorrow", "tmrw"):
                target = today + timedelta(days=1)
            elif text == "next week":
                target = today + timedelta(days=7)
            else:
                target = date.fromisoformat(date_text.strip())
        except ValueError:
            return (
                f"Could not parse '{date_text}'. Use YYYY-MM-DD, 'tomorrow', "
                "or 'next week'."
            )
        delta = (target - today).days
        if delta < 0:
            return f"{target.isoformat()} ({target.strftime('%A')}) was {abs(delta)} day(s) ago."
        if delta == 0:
            return f"{target.isoformat()} ({target.strftime('%A')}) is TODAY."
        return (
            f"{target.isoformat()} ({target.strftime('%A')}) is {delta} day(s) "
            "from now."
        )

    @mcp.tool()
    def timezone_now(timezone_name: str) -> str:
        """Current time in a named timezone (e.g. 'Asia/Kolkata', 'America/New_York').

        Call this when the user needs the time somewhere else (meeting with
        someone abroad, relatives overseas). Names are IANA timezones.
        """
        name = timezone_name.strip()
        try:
            now = datetime.now(ZoneInfo(name))
        except ZoneInfoNotFoundError:
            return (
                f"Unknown timezone '{timezone_name}'. Try a city like "
                "'Asia/Kolkata', 'Europe/London', 'America/New_York'."
            )
        except Exception as exc:
            return f"Could not read timezone '{timezone_name}': {exc}"
        offset = now.utcoffset() or timedelta(0)
        total = int(offset.total_seconds())
        sign = "+" if total >= 0 else "-"
        total = abs(total)
        hours, rem = divmod(total, 3600)
        minutes = rem // 60
        off_txt = f"UTC{sign}{hours}" + (f":{minutes:02d}" if minutes else "")
        return (
            f"It is {now.strftime('%H:%M')} in {name} "
            f"({now.strftime('%A, %d %B %Y')}, {off_txt})."
        )

    @mcp.tool()
    def utc_now() -> str:
        """The current UTC time — for scheduling that must not depend on SENSEI's
        local timezone (e.g. writing an ISO timestamp for another system)."""
        now = datetime.now(timezone.utc)
        return f"UTC time is {now.strftime('%Y-%m-%d %H:%M:%S')}."

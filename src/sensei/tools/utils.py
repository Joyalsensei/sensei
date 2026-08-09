"""Utility tools — QR codes, translation, Reddit, country info, calculator, dictionary, news, jokes, quotes, passwords."""

from __future__ import annotations

import re
import secrets
import string
import urllib.parse
import webbrowser
import xml.etree.ElementTree as ET

from sensei.tools.base import _fetch_json, _fetch_text


def register(mcp):
    @mcp.tool()
    def generate_qr(data: str) -> str:
        """Generate a QR code and open it in the browser so you can scan it.

        The QR code contains whatever text or URL you provide.
        Uses goQR.me API (free, no key needed).
        """
        url = f"https://api.qrserver.com/v1/create-qr-code/?size=300x300&data={urllib.parse.quote(data)}"
        webbrowser.open(url)
        return f"Opened a QR code in your browser. Scan it to retrieve: {data[:80]}..."

    @mcp.tool()
    def translate_text(
        text: str,
        target_language: str = "en",
        source_language: str = "auto",
    ) -> str:
        """Translate text from one language to another.

        Parameters:
            text: The text to translate.
            target_language: Target language code (e.g., 'es', 'fr', 'de', 'ja', 'hi').
            source_language: Source language code, or 'auto' to auto-detect.

        Uses Google Translate (free, no key needed).
        """
        try:
            url = (
                "https://translate.googleapis.com/translate_a/single"
                f"?client=gtx&sl={source_language}"
                f"&tl={target_language}&dt=t&q={urllib.parse.quote(text)}"
            )
            data = _fetch_json(url)
            translated = data[0][0][0] if data and data[0] and data[0][0] else ""
            detected = data[2] if len(data) > 2 else source_language

            if not translated:
                return "Translation returned no result."

            msg = f"Translated from {detected}: \"{translated}\""
            if len(text) > 100:
                msg = f"Translated from {detected}: {translated[:200]}"
            return msg
        except Exception as exc:
            return f"Could not translate text: {exc}"

    @mcp.tool()
    def get_reddit_trending(subreddit: str = "all") -> str:
        """Fetch trending posts from Reddit.

        Parameters:
            subreddit: Which subreddit to browse (e.g., 'technology', 'worldnews',
                       'all' for everything trending). Default: 'all'.
        Uses Reddit's RSS feed (free, no API key needed).
        """
        try:
            xml_text = _fetch_text(
                f"https://www.reddit.com/r/{urllib.parse.quote(subreddit)}/hot/.rss"
            )
            root = ET.fromstring(xml_text)
        except Exception as exc:
            return f"Could not fetch Reddit posts: {exc}"

        ns = {"": "http://www.w3.org/2005/Atom"}
        entries = root.findall(".//entry", ns)

        if not entries:
            return f"No posts found in r/{subreddit}."

        posts = [f"Trending on r/{subreddit}:"]
        for entry in entries[:5]:
            title = entry.findtext("title", "", ns)
            author = entry.findtext("author/name", "", ns)
            if title:
                line = f"• {title}"
                if author:
                    line += f" (by {author})"
                posts.append(line)

        return "\n".join(posts)

    @mcp.tool()
    def lookup_country(country: str) -> str:
        """Get information about a country — capital, population, currency, language.

        Uses restcountries.com (free, no key needed).
        """
        try:
            data = _fetch_json(
                f"https://restcountries.com/v3.1/name/"
                f"{urllib.parse.quote(country)}"
            )
        except Exception as exc:
            return f"Could not look up country '{country}': {exc}"

        if not data or not isinstance(data, list):
            return f"No information found for '{country}'."

        try:
            c = data[0]
            name = c.get("name", {}).get("common", country)
            official = c.get("name", {}).get("official", "")
            capital = ", ".join(c.get("capital", ["Unknown"]))
            population = f"{c.get('population', 0):,}"
            region = c.get("region", "Unknown")
            subregion = c.get("subregion", "")
            currencies = ", ".join(
                f"{v['name']} ({k})"
                for k, v in c.get("currencies", {}).items()
            )
            languages = ", ".join(c.get("languages", {}).values())
            area_km = f"{c.get('area', 0):,} km²"
            timezones = ", ".join(c.get("timezones", []))

            return (
                f"{name} ({official}). Capital: {capital}. "
                f"Population: {population}. Region: {region} {subregion}. "
                f"Currency: {currencies}. Language(s): {languages}. "
                f"Area: {area_km}. Timezone(s): {timezones}."
            )
        except (KeyError, IndexError) as exc:
            return f"Could not parse country data: {exc}"

    @mcp.tool()
    def calculate(expression: str) -> str:
        """Evaluate a mathematical expression safely.

        Supports +, -, *, /, ** (power), % (modulo), and parentheses.
        Example: calculate('(15 + 3) * 2 / 4')
        """
        clean = re.sub(r"\s+", "", expression)
        # Digits, + - * / . ( ) % only — no letters (blocks e-notation like
        # '2e999' → inf and any accidental identifier trickery)
        if not re.match(r"^[\d+\-*/.()%]+$", clean):
            return (
                f"Cannot evaluate '{expression}': only numbers and basic operators "
                f"(+, -, *, /, %, **, parentheses) are allowed."
            )
        try:
            result = eval(clean, {"__builtins__": {}}, {})  # noqa: S307
            if isinstance(result, float) and result == int(result):
                result = int(result)
            return f"{expression.strip()} = {result}"
        except Exception as exc:
            return f"Error evaluating '{expression}': {exc}"

    @mcp.tool()
    def define_word(word: str) -> str:
        """Look up definitions, phonetics, and examples of an English word."""
        try:
            data = _fetch_json(
                f"https://api.dictionaryapi.dev/api/v2/entries/en/"
                f"{urllib.parse.quote(word.lower())}"
            )
        except Exception as exc:
            return f"Could not look up '{word}': {exc}"

        if isinstance(data, dict) and "title" in data:
            return f"No definition found for '{word}'."

        try:
            entry = data[0]
            word_name = entry.get("word", word)
            phonetic = entry.get("phonetic") or entry.get("phonetics", [{}])[0].get(
                "text", ""
            )
            meanings = entry.get("meanings", [])
            if not meanings:
                return f"No definitions found for '{word_name}'."

            parts = [f"Definitions for '{word_name}':"]
            if phonetic:
                parts.append(f"Pronounced: {phonetic}")

            for m in meanings[:2]:
                pos = m.get("partOfSpeech", "")
                for i, d in enumerate(m.get("definitions", [])[:2]):
                    definition = d.get("definition", "")
                    example = d.get("example", "")
                    line = f"  As {pos}: {definition}"
                    if example:
                        line += f" Example: {example}"
                    parts.append(line)

            return "\n".join(parts)
        except (KeyError, IndexError) as exc:
            return f"Could not parse definition: {exc}"

    @mcp.tool()
    def get_news_headlines() -> str:
        """Fetch the top news headlines from BBC News (free, no API key)."""
        try:
            xml_text = _fetch_text("https://feeds.bbci.co.uk/news/rss.xml")
            root = ET.fromstring(xml_text)
        except Exception as exc:
            return f"Could not fetch news headlines: {exc}"

        items = root.findall(".//item")
        if not items:
            return "No news headlines available."

        headlines = ["Here are today's top news headlines:"]
        for item in items[:6]:
            title = item.findtext("title", "")
            desc = item.findtext("description", "")
            if title:
                clean_desc = re.sub(r"<[^>]+>", "", desc).strip() if desc else ""
                line = f"• {title}"
                if clean_desc:
                    line += f" — {clean_desc[:120]}"
                    if len(clean_desc) > 120:
                        line += "…"
                headlines.append(line)

        return "\n".join(headlines)

    @mcp.tool()
    def tell_joke() -> str:
        """Tell a random joke."""
        try:
            data = _fetch_json("https://official-joke-api.appspot.com/random_joke")
            setup = data.get("setup", "")
            punchline = data.get("punchline", "")
            if setup and punchline:
                return f"{setup} ... {punchline}"
            return "Could not fetch a joke right now."
        except Exception as exc:
            return f"Could not fetch a joke: {exc}"

    @mcp.tool()
    def get_random_quote() -> str:
        """Get a random inspirational quote."""
        try:
            data = _fetch_json("https://dummyjson.com/quotes/random")
            quote = data.get("quote", "")
            author = data.get("author", "Unknown")
            if quote:
                return f'"{quote}" — {author}'
            return "Could not fetch a quote right now."
        except Exception as exc:
            return f"Could not fetch a quote: {exc}"

    @mcp.tool()
    def generate_password(length: int = 16) -> str:
        """Generate a secure random password.

        Parameters:
            length: How many characters (default 16, min 8, max 64).
        Uses Python's ``secrets`` module (cryptographically secure).
        """
        if length < 8:
            length = 8
        if length > 64:
            length = 64

        chars = string.ascii_letters + string.digits + "!@#$%^&*()"
        password = "".join(secrets.choice(chars) for _ in range(length))
        return f"Generated password ({length} chars): {password}"

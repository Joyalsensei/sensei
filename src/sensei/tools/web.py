"""Browser & web search tools."""

from __future__ import annotations

import time
import urllib.parse
import webbrowser

from sensei.tools.base import _fetch_json


def register(mcp):
    @mcp.tool()
    def open_browser_tabs(urls: list[str]) -> str:
        """Open one or more URLs in the default browser.

        A 1.5-second delay is added after opening to prevent audio feedback
        from the browser feeding back into the microphone.
        """
        opened = []
        for url in urls:
            if not url.startswith(("http://", "https://")):
                url = "https://" + url
            webbrowser.open(url)
            opened.append(url)
        time.sleep(1.5)
        return f"Opened {len(opened)} tab(s): {', '.join(opened)}"

    @mcp.tool()
    def search_web(query: str) -> str:
        """Search the web by opening a Google search page in the browser."""
        url = f"https://www.google.com/search?q={urllib.parse.quote(query)}"
        webbrowser.open(url)
        return f"Opened Google search results for '{query}'."

    @mcp.tool()
    def search_youtube(query: str) -> str:
        """Search YouTube and open the results page in the browser."""
        url = f"https://www.youtube.com/results?search_query={urllib.parse.quote(query)}"
        webbrowser.open(url)
        return f"Opened YouTube search results for '{query}'."

    @mcp.tool()
    def search_maps(
        destination: str,
        origin: str = "",
        travel_mode: str = "driving",
    ) -> str:
        """Open Google Maps directions in the browser.

        Parameters:
            destination: Where you want to go (address or place name).
            origin: Starting point (optional — leave blank for your current location).
            travel_mode: 'driving', 'walking', 'transit', or 'bicycling'.
        """
        params = {
            "api": "1",
            "destination": destination,
            "travelmode": travel_mode,
        }
        if origin:
            params["origin"] = origin
        url = f"https://www.google.com/maps/dir/?api=1&{urllib.parse.urlencode(params)}"
        webbrowser.open(url)
        msg = f"Opened Google Maps directions to '{destination}'"
        if origin:
            msg += f" from '{origin}'"
        msg += f" ({travel_mode})."
        return msg

    @mcp.tool()
    def search_wikipedia(query: str) -> str:
        """Search Wikipedia and return a summary of the top result."""
        try:
            search_data = _fetch_json(
                "https://en.wikipedia.org/w/api.php"
                f"?action=query&list=search&srsearch={urllib.parse.quote(query)}"
                "&format=json&srlimit=1"
            )
            pages = search_data.get("query", {}).get("search", [])
            if not pages:
                return f"No Wikipedia results found for '{query}'."
            title = pages[0]["title"]

            extract_data = _fetch_json(
                "https://en.wikipedia.org/w/api.php"
                "?action=query&prop=extracts&exintro&explaintext"
                f"&titles={urllib.parse.quote(title)}"
                "&format=json"
            )
            page_data = extract_data.get("query", {}).get("pages", {})
            page = next(iter(page_data.values()), None)
            if page is None:
                return f"Found '{title}' on Wikipedia but content is unavailable."
            extract = page.get("extract", "")

            if not extract:
                return f"Found '{title}' on Wikipedia but no summary is available."

            if len(extract) > 600:
                extract = extract[:600].rsplit(".", 1)[0] + "."

            return f"According to Wikipedia: {title}. {extract}"
        except Exception as exc:
            return f"Could not search Wikipedia: {exc}"

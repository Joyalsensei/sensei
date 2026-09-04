"""Shared HTTP helpers and constants for all SENSEI tool modules."""

from __future__ import annotations

import json
import logging
import os
import ssl
import urllib.parse
import urllib.request
from typing import Any

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# HTTP config
# ---------------------------------------------------------------------------

_CTX = ssl.create_default_context()
# Browser-like UA: some free APIs (notably Yahoo Finance) silently reject
# bare custom agents like "sensei-agent/1.0".
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    )
}
_TIMEOUT = 10

# Cache for IP-based location so we don't hammer the geo API
_LOCATION_CACHE: dict[str, Any] | None = None
# Once all geo services have failed, don't retry for the rest of the process
_LOCATION_FAILED: bool = False

# Short timeout for geo-location calls so they fail fast (ip-api.com is often blocked)
_GEO_TIMEOUT = 3


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

def _fetch_json(url: str, timeout: int | None = None) -> dict[str, Any] | list[Any]:
    """GET *url*, return parsed JSON.  Accepts an optional override timeout."""
    req = urllib.request.Request(url, headers=_HEADERS)
    with urllib.request.urlopen(req, context=_CTX, timeout=timeout or _TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _fetch_text(url: str) -> str:
    """GET *url*, return raw text."""
    req = urllib.request.Request(url, headers=_HEADERS)
    with urllib.request.urlopen(req, context=_CTX, timeout=_TIMEOUT) as resp:
        return resp.read().decode("utf-8")


# ---------------------------------------------------------------------------
# Geo-location (multiple free services with auto-fallback)
# ---------------------------------------------------------------------------

def _try_detect_location() -> dict[str, Any] | None:
    """Try multiple geo-IP services and return the first successful result.

    If the user has set ``SENSEI_DEFAULT_LOCATION`` in their .env file,
    that city is geocoded via Open-Meteo instead of using IP geolocation
    (much more accurate).

    Returns a dict with keys: ``city``, ``regionName``, ``country``,
    ``timezone``, ``lat``, ``lon``, ``query`` (IP).  Returns ``None``
    if all services are unreachable.
    """
    global _LOCATION_CACHE, _LOCATION_FAILED
    if _LOCATION_FAILED:
        return None
    if _LOCATION_CACHE is not None:
        return _LOCATION_CACHE

    # Check if user has set a default city in .env (most accurate)
    default_loc = os.environ.get("SENSEI_DEFAULT_LOCATION", "").strip()
    if default_loc:
        try:
            geo_data = _fetch_json(
                f"https://geocoding-api.open-meteo.com/v1/search?name="
                f"{urllib.parse.quote(default_loc)}&count=1&language=en&format=json",
                timeout=_GEO_TIMEOUT,
            )
            results = geo_data.get("results", [])
            if results:
                r = results[0]
                data = {
                    "status": "success",
                    "city": r.get("name", ""),
                    "regionName": r.get("admin1", "") or "",
                    "country": r.get("country", ""),
                    "timezone": r.get("timezone", ""),
                    "lat": float(r.get("latitude", 0)),
                    "lon": float(r.get("longitude", 0)),
                    "query": "default",
                }
                _LOCATION_CACHE = data
                logger.info(
                    "Using SENSEI_DEFAULT_LOCATION: %s (%s, %s)",
                    default_loc, data["city"], data["regionName"]
                )
                return data
        except Exception:
            logger.debug("Could not geocode SENSEI_DEFAULT_LOCATION, falling back to IP…")

    # Service chain — ipinfo.io first (more reliable on blocked networks)
    services = [
        ("https://ipinfo.io/json", lambda d: "city" in d and d.get("ip")),
        ("https://ip-api.com/json/", lambda d: d.get("status") == "success"),
        ("https://ipapi.co/json/", lambda d: "city" in d and d.get("ip")),
    ]

    for url, validator in services:
        try:
            data = _fetch_json(url, timeout=_GEO_TIMEOUT)
            if validator(data):
                # Normalise ipinfo.io / ipapi.co format to ip-api.com keys
                if "ip" in data and "status" not in data:
                    data = {
                        "status": "success",
                        "city": data.get("city", ""),
                        "regionName": data.get("region", ""),
                        "country": data.get("country", ""),
                        "timezone": data.get("timezone", ""),
                        "lat": float(data.get("latitude", 0) or data.get("loc", "0,0").split(",")[0]),
                        "lon": float(data.get("longitude", 0) or data.get("loc", "0,0").split(",")[1] if "," in data.get("loc", "") else 0),
                        "query": data.get("ip", ""),
                    }
                _LOCATION_CACHE = data
                return data
        except Exception:
            logger.debug("Geo service %s failed, trying next…", url.split("/")[2])
            continue

    _LOCATION_FAILED = True  # mark as failed so we don't retry this session
    return None


# ---------------------------------------------------------------------------
# WMO weather codes
# ---------------------------------------------------------------------------

_WMO_CODES: dict[int, str] = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Foggy",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    56: "Light freezing drizzle",
    57: "Dense freezing drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Heavy freezing rain",
    71: "Slight snow fall",
    73: "Moderate snow fall",
    75: "Heavy snow fall",
    77: "Snow grains",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    85: "Slight snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
}

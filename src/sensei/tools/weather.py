"""Weather tool — current conditions + tomorrow forecast."""

from __future__ import annotations

import urllib.parse

from sensei.tools.base import _fetch_json, _try_detect_location, _GEO_TIMEOUT, _TIMEOUT, _WMO_CODES


def register(mcp):
    @mcp.tool()
    def get_weather(location: str = "") -> str:
        """Fetch current weather conditions.

        If you don't provide a location, it will auto-detect via your IP address.
        Uses Open-Meteo (free, no key needed, up to 10,000 calls/day).
        """
        # Get coordinates — either from user-provided city name or auto-detect
        lat: float | None = None
        lon: float | None = None
        place_name = location or "your area"

        if location:
            try:
                geo_data = _fetch_json(
                    f"https://geocoding-api.open-meteo.com/v1/search?name="
                    f"{urllib.parse.quote(location)}&count=1&language=en&format=json",
                    timeout=_GEO_TIMEOUT,
                )
                results = geo_data.get("results", [])
                if results:
                    lat = results[0]["latitude"]
                    lon = results[0]["longitude"]
                    city_name = results[0].get('name', location)
                    region = results[0].get('admin1')
                    place_name = f"{city_name}, {region}" if region else city_name
            except Exception:
                pass
        else:
            geo = _try_detect_location()
            if geo and geo.get("lat") and geo.get("lon"):
                lat = geo["lat"]
                lon = geo["lon"]
                place_name = f"{geo.get('city', '')} {geo.get('regionName', '')}".strip()
                if not place_name:
                    place_name = "your area"

        if lat is None or lon is None:
            return (
                "Could not determine your location. "
                "Try providing a city name, e.g. 'get_weather(location=\"Mumbai\")'."
            )

        try:
            data = _fetch_json(
                f"https://api.open-meteo.com/v1/forecast?"
                f"latitude={lat}&longitude={lon}"
                f"&current=temperature_2m,relative_humidity_2m,"
                f"apparent_temperature,weather_code,wind_speed_10m,"
                f"wind_direction_10m"
                f"&daily=temperature_2m_max,temperature_2m_min,"
                f"weather_code"
                f"&timezone=auto",
                timeout=_TIMEOUT,
            )
        except Exception as exc:
            return f"Could not fetch weather: {exc}"

        try:
            current = data.get("current", {})
            daily = data.get("daily", {})

            temp_c = current.get("temperature_2m", "?")
            feels_like = current.get("apparent_temperature", "?")
            humidity = current.get("relative_humidity_2m", "?")
            wind_speed = current.get("wind_speed_10m", "?")
            wind_dir = current.get("wind_direction_10m", "?")
            weather_code = current.get("weather_code", 0)

            desc = _WMO_CODES.get(weather_code, f"Unknown ({weather_code})")

            compass_dirs = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
                            "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
            if isinstance(wind_dir, (int, float)):
                index = round(wind_dir / 22.5) % 16
                wind_dir_str = compass_dirs[index]
            else:
                wind_dir_str = "?"

            forecast = ""
            if daily and "temperature_2m_max" in daily:
                t_max = daily["temperature_2m_max"][1] if len(daily["temperature_2m_max"]) > 1 else None
                t_min = daily["temperature_2m_min"][1] if len(daily["temperature_2m_min"]) > 1 else None
                t_code = daily["weather_code"][1] if len(daily.get("weather_code", [])) > 1 else None
                if t_max is not None:
                    t_desc = _WMO_CODES.get(t_code, "") if t_code else ""
                    forecast = f" Tomorrow: {t_desc}, high {t_max}°C, low {t_min}°C." if t_desc else f" Tomorrow: high {t_max}°C, low {t_min}°C."

            return (
                f"Weather for {place_name}: {desc}. "
                f"Temperature: {temp_c}°C (feels like {feels_like}°C). "
                f"Humidity: {humidity}%. Wind: {wind_speed} km/h {wind_dir_str}.{forecast}"
            )
        except (KeyError, IndexError) as exc:
            return f"Could not parse weather data: {exc}"

"""System tools — time, location, OS info, workstation lock."""

from __future__ import annotations

import platform
from datetime import datetime, timezone

from sensei.tools.base import _try_detect_location


def register(mcp):
    @mcp.tool()
    def detect_my_location() -> str:
        """Detect your approximate location using your IP address.

        Returns city, region, country, timezone, and coordinates.
        Tries multiple free geo-IP services with automatic fallback.
        """
        data = _try_detect_location()
        if data is None or data.get("status") != "success":
            return (
                "Could not determine your location from your IP address. "
                "Your network may be blocking geo-IP services."
            )

        return (
            f"You appear to be in {data.get('city', 'an unknown city')}, "
            f"{data.get('regionName', '')}, {data.get('country', '')}. "
            f"Timezone: {data.get('timezone', 'unknown')}. "
            f"Coordinates: {data.get('lat', '?')}°N, {data.get('lon', '?')}°E."
        )

    @mcp.tool()
    def get_local_time() -> str:
        """Return the current date and time in your local timezone.

        Uses your system clock only — no network calls, instant response.
        """
        try:
            local = datetime.now(timezone.utc).astimezone()
            tz_name = str(local.tzinfo) or "local time"
            tz_abbr = local.strftime("%Z")
            offset = local.strftime("%z")
            return (
                f"It's {local.strftime('%I:%M %p').lstrip('0')} on "
                f"{local.strftime('%A, %B %d, %Y')}. "
                f"Timezone: {tz_name} ({tz_abbr}, UTC{offset[:3]}:{offset[3:]})"
            )
        except Exception as exc:
            return f"Could not determine local time: {exc}"

    @mcp.tool()
    def get_time() -> str:
        """Return the current UTC date and time as an ISO-8601 string.

        For a human-friendly local time, use ``get_local_time`` instead.
        """
        return datetime.now(timezone.utc).isoformat()

    @mcp.tool()
    def get_system_info() -> str:
        """Return information about this computer — OS, uptime, and CPU.

        Useful for diagnostics or when the user asks about their system.
        """
        os_name = platform.system()
        os_ver = platform.version()
        os_release = platform.release()
        machine = platform.machine()
        processor = platform.processor()
        hostname = platform.node()

        uptime_hours = 0
        try:
            import ctypes
            uptime_ms = ctypes.windll.kernel32.GetTickCount64()
            uptime_hours = uptime_ms / 3600000
        except Exception:
            pass

        parts = [
            f"System: {os_name} {os_release} (build {os_ver})",
            f"Processor: {processor or machine}",
            f"Hostname: {hostname}",
        ]
        if uptime_hours:
            days = int(uptime_hours // 24)
            hours = int(uptime_hours % 24)
            parts.append(f"Uptime: {days} day(s), {hours} hour(s)")

        return ". ".join(parts)

    @mcp.tool()
    def lock_workstation() -> str:
        """Lock your Windows PC immediately (like Win+L).

        Only works on Windows.
        """
        try:
            import ctypes
            ctypes.windll.user32.LockWorkStation()
            return "Workstation locked."
        except Exception as exc:
            return f"Could not lock workstation: {exc}. This feature works on Windows only."

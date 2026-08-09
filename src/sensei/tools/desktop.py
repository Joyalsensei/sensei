"""Desktop control tools — screenshot, battery, volume, clipboard, media keys, window management."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path


def register(mcp):
    @mcp.tool()
    def take_screenshot() -> str:
        """Take a screenshot and save it to your Desktop.

        Returns the filename of the saved screenshot.
        """
        try:
            import pyautogui
            desktop = Path.home() / "Desktop"
            timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            path = desktop / f"screenshot_{timestamp}.png"
            pyautogui.screenshot(str(path))
            return f"Screenshot saved to Desktop as screenshot_{timestamp}.png"
        except Exception as exc:
            return f"Could not take screenshot: {exc}"

    @mcp.tool()
    def get_battery_status() -> str:
        """Check your laptop's battery level and charging status.

        Uses psutil (free, no API key).
        """
        try:
            import psutil
            battery = psutil.sensors_battery()
            if battery is None:
                return "No battery detected — this might be a desktop PC."
            percent = battery.percent
            charging = battery.power_plugged
            status = "charging" if charging else "on battery"
            secs_left = battery.secsleft
            if secs_left == psutil.POWER_TIME_UNLIMITED:
                time_left = "unlimited (plugged in)"
            elif secs_left == psutil.POWER_TIME_UNKNOWN:
                time_left = "unknown"
            else:
                hours = int(secs_left // 3600)
                mins = int((secs_left % 3600) // 60)
                time_left = f"about {hours}h {mins}m"

            return (
                f"Battery: {percent:.0f}% ({status}). "
                f"Time remaining: {time_left}."
            )
        except Exception as exc:
            return f"Could not check battery: {exc}"

    @mcp.tool()
    def set_volume(level: int) -> str:
        """Set the system master volume to a level between 0 and 100.

        Uses pycaw (free, Windows only).
        Example: set_volume(50) → 50% volume.
        """
        if not 0 <= level <= 100:
            return "Volume level must be between 0 and 100."
        try:
            from pycaw.utils import AudioUtilities
            sessions = AudioUtilities.GetAllSessions()
            if not sessions:
                return "No audio sessions found."
            target = level / 100.0
            for session in sessions:
                volume = session.SimpleAudioVolume
                if volume is not None:
                    volume.SetMasterVolume(target, None)
            return f"Volume set to {level}%."
        except Exception as exc:
            return f"Could not set volume: {exc}"

    @mcp.tool()
    def mute_audio() -> str:
        """Mute the system audio."""
        try:
            from pycaw.utils import AudioUtilities
            sessions = AudioUtilities.GetAllSessions()
            for session in sessions:
                volume = session.SimpleAudioVolume
                if volume is not None:
                    volume.SetMute(True, None)
            return "Audio muted."
        except Exception as exc:
            return f"Could not mute audio: {exc}"

    @mcp.tool()
    def unmute_audio() -> str:
        """Unmute the system audio."""
        try:
            from pycaw.utils import AudioUtilities
            sessions = AudioUtilities.GetAllSessions()
            for session in sessions:
                volume = session.SimpleAudioVolume
                if volume is not None:
                    volume.SetMute(False, None)
            return "Audio unmuted."
        except Exception as exc:
            return f"Could not unmute audio: {exc}"

    @mcp.tool()
    def get_clipboard() -> str:
        """Read the current text from your clipboard."""
        try:
            import pyperclip
            text = pyperclip.paste()
            if not text:
                return "Clipboard is empty."
            if len(text) > 500:
                text = text[:500] + "…"
            return f"Clipboard contains: {text}"
        except Exception as exc:
            return f"Could not read clipboard: {exc}"

    @mcp.tool()
    def set_clipboard(text: str) -> str:
        """Copy text to your clipboard."""
        try:
            import pyperclip
            pyperclip.copy(text)
            return f"Copied '{text[:100]}' to clipboard."
        except Exception as exc:
            return f"Could not copy to clipboard: {exc}"

    @mcp.tool()
    def control_media(action: str) -> str:
        """Control media playback on your PC.

        Parameters:
            action: 'play', 'pause', 'next', 'previous', 'play_pause'.

        Simulates media keys (works with Spotify, YouTube, etc.).
        """
        KEYS = {
            "play_pause": 0xB3,
            "play": 0xB3,
            "pause": 0xB3,
            "next": 0xB0,
            "previous": 0xB1,
            "prev": 0xB1,
            "stop": 0xB2,
        }
        vk = KEYS.get(action.lower().strip())
        if vk is None:
            return (
                f"Unknown action '{action}'. Use: play, pause, play_pause, "
                f"next, previous, or stop."
            )
        try:
            import ctypes
            ctypes.windll.user32.keybd_event(vk, 0, 0, 0)  # key down
            time.sleep(0.05)
            ctypes.windll.user32.keybd_event(vk, 0, 2, 0)  # key up
            return f"Media: {action}."
        except Exception as exc:
            return f"Could not send media command: {exc}"

    @mcp.tool()
    def show_desktop() -> str:
        """Minimize all windows and show the desktop (like Win+D).

        Only works on Windows.
        """
        try:
            import ctypes
            ctypes.windll.user32.keybd_event(0x5B, 0, 0, 0)  # Win down
            time.sleep(0.05)
            ctypes.windll.user32.keybd_event(0x44, 0, 0, 0)  # D down
            time.sleep(0.05)
            ctypes.windll.user32.keybd_event(0x44, 0, 2, 0)  # D up
            time.sleep(0.05)
            ctypes.windll.user32.keybd_event(0x5B, 0, 2, 0)  # Win up
            return "Desktop shown."
        except Exception as exc:
            return f"Could not show desktop: {exc}"

    @mcp.tool()
    def snap_window(direction: str = "left") -> str:
        """Snap the active window to the left or right half of the screen.

        Parameters:
            direction: 'left' or 'right'.

        Uses Windows shortcut (Win + Left/Right arrow).
        """
        arrows = {
            "left": 0x25,     # VK_LEFT
            "right": 0x27,    # VK_RIGHT
        }
        vk = arrows.get(direction.lower().strip())
        if vk is None:
            return "Direction must be 'left' or 'right'."
        try:
            import ctypes
            ctypes.windll.user32.keybd_event(0x5B, 0, 0, 0)  # Win down
            time.sleep(0.05)
            ctypes.windll.user32.keybd_event(vk, 0, 0, 0)  # Arrow down
            time.sleep(0.05)
            ctypes.windll.user32.keybd_event(vk, 0, 2, 0)  # Arrow up
            time.sleep(0.05)
            ctypes.windll.user32.keybd_event(0x5B, 0, 2, 0)  # Win up
            return f"Window snapped {direction}."
        except Exception as exc:
            return f"Could not snap window: {exc}"

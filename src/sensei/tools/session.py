"""Session tools — let SENSEI end the conversation gracefully when told to.

The user's farewell (\"goodbye, boss\" / \"goodnight, SENSEI\") routes through
this tool so the session winds down *after* SENSEI finishes her reply
instead of only via the silence timeout. The reason is recorded for the
standby process: \"quiet\" puts the mic fully off, anything else returns to
ambient wake-listening.

Handled by the voice agent's command handler (same path as the HUD's END
SESSION button); a standalone run without a live agent returns a clean
\"not running\" message instead of raising.
"""

from __future__ import annotations


def register(mcp):
    @mcp.tool()
    def end_session(reason: str = "goodbye") -> str:
        """End the current conversation session after SENSEI finishes replying.

        Parameters:
            reason: Why the session is ending —
                'goodbye' — the user is done talking for now (back to standby,
                    ambient wake-listening).
                'quiet' — the user said goodnight / wants the microphone off
                    entirely (quiet mode).

        Call this SILENTLY only when the user clearly wants to stop talking —
        a farewell (\"goodbye, boss\"), \"goodnight\", \"go to sleep\", \"shut
        down\", \"see you\", or an explicit \"end the session\". Keep your
        farewell as the final reply you speak — the session ends right after
        you finish talking. Never call it mid-task, when the user only said
        \"bye\" conversationally but keeps asking things, or on your own
        initiative.
        """
        try:
            from sensei import hud_state

            result = hud_state.execute_command(
                "end_session", {"reason": reason}
            )
            if result.get("ok"):
                return (
                    "Understood — ending the session after this reply. "
                    f"(reason: {reason})"
                )
            return f"Could not end the session: {result.get('error', 'unknown')}"
        except Exception as exc:  # pragma: no cover — defensive
            return f"Could not end the session: {exc}"

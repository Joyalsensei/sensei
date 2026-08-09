"""Reminder tools — set, list, delete, and clear reminders.

Uses local imports (``from sensei.reminder_store import ...``) inside each
function body to avoid circular import issues with the reminder_store module.
"""

from __future__ import annotations


def register(mcp):
    @mcp.tool()
    def set_reminder(text: str, datetime_iso: str) -> str:
        """Save a custom reminder that SENSEI will speak aloud at the given time.

        Parameters:
            text: The reminder message (e.g. 'Call John', 'Meeting in 10 minutes').
            datetime_iso: ISO-8601 datetime string when the reminder should fire.
                For today: '2026-07-27T15:00:00' for 3 PM.
                You can use get_local_time() to find the user's current time first.

        The reminder will be announced by the proactive background agent
        when the time comes.  Use list_reminders() to see saved reminders,
        and delete_reminder() to remove one.
        """
        try:
            from sensei.reminder_store import add_reminder
            reminder = add_reminder(text=text, datetime_iso=datetime_iso)
            return (
                f"Reminder saved: '{text}' for {datetime_iso}. "
                f"Reminder ID: {reminder.id}"
            )
        except Exception as exc:
            return f"Could not save reminder: {exc}"

    @mcp.tool()
    def list_reminders() -> str:
        """List all saved reminders with their IDs and scheduled times.

        Use the ID from the output to delete a specific reminder.
        """
        try:
            from sensei.reminder_store import list_reminders as _list
            reminders = _list()
            if not reminders:
                return "No reminders saved."
            parts = [f"You have {len(reminders)} reminder(s):"]
            for r in reminders:
                parts.append(f"  • [{r.id}] {r.text} — at {r.datetime_iso}")
            return "\n".join(parts)
        except Exception as exc:
            return f"Could not list reminders: {exc}"

    @mcp.tool()
    def delete_reminder(reminder_id: str) -> str:
        """Delete a reminder by its ID.

        Use list_reminders() to find the ID of the reminder you want to delete.
        """
        try:
            from sensei.reminder_store import remove_reminder
            if remove_reminder(reminder_id):
                return f"Reminder {reminder_id} deleted."
            return f"No reminder found with ID '{reminder_id}'."
        except Exception as exc:
            return f"Could not delete reminder: {exc}"

    @mcp.tool()
    def clear_reminders() -> str:
        """Delete all reminders at once.

        Asks user for confirmation first (via the permission rules).
        """
        try:
            from sensei.reminder_store import clear_all_reminders
            count = clear_all_reminders()
            if count:
                return f"Cleared all {count} reminder(s)."
            return "No reminders to clear."
        except Exception as exc:
            return f"Could not clear reminders: {exc}"

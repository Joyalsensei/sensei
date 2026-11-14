"""Scheduler tools — recurring spoken tasks, distinct from one-shot reminders.

``set_reminder`` fires once at a datetime. These tools repeat: a cron
expression, a fixed interval, or a single future time. The proactive agent
speaks whatever falls due, so the tools only have to write the task down.
"""

from __future__ import annotations


def register(mcp):
    @mcp.tool()
    def schedule_task(text: str, schedule_type: str, schedule_value: str) -> str:
        """Schedule something SENSEI should say on a repeating basis.

        Parameters:
            text: What to say when it fires (e.g. 'Morning briefing, boss.').
            schedule_type: 'cron', 'interval' or 'once'.
            schedule_value: For 'cron' a 5-field expression like
                '0 8 * * 1-5' (08:00 on weekdays). For 'interval' a number of
                seconds. For 'once' an ISO datetime like
                '2026-08-02T15:00:00'.

        Use this only when the user wants something to HAPPEN REPEATEDLY
        ("every morning", "every hour", "each Monday"). For a single
        one-off reminder, use set_reminder() instead.
        """
        try:
            from sensei.scheduler import add_task

            task = add_task(text=text, schedule_type=schedule_type, schedule_value=schedule_value)
            when = task.next_run or "never"
            return (
                f"Scheduled: '{task.text}' {task.describe()}. "
                f"Next: {when}."
            )
        except ValueError as exc:
            return f"Could not schedule that: {exc}"
        except Exception as exc:
            return f"Could not schedule that: {exc}"

    @mcp.tool()
    def list_scheduled_tasks() -> str:
        """List SENSEI's recurring scheduled tasks. Call when the user asks what
        is scheduled, or before cancelling one."""
        try:
            from sensei.scheduler import list_tasks

            tasks = list_tasks()
            if not tasks:
                return "Nothing is scheduled right now."
            parts = [f"{len(tasks)} scheduled task(s):"]
            for t in tasks:
                state = "active" if t.enabled else "finished"
                parts.append(
                    f"  • {t.id} — '{t.text}' {t.describe()} "
                    f"(next: {t.next_run or '—'}, {state})"
                )
            return "\n".join(parts)
        except Exception as exc:
            return f"Could not list scheduled tasks: {exc}"

    @mcp.tool()
    def cancel_scheduled_task(task_id: str) -> str:
        """Cancel a scheduled task by its id.

        Parameters:
            task_id: The short id from list_scheduled_tasks().

        Confirm with the user before cancelling anything they didn't just ask
        about.
        """
        try:
            from sensei.scheduler import remove_task

            if remove_task(task_id):
                return f"Scheduled task {task_id} cancelled."
            return f"No scheduled task with id '{task_id}'."
        except Exception as exc:
            return f"Could not cancel that task: {exc}"

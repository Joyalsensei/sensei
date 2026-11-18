"""The scheduler: cron arithmetic and the task store.

The cron parser is hand-rolled (stdlib only), so the arithmetic deserves more
scrutiny than a library call would. The store is where a bug is quiet rather
than loud: a task that never fires, or one that fires in a burst to "catch up"
after the laptop slept.

Every test uses a temporary schedule file; the real one is never touched.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sensei import scheduler  # noqa: E402

# Wednesday, 18 November 2026, 10:00 — the project's "now".
WED = datetime(2026, 11, 18, 10, 0)


class CronArithmeticTests(unittest.TestCase):
    def test_every_minute_starts_at_the_next_minute(self) -> None:
        self.assertEqual(
            scheduler.next_cron_time("* * * * *", WED),
            datetime(2026, 11, 18, 10, 1),
        )

    def test_a_daily_time_already_passed_rolls_to_tomorrow(self) -> None:
        self.assertEqual(
            scheduler.next_cron_time("0 8 * * *", WED),
            datetime(2026, 11, 19, 8, 0),
        )

    def test_a_daily_time_still_ahead_fires_today(self) -> None:
        self.assertEqual(
            scheduler.next_cron_time("0 18 * * *", WED),
            datetime(2026, 11, 18, 18, 0),
        )

    def test_quarter_hour_steps(self) -> None:
        self.assertEqual(
            scheduler.next_cron_time("*/15 * * * *", datetime(2026, 11, 18, 10, 7)),
            datetime(2026, 11, 18, 10, 15),
        )

    def test_weekdays_skip_the_weekend(self) -> None:
        # Friday 09:00 is past Friday's 08:00, so the next hit is Monday.
        self.assertEqual(
            scheduler.next_cron_time("0 8 * * 1-5", datetime(2026, 11, 20, 9, 0)),
            datetime(2026, 11, 23, 8, 0),
        )

    def test_sunday_can_be_written_as_seven(self) -> None:
        self.assertEqual(
            scheduler.next_cron_time("0 9 * * 7", WED),
            datetime(2026, 11, 22, 9, 0),
        )

    def test_a_yearly_date_rolls_into_the_next_year(self) -> None:
        self.assertEqual(
            scheduler.next_cron_time("0 0 1 1 *", WED),
            datetime(2027, 1, 1, 0, 0),
        )

    def test_when_both_day_fields_are_restricted_either_may_match(self) -> None:
        # "the 25th of any month, or any Friday" — cron's OR rule.
        self.assertEqual(
            scheduler.next_cron_time("0 9 25 * 5", WED),
            datetime(2026, 11, 20, 9, 0),
        )

    def test_a_restricted_month_still_applies_to_the_weekday_match(self) -> None:
        # "the 25th of December, or a Friday in December" — the first Friday in
        # December, not the one later this week.
        self.assertEqual(
            scheduler.next_cron_time("0 9 25 12 5", WED),
            datetime(2026, 12, 4, 9, 0),
        )

    def test_comma_lists(self) -> None:
        self.assertEqual(
            scheduler.next_cron_time("0 8,20 * * *", WED),
            datetime(2026, 11, 18, 20, 0),
        )

    def test_an_impossible_expression_is_none_not_a_hang(self) -> None:
        for expr in (
            "60 * * * *",       # minute out of range
            "0 24 * * *",       # hour out of range
            "0 0 32 * *",       # no such day
            "*/0 * * * *",      # zero step
            "5-1 * * * *",      # inverted range
            "not a cron",
            "0 8 * *",          # four fields
            "0 8 * * * *",      # six fields
        ):
            self.assertIsNone(scheduler.next_cron_time(expr, WED), expr)

    def test_parse_errors_name_the_problem(self) -> None:
        with self.assertRaises(scheduler.CronError):
            scheduler._parse_cron("0 0 * *")
        with self.assertRaises(scheduler.CronError):
            scheduler._parse_cron_field("*/0", 0, 59, "minute")
        with self.assertRaises(scheduler.CronError):
            scheduler._parse_cron_field("9-3", 0, 59, "minute")
        with self.assertRaises(scheduler.CronError):
            scheduler._parse_cron_field("", 0, 59, "minute")
        with self.assertRaises(scheduler.CronError):
            scheduler._parse_cron_field("abc", 0, 59, "minute")


class TaskStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._saved = (scheduler._STORE_DIR, scheduler._STORE_PATH)
        scheduler._STORE_DIR = Path(self._tmp.name)
        scheduler._STORE_PATH = Path(self._tmp.name) / "schedules.json"

    def tearDown(self) -> None:
        scheduler._STORE_DIR, scheduler._STORE_PATH = self._saved

    # ── validation ──────────────────────────────────────────────────────────

    def test_a_task_needs_text(self) -> None:
        with self.assertRaises(ValueError):
            scheduler.add_task("   ", "interval", "60", now=WED)

    def test_an_unknown_schedule_type_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            scheduler.add_task("Brief me", "weekly", "monday", now=WED)

    def test_a_bad_once_value_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            scheduler.add_task("Call bank", "once", "tomorrow", now=WED)

    def test_a_zero_interval_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            scheduler.add_task("Check markets", "interval", "0", now=WED)

    def test_a_bad_cron_expression_is_refused_at_creation(self) -> None:
        with self.assertRaises(ValueError):
            scheduler.add_task("Brief me", "cron", "61 * * * *", now=WED)

    # ── interval ────────────────────────────────────────────────────────────

    def test_an_interval_task_becomes_due_and_then_reschedules(self) -> None:
        task = scheduler.add_task("Check the markets", "interval", "60", now=WED)
        self.assertEqual(task.next_run, "2026-11-18T10:01:00")
        self.assertEqual(scheduler.get_due_tasks(now=WED), [])

        due = scheduler.get_due_tasks(now=datetime(2026, 11, 18, 10, 1, 30))
        self.assertEqual([t.id for t in due], [task.id])

        self.assertTrue(scheduler.mark_run(task.id, now=datetime(2026, 11, 18, 10, 1, 30)))
        rescheduled = scheduler.list_tasks()[0]
        self.assertEqual(rescheduled.next_run, "2026-11-18T10:02:30")

    def test_a_missed_interval_does_not_fire_a_burst(self) -> None:
        # Laptop asleep for an hour: one run now, then the next one a full
        # interval later — not a queue of catch-up runs.
        task = scheduler.add_task("Ping", "interval", "60", now=WED)
        scheduler.mark_run(task.id, now=datetime(2026, 11, 18, 11, 0))
        self.assertEqual(
            scheduler.list_tasks()[0].next_run, "2026-11-18T11:01:00"
        )

    # ── once ────────────────────────────────────────────────────────────────

    def test_a_once_task_fires_once_and_is_disabled(self) -> None:
        task = scheduler.add_task("Call bank", "once", "2026-11-18T09:00:00", now=WED)
        self.assertEqual(task.next_run, "2026-11-18T09:00:00")
        self.assertIn(task.id, [t.id for t in scheduler.get_due_tasks(now=WED)])

        self.assertTrue(scheduler.mark_run(task.id, now=WED))
        stored = scheduler.list_tasks()[0]
        self.assertFalse(stored.enabled)
        self.assertIsNone(stored.next_run)
        self.assertEqual(scheduler.list_tasks(include_disabled=False), [])

    # ── cron ────────────────────────────────────────────────────────────────

    def test_a_cron_task_gets_its_next_run_at_creation(self) -> None:
        task = scheduler.add_task("Brief me", "cron", "0 8 * * *", now=WED)
        self.assertEqual(task.next_run, "2026-11-19T08:00:00")

        scheduler.mark_run(task.id, now=datetime(2026, 11, 19, 8, 0))
        self.assertEqual(scheduler.list_tasks()[0].next_run, "2026-11-20T08:00:00")

    def test_disabled_tasks_are_never_due(self) -> None:
        task = scheduler.add_task("Ping", "interval", "1", now=WED)
        raw = task.to_dict()
        raw["enabled"] = False
        scheduler._save_all([raw])
        self.assertEqual(scheduler.get_due_tasks(now=datetime(2026, 11, 18, 12, 0)), [])

    # ── housekeeping ────────────────────────────────────────────────────────

    def test_removing_by_id(self) -> None:
        task = scheduler.add_task("Ping", "interval", "60", now=WED)
        self.assertTrue(scheduler.remove_task(task.id))
        self.assertFalse(scheduler.remove_task(task.id))
        self.assertFalse(scheduler.remove_task("nope"))
        self.assertEqual(scheduler.list_tasks(), [])

    def test_clearing_everything_reports_the_count(self) -> None:
        scheduler.add_task("One", "interval", "60", now=WED)
        scheduler.add_task("Two", "interval", "120", now=WED)
        self.assertEqual(scheduler.clear_all_tasks(), 2)
        self.assertEqual(scheduler.clear_all_tasks(), 0)

    def test_a_task_survives_a_dict_round_trip(self) -> None:
        task = scheduler.add_task("Brief me", "cron", "0 8 * * *", now=WED)
        again = scheduler.Task.from_dict(task.to_dict())
        self.assertEqual(again.text, task.text)
        self.assertEqual(again.schedule_type, task.schedule_type)
        self.assertEqual(again.next_run, task.next_run)
        self.assertIn("cron", again.describe())

    def test_marking_an_unknown_task_is_false_not_an_exception(self) -> None:
        self.assertFalse(scheduler.mark_run("does-not-exist", now=WED))


if __name__ == "__main__":
    unittest.main()

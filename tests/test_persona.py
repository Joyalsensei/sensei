"""Personality is prompt text, so the tests are about the text holding still.

A tone rule that silently disappears in a refactor is invisible until a week of
conversations sounds wrong, so the rules that matter most — length matching,
reusing the user's words, no filler openers — are pinned here.
"""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sensei import persona  # noqa: E402


class BandTests(unittest.TestCase):
    def test_every_hour_has_a_band(self) -> None:
        names = {persona.band_for(hour) for hour in range(24)}
        self.assertEqual(
            names,
            {"late night", "early morning", "morning", "afternoon", "evening", "night"},
        )

    def test_band_boundaries(self) -> None:
        self.assertEqual(persona.band_for(4), "late night")
        self.assertEqual(persona.band_for(5), "early morning")
        self.assertEqual(persona.band_for(8), "early morning")
        self.assertEqual(persona.band_for(9), "morning")
        self.assertEqual(persona.band_for(11), "morning")
        self.assertEqual(persona.band_for(12), "afternoon")
        self.assertEqual(persona.band_for(16), "afternoon")
        self.assertEqual(persona.band_for(17), "evening")
        self.assertEqual(persona.band_for(21), "evening")
        self.assertEqual(persona.band_for(22), "night")
        self.assertEqual(persona.band_for(23), "night")

    def test_out_of_range_hour_falls_back_instead_of_crashing(self) -> None:
        self.assertEqual(persona.band_for(99), "morning")


class ClockLabelTests(unittest.TestCase):
    def test_midnight_is_twelve_am(self) -> None:
        self.assertEqual(persona.clock_label(datetime(2026, 11, 18, 0, 7)), "12:07 am")

    def test_noon_is_twelve_pm(self) -> None:
        self.assertEqual(persona.clock_label(datetime(2026, 11, 18, 12, 0)), "12:00 pm")

    def test_evening_is_not_military_time(self) -> None:
        # 19:30 spoken as "7:30 pm" — nobody says "nineteen thirty".
        self.assertEqual(persona.clock_label(datetime(2026, 11, 18, 19, 30)), "7:30 pm")


class PersonaBlockTests(unittest.TestCase):
    def setUp(self) -> None:
        self._saved = os.environ.get("SENSEI_PERSONA")
        os.environ.pop("SENSEI_PERSONA", None)

    def tearDown(self) -> None:
        if self._saved is None:
            os.environ.pop("SENSEI_PERSONA", None)
        else:
            os.environ["SENSEI_PERSONA"] = self._saved

    def test_late_night_asks_for_brevity(self) -> None:
        block = persona.persona_block(datetime(2026, 11, 18, 1, 15))
        self.assertIn("late night", block)
        self.assertIn("1:15 am", block)
        self.assertIn("One or two sentences", block)

    def test_evening_allows_warmth(self) -> None:
        block = persona.persona_block(datetime(2026, 11, 18, 20, 0))
        self.assertIn("evening", block)
        self.assertIn("Warmer is allowed", block)

    def test_the_rules_that_stop_chatbot_sounds_are_present(self) -> None:
        block = persona.persona_block(datetime(2026, 11, 18, 10, 0))
        self.assertIn("Match his length", block)
        self.assertIn("Use his words back", block)
        self.assertIn("Never open with filler", block)
        self.assertIn("Great question", block)

    def test_block_is_short_enough_to_ride_in_every_prompt(self) -> None:
        # A personality section that grows into an essay costs latency on
        # every single turn; 1,600 characters is already generous.
        self.assertLess(len(persona.persona_block()), 1_600)

    def test_switch_off_is_respected(self) -> None:
        os.environ["SENSEI_PERSONA"] = "off"
        self.assertFalse(persona.enabled())
        self.assertEqual(persona.persona_block(), "")

    def test_switch_accepts_the_usual_spellings(self) -> None:
        for value in ("0", "false", "no", "OFF", " off "):
            os.environ["SENSEI_PERSONA"] = value
            self.assertFalse(persona.enabled(), value)
        for value in ("", "on", "true", "1"):
            os.environ["SENSEI_PERSONA"] = value
            self.assertTrue(persona.enabled(), value)


if __name__ == "__main__":
    unittest.main()

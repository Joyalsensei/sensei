"""The orb's mapping from state to colour/label.

No window is opened here — the Tkinter import lives inside ``main()`` — so
these tests run headless. What they pin down is that every state the agent and
standby actually write has a colour, and that a stale or missing state file
reads as offline rather than showing the last thing she happened to be doing.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sensei import hud_state, orb_window  # noqa: E402


class ColorTests(unittest.TestCase):
    def test_every_runtime_state_has_a_colour(self) -> None:
        for state in ("idle", "listening", "thinking", "speaking", "error", "offline"):
            self.assertIn(state, orb_window.STATE_COLORS)

    def test_standby_modes_have_a_colour(self) -> None:
        for state in ("ambient", "quiet", "initializing"):
            self.assertIn(state, orb_window.STATE_COLORS)

    def test_unknown_state_is_offline_grey_not_a_crash(self) -> None:
        self.assertEqual(orb_window.color_for("polishing"), orb_window.STATE_COLORS["offline"])
        self.assertEqual(orb_window.label_for("polishing"), "offline")
        self.assertEqual(orb_window.color_for(""), orb_window.STATE_COLORS["offline"])

    def test_state_names_are_case_and_space_tolerant(self) -> None:
        self.assertEqual(orb_window.color_for(" Listening "), orb_window.STATE_COLORS["listening"])

    def test_listening_and_speaking_are_visibly_different(self) -> None:
        self.assertNotEqual(
            orb_window.color_for("listening"), orb_window.color_for("speaking")
        )


class CurrentStateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._saved_dir = hud_state._STORE_DIR
        self._saved_file = hud_state._STATE_FILE
        hud_state._STORE_DIR = Path(self._tmp.name)
        hud_state._STATE_FILE = Path(self._tmp.name) / "sensei_hud_state.json"

    def tearDown(self) -> None:
        hud_state._STORE_DIR = self._saved_dir
        hud_state._STATE_FILE = self._saved_file

    def test_no_file_means_offline(self) -> None:
        self.assertEqual(orb_window.current_state(), "offline")

    def test_a_fresh_state_is_reported(self) -> None:
        hud_state.write_state("listening")
        self.assertEqual(orb_window.current_state(), "listening")

    def test_a_stale_state_reads_as_offline(self) -> None:
        # A crash leaves "speaking" on disk. An orb glowing violet all night
        # would be a lie; grey is the honest answer.
        hud_state.write_state("speaking")
        self.assertEqual(
            orb_window.current_state(now=hud_state.read_state()["ts"] + 10_000),
            "offline",
        )


if __name__ == "__main__":
    unittest.main()

"""The relay catalogue: what the phone is allowed to ask the laptop to do.

These tests are deliberately side-effect free — they never call a tool that
touches the desktop, the browser or the network. What they pin down is the
contract the phone depends on: a stable, described, unique catalogue, and clean
refusals for a bad tool name or a missing argument.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sensei import phone_tools  # noqa: E402


class CatalogueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalogue = phone_tools.catalog()
        cls.by_name = {item["name"]: item for item in cls.catalogue}

    def test_catalogue_is_substantial(self) -> None:
        # The phone's whole "same as the laptop" promise rests on this being
        # the real tool set, not a stub that silently imports nothing.
        self.assertGreater(len(self.catalogue), 40, "the catalogue lost most of its tools")

    def test_every_entry_can_be_chosen_from(self) -> None:
        for item in self.catalogue:
            with self.subTest(tool=item["name"]):
                self.assertTrue(item["name"].strip())
                self.assertTrue(item["description"].strip(), "no description to choose by")
                self.assertEqual(item["parameters"].get("type"), "OBJECT")
                self.assertIsInstance(item["parameters"].get("properties", {}), dict)

    def test_names_are_unique(self) -> None:
        names = [item["name"] for item in self.catalogue]
        duplicates = {name for name in names if names.count(name) > 1}
        self.assertEqual(duplicates, set(), "two tools share a name, so one is unreachable")

    def test_unknown_tool_is_refused(self) -> None:
        with self.assertRaises(phone_tools.UnknownTool):
            phone_tools.run("definitely_not_a_tool", {})

    def test_missing_argument_is_a_clean_refusal(self) -> None:
        # Pick a real tool that needs an argument, and one the legacy ACTIONS map
        # doesn't own (those have their own validation).
        victim = next(
            (
                item
                for item in self.catalogue
                if item["parameters"].get("required")
                and item["name"] not in phone_tools.ACTIONS
            ),
            None,
        )
        self.assertIsNotNone(victim, "no tool with a required argument to test with")
        with self.assertRaises(phone_tools.ToolError) as raised:
            phone_tools.run(victim["name"], {})
        self.assertIn(victim["name"], str(raised.exception))


if __name__ == "__main__":
    unittest.main()

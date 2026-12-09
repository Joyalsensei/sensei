"""The docs' numbers must match the code that produces them.

Two drifts have already happened: every doc said "63 tools" after
``forget_memory`` made it 64, and the android README's diagram said 26 phone
tools while its own text said 30. Both were found by a manual grep, weeks late.
These checks run with the suite now, so the next drift fails in CI instead.

Deliberately narrow. It pins the laptop catalogue size (from
``phone_tools.catalog()``) and the Android build number (from
``app/build.gradle.kts``). The phone's own tool count lives in Kotlin constants
and is not checked here — a wrong number there needs a Kotlin-side test, not a
guess made from Python.

The audit and ``SESSION_NOTES.md`` are excluded on purpose: they are dated
snapshots, so quoting 63 tools or 0.30.0 is part of what they *are*.
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from sensei import phone_tools  # noqa: E402

# Docs that describe what SENSEI is *now*.
CURRENT_DOCS = (
    "README.md",
    "STATUS.md",
    "SENSEI_Master_Document.md",
    "FUTURE_PLANS.md",
    "android/README.md",
    "docs/ARCHITECTURE.md",
    "docs/DEMO_SCRIPT.md",
)
# Of those, the ones that state how many tools the laptop has.
TOOL_COUNT_DOCS = (
    "README.md",
    "STATUS.md",
    "SENSEI_Master_Document.md",
    "docs/ARCHITECTURE.md",
    "docs/DEMO_SCRIPT.md",
)

# "64 tools" and "64 laptop tools", but not "30 phone tools" or "30 native tools".
TOOL_CLAIM = re.compile(
    r"(?<!phone )(?<!native )(?<!relay )\b(\d+)\s+(?:laptop\s+)?tools\b", re.I
)
# A version, but not the tail of an address like 127.0.0.1 or 0.0.0.0.
VERSION = re.compile(r"(?<![\d.])v?(0\.\d+\.\d+)(?![\d.])")


def _text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def _android_version() -> str:
    match = re.search(r'versionName\s*=\s*"([\d.]+)"', _text("android/app/build.gradle.kts"))
    assert match is not None, "versionName is gone from app/build.gradle.kts"
    return match.group(1)


def _android_version_code() -> str:
    match = re.search(r"versionCode\s*=\s*(\d+)", _text("android/app/build.gradle.kts"))
    assert match is not None, "versionCode is gone from app/build.gradle.kts"
    return match.group(1)


def _as_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


class DocCheckTests(unittest.TestCase):
    def test_every_documented_tool_count_is_the_catalogue_size(self) -> None:
        catalogue = len(phone_tools.catalog())
        for name in TOOL_COUNT_DOCS:
            for match in TOOL_CLAIM.finditer(_text(name)):
                with self.subTest(doc=name, claim=match.group(0)):
                    self.assertEqual(
                        int(match.group(1)),
                        catalogue,
                        f"{name} says {match.group(0)}, the catalogue has {catalogue}",
                    )

    def test_the_docs_still_state_the_tool_count_at_all(self) -> None:
        # Otherwise the check above passes by finding nothing.
        for name in TOOL_COUNT_DOCS:
            with self.subTest(doc=name):
                self.assertIsNotNone(
                    TOOL_CLAIM.search(_text(name)), f"the tool count vanished from {name}"
                )

    def test_no_doc_is_behind_the_built_phone_version(self) -> None:
        built = _android_version()
        stated = [
            match.group(1)
            for name in CURRENT_DOCS
            for match in VERSION.finditer(_text(name))
        ]
        self.assertTrue(stated, "no doc states a phone version")
        newest = max(stated, key=_as_tuple)
        self.assertEqual(
            newest,
            built,
            f"the docs' newest phone version is {newest}, the build is {built} "
            "— update the docs (or the build) in the same change",
        )

    def test_the_android_readme_names_the_current_build(self) -> None:
        readme = _text("android/README.md")

        self.assertIn(f"Current build: **{_android_version()}**", readme)
        self.assertIn(f"`versionCode` {_android_version_code()}", readme)


if __name__ == "__main__":
    unittest.main()

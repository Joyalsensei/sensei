"""Pairing: a six-digit code that stands in for the phone token.

Stdlib ``unittest`` on purpose — this project has no pytest, so the suite has to
run on what is already installed:

    .venv/Scripts/python.exe -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sensei import pairing  # noqa: E402

TOKEN = "test-token-32-characters-long-abc"


class PairingTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._dir = Path(self._tmp.name)
        self._saved = {
            "file": pairing._CODE_FILE,
            "dir": pairing._STORE_DIR,
            "env": os.environ.get(pairing.TOKEN_ENV),
            "loaded": pairing._ENV_LOADED,
        }
        pairing._STORE_DIR = self._dir
        pairing._CODE_FILE = self._dir / "phone_pair.json"
        # Never read the project's real .env during a test.
        pairing._ENV_LOADED = True
        os.environ[pairing.TOKEN_ENV] = TOKEN

    def tearDown(self) -> None:
        pairing._CODE_FILE = self._saved["file"]
        pairing._STORE_DIR = self._saved["dir"]
        pairing._ENV_LOADED = self._saved["loaded"]
        if self._saved["env"] is None:
            os.environ.pop(pairing.TOKEN_ENV, None)
        else:
            os.environ[pairing.TOKEN_ENV] = self._saved["env"]
        self._tmp.cleanup()

    def _write(self, code: str, expires_in: float) -> None:
        pairing._CODE_FILE.write_text(
            json.dumps({"code": code, "expires_at": time.time() + expires_in, "attempts": 0}),
            encoding="utf-8",
        )

    # ── the surface has to be open first ────────────────────────────────────

    def test_issue_refuses_without_a_token(self) -> None:
        os.environ.pop(pairing.TOKEN_ENV, None)
        with self.assertRaises(pairing.PairError) as raised:
            pairing.issue()
        self.assertIn(pairing.TOKEN_ENV, str(raised.exception))

    def test_redeem_refuses_without_a_token(self) -> None:
        self._write("123456", 60)
        os.environ.pop(pairing.TOKEN_ENV, None)
        with self.assertRaises(pairing.PairError):
            pairing.redeem("123456")

    # ── the happy path ──────────────────────────────────────────────────────

    def test_issue_then_redeem_returns_the_token(self) -> None:
        code = pairing.issue()
        self.assertRegex(code, r"^\d{6}$")
        self.assertEqual(pairing.redeem(code), TOKEN)

    def test_code_works_once(self) -> None:
        code = pairing.issue()
        self.assertEqual(pairing.redeem(code), TOKEN)
        with self.assertRaises(pairing.PairError) as raised:
            pairing.redeem(code)
        self.assertIn("No pairing code", str(raised.exception))

    def test_code_is_six_digits_and_changes(self) -> None:
        codes = {pairing.issue() for _ in range(5)}
        self.assertTrue(all(len(code) == 6 and code.isdigit() for code in codes))
        # Not a hard guarantee for a 10^6 space, but five identical draws in a
        # row would mean the generator is broken, not unlucky.
        self.assertGreater(len(codes), 1)

    def test_spaces_and_letters_are_ignored(self) -> None:
        code = pairing.issue()
        spaced = f" {code[:3]} {code[3:]} "
        self.assertEqual(pairing.redeem(spaced), TOKEN)

    # ── the refusals that matter ────────────────────────────────────────────

    def test_expired_code_is_refused_and_discarded(self) -> None:
        self._write("123456", -1)
        with self.assertRaises(pairing.PairError) as raised:
            pairing.redeem("123456")
        self.assertIn("expired", str(raised.exception))
        self.assertFalse(pairing._CODE_FILE.exists())

    def test_no_code_waiting(self) -> None:
        with self.assertRaises(pairing.PairError) as raised:
            pairing.redeem("123456")
        self.assertIn("No pairing code", str(raised.exception))

    def test_five_wrong_codes_burn_the_code(self) -> None:
        code = pairing.issue()
        for attempt in range(1, pairing.MAX_ATTEMPTS + 1):
            with self.assertRaises(pairing.PairError) as raised:
                pairing.redeem("000000" if code != "000000" else "111111")
            self.assertIn(f"({attempt} of {pairing.MAX_ATTEMPTS})", str(raised.exception))
        # The real code no longer works: the file was deleted, not reset.
        with self.assertRaises(pairing.PairError) as raised:
            pairing.redeem(code)
        self.assertIn("Too many", str(raised.exception))

    # ── one code, one token ────────────────────────────────────────────────

    def test_two_simultaneous_right_codes_yield_exactly_one_token(self) -> None:
        # The old redeem read the file, compared, then unlinked: two requests
        # with the right code could both pass the compare. The claim makes the
        # loser see no code at all.
        code = pairing.issue()
        barrier = threading.Barrier(2)
        won: list[str] = []
        refused: list[pairing.PairError] = []
        guard = threading.Lock()

        def attempt() -> None:
            barrier.wait(timeout=5)
            try:
                token = pairing.redeem(code)
                with guard:
                    won.append(token)
            except pairing.PairError as exc:
                with guard:
                    refused.append(exc)

        threads = [threading.Thread(target=attempt) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

        self.assertEqual(won, [TOKEN], "the same code was redeemed twice")
        self.assertEqual(len(refused), 1)
        self.assertIn("No pairing code", str(refused[0]))

    def test_a_redemption_leaves_only_the_lock_behind(self) -> None:
        code = pairing.issue()

        pairing.redeem(code)

        leftovers = sorted(path.name for path in self._dir.iterdir())
        self.assertEqual(leftovers, [pairing._CODE_FILE.name + ".lock"])

    def test_a_wrong_guess_leaves_the_code_alive(self) -> None:
        self._write("123456", 60)

        with self.assertRaises(pairing.PairError):
            pairing.redeem("000000")

        self.assertTrue(pairing._CODE_FILE.exists(), "a wrong guess must not eat the code")
        self.assertEqual(pairing.redeem("123456"), TOKEN)

    def test_status_reports_a_waiting_code(self) -> None:
        self.assertFalse(pairing.status()["pairing_ready"])
        pairing.issue()
        state = pairing.status()
        self.assertTrue(state["surface_open"])
        self.assertTrue(state["pairing_ready"])
        self.assertGreater(state["expires_in_s"], 0)


if __name__ == "__main__":
    unittest.main()

"""The pairing endpoint itself: the one phone route that needs no token.

Everything under ``/phone`` requires ``x-sensei-token`` except this one, because
it is how the phone gets the token. That makes it the endpoint most worth a test:
a bug here is either a locked-out phone or an unauthenticated back door.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fastapi.testclient import TestClient  # noqa: E402

from sensei import dashboard, pairing  # noqa: E402

TOKEN = "endpoint-test-token-0123456789"


class PairEndpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._saved = {
            "file": pairing._CODE_FILE,
            "dir": pairing._STORE_DIR,
            "env": os.environ.get(pairing.TOKEN_ENV),
            "loaded": pairing._ENV_LOADED,
        }
        pairing._STORE_DIR = Path(self._tmp.name)
        pairing._CODE_FILE = pairing._STORE_DIR / "phone_pair.json"
        pairing._ENV_LOADED = True
        os.environ[pairing.TOKEN_ENV] = TOKEN
        self.client = TestClient(dashboard.app)

    def tearDown(self) -> None:
        pairing._CODE_FILE = self._saved["file"]
        pairing._STORE_DIR = self._saved["dir"]
        pairing._ENV_LOADED = self._saved["loaded"]
        if self._saved["env"] is None:
            os.environ.pop(pairing.TOKEN_ENV, None)
        else:
            os.environ[pairing.TOKEN_ENV] = self._saved["env"]
        self._tmp.cleanup()

    def test_correct_code_returns_the_token(self) -> None:
        code = pairing.issue()
        response = self.client.post("/phone/pair", json={"code": code})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["token"], TOKEN)

    def test_a_code_cannot_be_replayed(self) -> None:
        code = pairing.issue()
        self.assertEqual(self.client.post("/phone/pair", json={"code": code}).status_code, 200)
        self.assertEqual(self.client.post("/phone/pair", json={"code": code}).status_code, 401)

    def test_wrong_code_is_refused(self) -> None:
        real = pairing.issue()
        wrong = "000000" if real != "000000" else "111111"
        response = self.client.post("/phone/pair", json={"code": wrong})
        self.assertEqual(response.status_code, 401)
        self.assertIn("Wrong code", response.json()["detail"])

    def test_no_code_waiting_is_a_sentence_not_a_crash(self) -> None:
        response = self.client.post("/phone/pair", json={"code": "123456"})
        self.assertEqual(response.status_code, 401)
        self.assertIn("pair-code", response.json()["detail"])

    def test_malformed_body_is_a_400(self) -> None:
        response = self.client.post(
            "/phone/pair",
            content=b"this is not json",
            headers={"content-type": "application/json"},
        )
        self.assertEqual(response.status_code, 400)

    def test_the_rest_of_the_phone_surface_still_needs_the_token(self) -> None:
        # Pairing being open must not open anything else.
        self.assertEqual(self.client.get("/phone/health").status_code, 401)


if __name__ == "__main__":
    unittest.main()

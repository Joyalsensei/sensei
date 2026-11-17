"""The relay: the phone names a laptop tool, the laptop runs it.

Only the refusal paths are exercised here — a test must never open a browser,
take a screenshot or touch the user's clipboard. What these pin down is that an
unknown name and a missing argument come back as sentences the phone can show,
and that the catalogue endpoint still describes the real tool set.
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fastapi.testclient import TestClient  # noqa: E402

from sensei import dashboard  # noqa: E402

TOKEN = "relay-test-token-0123456789"
HEADERS = {"x-sensei-token": TOKEN}


class RelayTests(unittest.TestCase):
    def setUp(self) -> None:
        self._saved = os.environ.get("SENSEI_PHONE_TOKEN")
        os.environ["SENSEI_PHONE_TOKEN"] = TOKEN
        self.client = TestClient(dashboard.app)

    def tearDown(self) -> None:
        if self._saved is None:
            os.environ.pop("SENSEI_PHONE_TOKEN", None)
        else:
            os.environ["SENSEI_PHONE_TOKEN"] = self._saved

    def test_catalogue_requires_the_token(self) -> None:
        self.assertEqual(self.client.get("/phone/tools").status_code, 401)

    def test_catalogue_describes_the_real_tools(self) -> None:
        response = self.client.get("/phone/tools", headers=HEADERS)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertGreater(body["count"], 40)
        names = [tool["name"] for tool in body["tools"]]
        self.assertEqual(len(names), len(set(names)), "duplicate names make a tool unreachable")

    def test_unknown_tool_is_a_404_with_a_sentence(self) -> None:
        response = self.client.post(
            "/phone/tool",
            json={"tool": "definitely_not_a_tool", "args": {}},
            headers=HEADERS,
        )
        self.assertEqual(response.status_code, 404)
        self.assertIn("definitely_not_a_tool", response.json()["detail"])

    def test_missing_tool_name_is_a_422(self) -> None:
        response = self.client.post("/phone/tool", json={"args": {}}, headers=HEADERS)
        self.assertEqual(response.status_code, 422)

    def test_missing_argument_is_refused_before_anything_runs(self) -> None:
        catalogue = self.client.get("/phone/tools", headers=HEADERS).json()["tools"]
        victim = next(
            (tool for tool in catalogue if tool["parameters"].get("required")),
            None,
        )
        self.assertIsNotNone(victim, "no tool with a required argument to test with")
        response = self.client.post(
            "/phone/tool",
            json={"tool": victim["name"], "args": {}},
            headers=HEADERS,
        )
        # 422 = the argument check fired; 400/500 would mean it tried to run.
        self.assertEqual(response.status_code, 422)
        self.assertIn(victim["name"], response.json()["detail"])

    def test_relay_requires_the_token(self) -> None:
        response = self.client.post("/phone/tool", json={"tool": "get_local_time", "args": {}})
        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()

"""The HUD's data and control routes: this machine only, or the phone token.

Setting ``SENSEI_PHONE_TOKEN`` binds the dashboard to ``0.0.0.0`` — that is how
the phone reaches it — and "it is only on my machine" stops being true at
exactly that moment. These tests pin the rule on every route that shows or
steers SENSEI, and prove that a refused command never reaches the agent at all,
rather than being rejected after it ran.

The two access cases are simulated the same way the memory-review tests do it:
``TestClient(app, client=(host, port))`` makes the request look like it came
from the tailnet or from loopback.
"""

from __future__ import annotations

import asyncio
import os
from concurrent.futures import CancelledError as FutureCancelledError
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

from sensei import dashboard, memory_store  # noqa: E402

TOKEN = "hud-auth-token-0123456789abcdef"
LOCAL = ("127.0.0.1", 5000)
REMOTE = ("100.64.0.9", 5000)

# Every route that shows or steers SENSEI, minus the memory writes (covered in
# test_memory_api.py) and the WebSocket (its own test below).
READ_ROUTES = ("/api/state", "/api/memory", "/api/traces", "/api/pipeline")


class HudAuthTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._saved_paths = (memory_store._STORE_DIR, memory_store._DB_PATH)
        self._saved_dashboard_db = dashboard._DB_PATH
        memory_store._STORE_DIR = Path(self._tmp.name)
        memory_store._DB_PATH = Path(self._tmp.name) / "memory.db"
        dashboard._DB_PATH = memory_store._DB_PATH
        self._saved_token = os.environ.get("SENSEI_PHONE_TOKEN")
        os.environ.pop("SENSEI_PHONE_TOKEN", None)
        # _phone_token() reads .env (override=True) the first time it is called;
        # that would hand these tests the laptop's real token instead of TOKEN.
        self._saved_env_loaded = dashboard._ENV_LOADED
        dashboard._ENV_LOADED = True
        self.local = TestClient(dashboard.app, client=LOCAL)
        self.remote = TestClient(dashboard.app, client=REMOTE)
        # Calendar reads go to the network; the rule under test doesn't need it.
        self._agenda_patch = mock.patch.object(dashboard, "_agenda", return_value=[])
        self._agenda_patch.start()

    def tearDown(self) -> None:
        self._agenda_patch.stop()
        dashboard._ENV_LOADED = self._saved_env_loaded
        memory_store._STORE_DIR, memory_store._DB_PATH = self._saved_paths
        dashboard._DB_PATH = self._saved_dashboard_db
        if self._saved_token is None:
            os.environ.pop("SENSEI_PHONE_TOKEN", None)
        else:
            os.environ["SENSEI_PHONE_TOKEN"] = self._saved_token
        self._tmp.cleanup()

    def _with_token(self) -> None:
        os.environ["SENSEI_PHONE_TOKEN"] = TOKEN

    def _first_frame(self, client: TestClient, url: str) -> dict:
        """The socket's first frame, then hang up.

        Starlette's TestClient cancels the endpoint task as soon as the session
        closes, so a healthy long-lived socket leaves ``ContextManager.__exit__``
        raising ``CancelledError`` from the harness, not from the app. From
        Python 3.13 that is ``concurrent.futures.CancelledError``, which is no
        longer the same class as ``asyncio.CancelledError``. The frame is what
        these tests are about, so both are dropped.
        """
        session = client.websocket_connect(url)
        session.__enter__()
        try:
            return session.receive_json()
        finally:
            try:
                session.__exit__(None, None, None)
            except (asyncio.CancelledError, FutureCancelledError):
                pass

    # ── reads ─────────────────────────────────────────────────────────────

    def test_every_read_route_answers_this_machine(self) -> None:
        for route in READ_ROUTES:
            with self.subTest(route=route):
                self.assertEqual(self.local.get(route).status_code, 200)

    def test_every_read_route_refuses_the_tailnet(self) -> None:
        self._with_token()
        for route in READ_ROUTES:
            with self.subTest(route=route):
                self.assertEqual(self.remote.get(route).status_code, 403)

    def test_a_read_is_refused_even_when_no_token_is_configured(self) -> None:
        # Unset token must close the surface, never open it.
        self.assertEqual(self.remote.get("/api/state").status_code, 403)

    def test_the_tailnet_may_read_with_the_phone_token(self) -> None:
        self._with_token()
        for route in READ_ROUTES:
            with self.subTest(route=route):
                response = self.remote.get(route, headers={"x-sensei-token": TOKEN})
                self.assertEqual(response.status_code, 200)

    def test_a_wrong_token_is_refused_and_changes_nothing(self) -> None:
        self._with_token()
        memory_store.add_fact("User lives in Kollam")

        response = self.remote.get("/api/memory", headers={"x-sensei-token": TOKEN[:-1]})

        self.assertEqual(response.status_code, 403)
        self.assertNotIn("Kollam", response.text, "a refusal must not carry the data")

    def test_a_token_that_is_a_prefix_of_the_real_one_is_refused(self) -> None:
        self._with_token()

        response = self.remote.get("/api/state", headers={"x-sensei-token": TOKEN[:12]})

        self.assertEqual(response.status_code, 403)

    # ── control ───────────────────────────────────────────────────────────

    def test_a_command_from_the_tailnet_never_reaches_the_agent(self) -> None:
        self._with_token()
        calls: list[tuple[str, dict]] = []

        with mock.patch.object(
            dashboard.hud_state,
            "execute_command",
            side_effect=lambda action, payload: calls.append((action, payload)) or {"ok": True},
        ):
            response = self.remote.post("/api/command", json={"action": "end_session"})

        self.assertEqual(response.status_code, 403)
        self.assertEqual(calls, [], "the handler ran before the request was authorised")

    def test_a_command_from_this_machine_still_reaches_the_agent(self) -> None:
        calls: list[tuple[str, dict]] = []

        with mock.patch.object(
            dashboard.hud_state,
            "execute_command",
            side_effect=lambda action, payload: calls.append((action, payload)) or {"ok": True},
        ):
            response = self.local.post("/api/command", json={"action": "status"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(calls, [("status", {})])

    # ── the streaming side door ───────────────────────────────────────────

    def test_the_websocket_answers_this_machine(self) -> None:
        self.assertEqual(self._first_frame(self.local, "/ws")["type"], "snapshot")

    def test_the_websocket_refuses_the_tailnet_before_any_snapshot(self) -> None:
        self._with_token()
        with self.assertRaises(WebSocketDisconnect) as refused:
            with self.remote.websocket_connect("/ws"):
                pass  # a refused handshake must not yield a frame
        self.assertEqual(refused.exception.code, 1008)

    def test_the_websocket_accepts_the_token_in_the_query_string(self) -> None:
        # A browser cannot put headers on a WS handshake, so ?token= is allowed.
        self._with_token()
        frame = self._first_frame(self.remote, f"/ws?token={TOKEN}")

        self.assertEqual(frame["type"], "snapshot")

    def test_a_wrong_query_token_does_not_open_the_socket(self) -> None:
        self._with_token()
        with self.assertRaises(WebSocketDisconnect):
            with self.remote.websocket_connect("/ws?token=nope"):
                pass

    # ── the phone surface keeps its own behaviour ─────────────────────────

    def test_the_phone_surface_still_accepts_the_token(self) -> None:
        self._with_token()

        response = self.remote.get("/phone/health", headers={"x-sensei-token": TOKEN})

        self.assertEqual(response.status_code, 200)

    def test_a_bad_phone_token_no_longer_prints_token_lengths(self) -> None:
        # The length hint was a debug aid and a free oracle; it is gone.
        self._with_token()

        response = self.remote.get("/phone/health", headers={"x-sensei-token": "short"})

        self.assertEqual(response.status_code, 401)
        detail = response.json()["detail"]
        self.assertNotIn("characters", detail)
        self.assertNotIn(str(len(TOKEN)), detail)


if __name__ == "__main__":
    unittest.main()

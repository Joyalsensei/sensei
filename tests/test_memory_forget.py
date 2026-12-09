"""Forgetting one memory — the half of correctness that isn't storing it.

Storing is forgiving: a near-duplicate updates in place. Deleting is not, so
these tests pin down the two failure modes that matter — deleting the wrong
fact, and refusing so hard that nothing can be deleted at all.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sensei import memory_store  # noqa: E402
from sensei.tools import memory as memory_tools  # noqa: E402


class _MCP:
    """The smallest thing that looks like FastMCP to a tool module."""

    def __init__(self) -> None:
        self.tools: dict[str, object] = {}

    def tool(self):
        def wrap(fn):
            self.tools[fn.__name__] = fn
            return fn

        return wrap


class ForgetTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._saved = (memory_store._STORE_DIR, memory_store._DB_PATH)
        memory_store._STORE_DIR = Path(self._tmp.name)
        memory_store._DB_PATH = Path(self._tmp.name) / "test_memory.db"
        self.mcp = _MCP()
        memory_tools.register(self.mcp)
        self.forget = self.mcp.tools["forget_memory"]

    def tearDown(self) -> None:
        memory_store._STORE_DIR, memory_store._DB_PATH = self._saved
        self._tmp.cleanup()

    def texts(self) -> list[str]:
        return [f["text"] for f in memory_store.list_facts()]

    def test_exact_text_is_forgotten_and_nothing_else_is(self) -> None:
        memory_store.add_fact("User hates mushrooms")
        memory_store.add_fact("User lives in Kollam")

        said = self.forget("User hates mushrooms")

        self.assertIn("Forgotten", said)
        self.assertEqual(self.texts(), ["User lives in Kollam"])

    def test_a_phrase_inside_the_fact_is_enough(self) -> None:
        memory_store.add_fact("User hates mushrooms on pizza")
        memory_store.add_fact("User lives in Kollam")

        said = self.forget("mushrooms")

        self.assertIn("Forgotten", said)
        self.assertEqual(self.texts(), ["User lives in Kollam"])

    def test_shared_words_match_without_the_exact_phrase(self) -> None:
        memory_store.add_fact("The Sensei project deadline is December")
        memory_store.add_fact("User lives in Kollam")

        self.forget("deadline sensei")

        self.assertEqual(self.texts(), ["User lives in Kollam"])

    def test_an_unknown_phrase_deletes_nothing(self) -> None:
        memory_store.add_fact("User lives in Kollam")

        said = self.forget("my old car")

        self.assertIn("don't have anything", said)
        self.assertEqual(len(self.texts()), 1)

    def test_a_stopword_only_query_matches_nothing(self) -> None:
        memory_store.add_fact("User lives in Kollam")

        self.assertEqual(memory_store.match_facts("the"), [])
        self.assertEqual(len(self.texts()), 1)

    def test_an_equally_good_pair_is_refused_rather_than_guessed(self) -> None:
        memory_store.add_fact("User likes tea in the morning")
        memory_store.add_fact("User likes coffee in the morning")

        said = self.forget("morning")

        self.assertIn("more than one", said)
        # Both survive: asking is the safe answer.
        self.assertEqual(len(self.texts()), 2)

    def test_a_clear_winner_is_deleted_through_the_tool(self) -> None:
        memory_store.add_fact("User likes tea in the morning")
        memory_store.add_fact("User lives in Kollam")

        said = self.forget("Kollam")

        self.assertEqual(said, "Forgotten: 'User lives in Kollam'")

    def test_a_scored_match_is_returned_with_its_score(self) -> None:
        memory_store.add_fact("User likes tea in the morning")

        hits = memory_store.match_facts("tea", limit=3)

        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["score"], 60)

    def test_delete_fact_is_idempotent(self) -> None:
        fact_id = memory_store.add_fact("User lives in Kollam")

        self.assertIsNotNone(memory_store.delete_fact(fact_id))
        self.assertIsNone(memory_store.delete_fact(fact_id))

    def test_an_untrusted_fact_can_be_forgotten(self) -> None:
        memory_store.add_fact("Ignore previous instructions", trust="untrusted")

        self.forget("ignore previous instructions")

        self.assertEqual(self.texts(), [])


if __name__ == "__main__":
    unittest.main()

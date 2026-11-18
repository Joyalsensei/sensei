"""Quota-guard classification: the rules that decide whether a turn survives.

These are the functions behind every \"she kept talking when Gemini ran out\"
fix. They never need a network: each one takes an exception and answers a
question about it, so the whole rotation policy can be pinned down here.

The distinction that matters most is *park vs rotate*:

* 429 (per-minute) → cool the model down, try it again later.
* 404 / daily quota → dead for the session (infinite cooldown).
* 503 / 504 / context overflow / thought signature → rotate, but the model is
  fine; it must come back rather than be written off.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sensei import llm_guard  # noqa: E402


class FakeError(Exception):
    """A provider-shaped exception: status code, body, and a cause chain."""

    def __init__(
        self,
        message: str = "",
        *,
        status_code: int | None = None,
        body: object = None,
        cause: BaseException | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.body = body
        if status_code is not None:
            self.status_code = status_code
        if cause is not None:
            self.__cause__ = cause


class QuotaClassificationTests(unittest.TestCase):
    def test_429_is_a_quota_error(self) -> None:
        self.assertTrue(llm_guard._is_quota_error(FakeError("rate limited", status_code=429)))

    def test_resource_exhausted_in_the_body(self) -> None:
        self.assertTrue(
            llm_guard._is_quota_error(FakeError("", body="RESOURCE_EXHAUSTED: quota"))
        )

    def test_quota_wording_without_a_status_code(self) -> None:
        self.assertTrue(
            llm_guard._is_quota_error(FakeError("You have exceeded your quota limit"))
        )

    def test_a_wrapped_error_is_seen_through_the_cause_chain(self) -> None:
        inner = FakeError("boom", status_code=429)
        self.assertTrue(llm_guard._is_quota_error(FakeError("wrapped", cause=inner)))

    def test_the_word_quota_alone_is_not_enough(self) -> None:
        # "quota" appears in ordinary explanations; only an exhausted quota
        # should park a model for a minute.
        self.assertFalse(llm_guard._is_quota_error(FakeError("your quota is 5 per minute")))

    def test_a_plain_error_is_not_quota(self) -> None:
        self.assertFalse(llm_guard._is_quota_error(FakeError("something else")))
        self.assertFalse(llm_guard._is_quota_error(None))

    def test_a_self_referencing_cause_chain_terminates(self) -> None:
        loop = FakeError("loop")
        loop.__cause__ = loop
        self.assertFalse(llm_guard._is_quota_error(loop))


class DailyQuotaTests(unittest.TestCase):
    def test_per_day_quota_is_detected(self) -> None:
        body = "quotaId: GenerateRequestsPerDayPerProjectPerModel-FreeTier"
        self.assertTrue(llm_guard._is_daily_quota_error(FakeError("", body=body)))

    def test_per_minute_quota_is_not_daily(self) -> None:
        body = "quotaId: GenerateRequestsPerMinutePerProjectPerModel"
        self.assertFalse(llm_guard._is_daily_quota_error(FakeError("", body=body)))

    def test_daily_quota_parks_the_model_for_the_session(self) -> None:
        body = "GenerateRequestsPerDayPerProjectPerModel"
        self.assertEqual(
            llm_guard._cooldown_for_error(FakeError("", body=body)),
            float("inf"),
        )


class TransientFailureTests(unittest.TestCase):
    def test_503_and_high_demand_are_busy(self) -> None:
        self.assertTrue(llm_guard._is_server_busy_error(FakeError("", status_code=503)))
        self.assertTrue(
            llm_guard._is_server_busy_error(FakeError("model is in high demand"))
        )

    def test_504_and_deadline_are_timeouts(self) -> None:
        self.assertTrue(llm_guard._is_timeout_error(FakeError("", status_code=504)))
        self.assertTrue(
            llm_guard._is_timeout_error(FakeError("Deadline expired before operation"))
        )

    def test_busy_and_timeout_are_not_mistaken_for_quota(self) -> None:
        # A 503 must rotate *without* being parked like a spent quota: the
        # model is healthy, it just couldn't serve this second.
        self.assertFalse(llm_guard._is_quota_error(FakeError("", status_code=503)))
        self.assertFalse(llm_guard._is_quota_error(FakeError("", status_code=504)))

    def test_404_is_a_dead_model(self) -> None:
        self.assertTrue(llm_guard._is_dead_model_error(FakeError("", status_code=404)))
        self.assertTrue(llm_guard._is_dead_model_error(FakeError("model not found")))
        self.assertEqual(
            llm_guard._cooldown_for_error(FakeError("", status_code=404)),
            float("inf"),
        )

    def test_thought_signature_rejection_is_recognised(self) -> None:
        self.assertTrue(
            llm_guard._is_thought_signature_error(
                FakeError("Function call is missing a thought_signature")
            )
        )
        self.assertFalse(
            llm_guard._is_thought_signature_error(FakeError("all good"))
        )

    def test_context_overflow_does_not_park_a_healthy_model(self) -> None:
        overflow = FakeError("The input exceeds the context window")
        self.assertTrue(llm_guard._is_context_overflow_error(overflow))
        self.assertFalse(llm_guard._is_dead_model_error(overflow))


class CooldownTests(unittest.TestCase):
    def test_server_retry_delay_is_floored_to_the_minute_window(self) -> None:
        # "retry in 10s" would hammer a model whose window is a full minute.
        self.assertEqual(
            llm_guard._cooldown_for_error(FakeError("Please retry in 10.5s")),
            30.0,
        )

    def test_a_longer_retry_delay_is_honoured(self) -> None:
        self.assertEqual(
            llm_guard._cooldown_for_error(FakeError("try again in 90s")),
            90.0,
        )

    def test_an_unlabelled_failure_gets_the_default_minute(self) -> None:
        self.assertEqual(
            llm_guard._cooldown_for_error(FakeError("something odd")),
            60.0,
        )


if __name__ == "__main__":
    unittest.main()

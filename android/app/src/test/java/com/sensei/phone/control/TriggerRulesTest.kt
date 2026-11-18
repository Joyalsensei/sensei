package com.sensei.phone.control

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The caps that keep her from becoming a notification people mute.
 *
 * Each rule is a reason she stays quiet, so each test names the reason. The
 * interesting cases are the boundaries: the fourth hour, the second question,
 * the second ignore.
 */
class TriggerRulesTest {

    private val now = 1_700_000_000_000L

    private fun due(
        enabled: Boolean = true,
        ignored: Int = 0,
        firedToday: Int = 0,
        lastFiredAt: Long = 0L,
        quietHours: Boolean = false,
        at: Long = now,
    ): Boolean = TriggerRules.due(
        enabled = enabled,
        ignored = ignored,
        firedToday = firedToday,
        lastFiredAt = lastFiredAt,
        quietHours = quietHours,
        now = at,
    )

    @Test
    fun off_means_silent() {
        assertFalse(due(enabled = false))
    }

    @Test
    fun quiet_hours_mean_silent() {
        // 9 pm–8 am belongs to sleeping, not to being asked about goals.
        assertFalse(due(quietHours = true))
    }

    @Test
    fun an_ignored_question_still_allows_one_more() {
        assertTrue(due(ignored = TriggerRules.MAX_IGNORED - 1))
    }

    @Test
    fun two_ignored_in_a_row_stop_the_day() {
        assertFalse(due(ignored = TriggerRules.MAX_IGNORED))
        assertFalse(due(ignored = TriggerRules.MAX_IGNORED + 1))
    }

    @Test
    fun the_first_question_of_the_day_is_allowed() {
        assertTrue(due(firedToday = 0))
    }

    @Test
    fun one_question_already_asked_still_allows_a_second() {
        assertTrue(due(firedToday = 1, lastFiredAt = now - TriggerRules.MIN_GAP_MS))
    }

    @Test
    fun the_daily_cap_is_two() {
        assertFalse(due(firedToday = TriggerRules.MAX_PER_DAY))
    }

    @Test
    fun unlocking_again_too_soon_is_silent() {
        assertFalse(due(lastFiredAt = now - TriggerRules.MIN_GAP_MS + 1))
    }

    @Test
    fun exactly_four_hours_later_is_allowed() {
        assertTrue(due(firedToday = 1, lastFiredAt = now - TriggerRules.MIN_GAP_MS))
    }

    @Test
    fun the_first_question_ever_ignores_the_gap() {
        // lastFiredAt == 0 is "never", not "at the epoch": now - 0 would look
        // like a fifty-year gap, which is true but not what the field means.
        assertTrue(due(lastFiredAt = 0L))
    }

    @Test
    fun a_future_timestamp_from_a_clock_change_stays_silent() {
        // If the clock moves backwards, "last fired" can sit in the future.
        // Firing then would double-interrupt, so the safe answer is no.
        assertFalse(due(lastFiredAt = now + 1_000L))
    }

    @Test
    fun the_rules_read_like_the_intent() {
        // Guards against a refactor quietly loosening the caps.
        assertTrue(TriggerRules.MAX_PER_DAY == 2)
        assertTrue(TriggerRules.MAX_IGNORED == 2)
        assertTrue(TriggerRules.MIN_GAP_MS == 4 * 60 * 60 * 1000L)
    }
}

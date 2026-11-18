package com.sensei.phone.control

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * What she actually asks when the phone unlocks.
 *
 * The ordering is the feature: a meeting that just ended outranks a fact from
 * last week, because one is current and the other is a nudge. And when there is
 * nothing worth asking, there is no question — never a generic "how are you".
 */
class TriggerQuestionTest {

    @Test
    fun a_meeting_that_just_ended_is_the_question() {
        val asked = TriggerQuestion.from("Design review", "the report is due Friday")
        assertEquals("How did \"Design review\" go?", asked)
    }

    @Test
    fun the_meeting_wins_over_the_fact() {
        val asked = TriggerQuestion.from("Stand-up", "I take my coffee black")!!
        assertTrue(asked.contains("Stand-up"))
        assertTrue(!asked.contains("coffee"))
    }

    @Test
    fun a_fact_is_used_when_no_meeting_just_ended() {
        val asked = TriggerQuestion.from(null, "the report is due Friday")
        assertEquals("You told me: the report is due Friday How's that going?", asked)
    }

    @Test
    fun no_meeting_and_no_fact_means_silence() {
        assertNull(TriggerQuestion.from(null, null))
        assertNull(TriggerQuestion.from(null, "   "))
        assertNull(TriggerQuestion.from("   ", ""))
        assertNull(TriggerQuestion.from("", null))
    }

    @Test
    fun a_blank_meeting_falls_back_to_the_fact() {
        val asked = TriggerQuestion.from("  ", "I park on level two")
        assertEquals("You told me: I park on level two How's that going?", asked)
    }

    @Test
    fun long_titles_are_trimmed() {
        val long = "A meeting about " + "very ".repeat(80)
        val asked = TriggerQuestion.from(long, null)!!
        // The wrapper adds quotes and "How did ... go?"; the title itself must
        // not turn the notification into a paragraph.
        assertTrue(asked.length < TriggerQuestion.MAX_CHARS + 40)
    }

    @Test
    fun surrounding_whitespace_is_cleaned() {
        val asked = TriggerQuestion.from("  Design review  ", null)
        assertEquals("How did \"Design review\" go?", asked)
    }

    @Test
    fun both_share_one_length_budget() {
        val asked = TriggerQuestion.from(null, "x".repeat(500))!!
        assertTrue(asked.length <= TriggerQuestion.MAX_CHARS + 40)
    }
}

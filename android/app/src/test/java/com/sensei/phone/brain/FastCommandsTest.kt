package com.sensei.phone.brain

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * What is allowed to skip the model, and what must still be asked about.
 *
 * The interesting cases are the refusals: a missing duration, a question about
 * the flashlight, a reminder without a clean time. Each of those has to fall
 * through to the brain rather than guess and act.
 */
class FastCommandsTest {

    private fun timer(text: String) = FastCommands.parse(text) as? FastCommand.Timer

    private fun alarm(text: String) = FastCommands.parse(text) as? FastCommand.Alarm

    private fun reminder(text: String) = FastCommands.parse(text) as? FastCommand.Reminder

    private fun app(text: String) = FastCommands.parse(text) as? FastCommand.OpenApp

    @Test
    fun the_slow_timer_from_the_complaint_is_local() {
        assertEquals("1 minute", timer("set a timer for 1 minute")?.duration)
        assertEquals("1 minute", timer("set a 1 minute timer")?.duration)
        assertEquals("1 minute", timer("1 minute timer")?.duration)
        assertEquals("90 seconds", timer("timer for 90 seconds")?.duration)
        assertEquals("1 hour 30 minutes", timer("set a timer for 1 hour 30 minutes")?.duration)
        assertEquals("1 minute", timer("can you set a timer for 1 minute")?.duration)
    }

    @Test
    fun a_timer_without_a_duration_goes_to_the_brain() {
        assertNull(FastCommands.parse("set a timer"))
        assertNull(FastCommands.parse("start a timer for the pasta"))
        assertNull(FastCommands.parse("how long is left on my timer"))
        assertNull(FastCommands.parse("when does my 5 minute timer end"))
    }

    @Test
    fun alarms_come_in_the_ways_people_say_them() {
        assertEquals("7:30 am", alarm("set an alarm for 7:30 am")?.time)
        assertEquals("7 am", alarm("wake me up at 7 am")?.time)
        assertEquals("6:30", alarm("alarm at 6:30")?.time)
        // A bare hour is ambiguous, and the follow-up needs the conversation.
        assertNull(FastCommands.parse("wake me up at 6"))
        assertNull(FastCommands.parse("can you set an alarm for 6"))
    }

    @Test
    fun turning_an_alarm_off_is_not_setting_one() {
        assertNull(FastCommands.parse("turn off the alarm"))
        assertNull(FastCommands.parse("set an alarm for the gym"))
        assertNull(FastCommands.parse("can you tell me when my alarm is set for 7"))
    }

    @Test
    fun volume_moves_without_a_request() {
        assertEquals("up", (FastCommands.parse("turn it up") as? FastCommand.Volume)?.level)
        assertEquals("down", (FastCommands.parse("quieter") as? FastCommand.Volume)?.level)
        assertEquals("mute", (FastCommands.parse("mute") as? FastCommand.Volume)?.level)
        assertEquals("30", (FastCommands.parse("set the volume to 30") as? FastCommand.Volume)?.level)
        assertEquals("30", (FastCommands.parse("volume 30%") as? FastCommand.Volume)?.level)
    }

    @Test
    fun a_flashlight_command_is_not_a_question_about_it() {
        assertEquals("on", (FastCommands.parse("turn on the flashlight") as? FastCommand.Torch)?.state)
        assertEquals("off", (FastCommands.parse("flashlight off") as? FastCommand.Torch)?.state)
        assertEquals("toggle", (FastCommands.parse("torch") as? FastCommand.Torch)?.state)
        assertEquals("on", (FastCommands.parse("can you turn on the flashlight") as? FastCommand.Torch)?.state)
        assertNull(FastCommands.parse("is my flashlight on"))
        assertNull(FastCommands.parse("can you tell me if my flashlight is on"))
    }

    @Test
    fun only_unambiguous_playback_phrases_are_local() {
        assertEquals("pause", (FastCommands.parse("pause the music") as? FastCommand.Media)?.action)
        assertEquals("next", (FastCommands.parse("next track") as? FastCommand.Media)?.action)
        assertEquals("stop", (FastCommands.parse("stop playback") as? FastCommand.Media)?.action)
        assertNull(FastCommands.parse("pause"))
        assertNull(FastCommands.parse("play some jazz"))
    }

    @Test
    fun calls_and_the_things_that_only_look_like_calls() {
        assertTrue(FastCommands.parse("call mum") is FastCommand.Call)
        // The contact lookup in QuickActions is what rejects this one; the
        // parser cannot know whether "it a day" is a person.
        assertTrue(FastCommands.parse("call it a day") is FastCommand.Call)
    }

    @Test
    fun simple_reminders_are_local() {
        assertEquals("call mum", reminder("remind me to call mum in 20 minutes")?.what)
        assertEquals("in 20 minutes", reminder("remind me to call mum in 20 minutes")?.whenText)
        assertEquals("call mum", reminder("remind me in 20 minutes to call mum")?.what)
        assertEquals("in 20 minutes", reminder("remind me in 20 minutes to call mum")?.whenText)
        assertEquals(
            "at 5:30 pm",
            reminder("remind me to take the pasta off at 5:30 pm")?.whenText,
        )
        assertEquals("at 7pm", reminder("set a reminder to call mum at 7pm")?.whenText)
        assertEquals(
            "tomorrow at 5pm",
            reminder("remind me to call mum tomorrow at 5pm")?.whenText,
        )
        assertEquals(
            "call mum at the office",
            reminder("remind me to call mum at the office in 20 minutes")?.what,
        )
        assertEquals("in an hour", reminder("remind me to stretch in an hour")?.whenText)
    }

    @Test
    fun reminders_without_a_clean_time_stay_with_the_model() {
        assertNull(FastCommands.parse("remind me to call mum"))
        assertNull(FastCommands.parse("remind me to call mum at the office"))
        assertNull(FastCommands.parse("remind me about the meeting"))
        // A bare hour is ambiguous, and the follow-up needs the conversation.
        assertNull(FastCommands.parse("remind me to call mum at 5"))
    }

    @Test
    fun the_clock_and_device_status_are_local() {
        assertTrue(FastCommands.parse("what time is it") is FastCommand.TimeNow)
        assertTrue(FastCommands.parse("what's the time") is FastCommand.TimeNow)
        assertEquals("battery", (FastCommands.parse("what's my battery") as? FastCommand.Device)?.topic)
        assertEquals(
            "storage",
            (FastCommands.parse("how much storage do i have") as? FastCommand.Device)?.topic,
        )
        assertEquals("network", (FastCommands.parse("am i online") as? FastCommand.Device)?.topic)
    }

    @Test
    fun today_and_tomorrow_are_read_locally() {
        assertEquals(
            "today",
            (FastCommands.parse("what's on today") as? FastCommand.Calendar)?.range,
        )
        assertEquals(
            "tomorrow",
            (FastCommands.parse("what's my day tomorrow") as? FastCommand.Calendar)?.range,
        )
        assertEquals(
            "today",
            (FastCommands.parse("anything today") as? FastCommand.Calendar)?.range,
        )
        // A weekday needs the model's date handling, so it stays with the brain.
        assertNull(FastCommands.parse("what's on Monday"))
    }

    @Test
    fun waiting_reminders_can_be_listed_locally() {
        assertTrue(FastCommands.parse("what are my reminders") is FastCommand.Reminders)
        assertTrue(
            FastCommands.parse("what did I ask you to remind me about") is FastCommand.Reminders,
        )
        // Creating a reminder still needs a time, so this falls through.
        assertNull(FastCommands.parse("remind me to call mum"))
    }

    @Test
    fun status_questions_that_need_judgement_go_to_the_model() {
        assertNull(FastCommands.parse("is my battery okay"))
        assertNull(FastCommands.parse("why is my storage full"))
        assertNull(FastCommands.parse("what's on my calendar next week"))
    }

    @Test
    fun opening_an_app_by_name_is_local() {
        assertEquals("YouTube", app("open YouTube")?.name)
        assertEquals("WhatsApp", app("launch WhatsApp")?.name)
        assertEquals("camera", app("open the camera")?.name)
        assertNull(FastCommands.parse("open youtube and play lofi"))
        // A timer without a duration is not an app called "a timer".
        assertNull(FastCommands.parse("start a timer"))
        assertNull(FastCommands.parse("set the volume to 150"))
    }
}

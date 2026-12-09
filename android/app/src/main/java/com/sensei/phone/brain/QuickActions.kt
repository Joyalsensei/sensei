package com.sensei.phone.brain

import com.sensei.phone.control.Agenda
import com.sensei.phone.control.Info
import com.sensei.phone.control.PhoneControls
import com.sensei.phone.control.Scheduler
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.time.LocalDateTime
import java.time.format.DateTimeFormatter

/** What a fast-lane command produced: the words to say and the tool it stands for. */
data class FastAnswer(val spoken: String, val tool: String)

/**
 * The handful of commands that shouldn't wait for a model.
 *
 * "Call mum" is an instruction, not a question: two network round trips before
 * the dialer opens makes the phone slower than doing it with a thumb, which is
 * the whole thing a hands-free assistant is supposed to fix. The same is true
 * of a timer, an alarm, a reminder, opening an app, the volume or the
 * flashlight — the phone can carry those out itself in milliseconds.
 *
 * Matching is deliberately strict. A call has to start with a calling verb and
 * name a real contact (or be a number), so "call it a day" or "phone
 * etiquette" still goes to the brain; [FastCommands] applies the same rule to
 * the rest.
 */
class QuickActions(
    private val controls: PhoneControls,
    private val scheduler: Scheduler,
    private val info: Info,
    private val agenda: Agenda,
    /** The same app matching the open_app tool uses, so both open the same icon. */
    private val launchApp: suspend (String) -> String,
) {

    suspend fun handle(text: String): FastAnswer? = when (val command = FastCommands.parse(text)) {
        null -> null
        is FastCommand.Call -> call(command.who)
        is FastCommand.Timer -> onMain("set_timer") { scheduler.setTimer(command.duration, "") }
        is FastCommand.Alarm -> onMain("set_alarm") { scheduler.setAlarm(command.time, "") }
        is FastCommand.Reminder -> onMain("set_reminder") {
            scheduler.setReminder(command.whenText, command.what)
        }
        is FastCommand.OpenApp -> {
            val answer = launchApp(command.name)
            // "Open Wi-Fi settings" looks like an app name but is a settings
            // page. A visible failure is not a local answer; let the brain
            // resolve it with open_settings instead.
            if (answer.contains("couldn't find an app", ignoreCase = true) ||
                answer.contains("can't be opened", ignoreCase = true)
            ) {
                null
            } else {
                FastAnswer(answer, "open_app")
            }
        }
        is FastCommand.Volume -> onMain("set_volume") { controls.setVolume(command.level) }
        is FastCommand.Torch -> onMain("flashlight") { controls.setTorch(command.state) }
        is FastCommand.Media -> onMain("media_control") { controls.media(command.action) }
        is FastCommand.TimeNow -> FastAnswer(timeNow(), "get_current_time")
        is FastCommand.Device -> onIo("device_status") { info.deviceStatus(command.topic) }
        is FastCommand.Calendar -> onIo("read_calendar") { agenda.whatsOn(command.range) }
        is FastCommand.Reminders -> onIo("list_reminders") { scheduler.listReminders() }
    }

    /** Both the fast lane and the get_current_time tool read the same clock. */
    private fun timeNow(): String {
        val now = LocalDateTime.now()
        val time = now.format(DateTimeFormatter.ofPattern("h:mm a"))
        val day = now.format(DateTimeFormatter.ofPattern("EEEE"))
        return "It's $time on $day."
    }

    private suspend fun call(who: String): FastAnswer? {
        val dialable = who.count { it.isDigit() } >= 3 && who.count { it.isLetter() } == 0
        if (!dialable) {
            // The contact lookup is the guard: no such person means let the model
            // work out what they actually meant.
            val known = withContext(Dispatchers.IO) { controls.numberFor(who) != null }
            if (!known) return null
        }
        return FastAnswer(withContext(Dispatchers.Main) { controls.call(who) }, "call_contact")
    }

    private suspend fun onMain(tool: String, block: () -> String): FastAnswer =
        FastAnswer(withContext(Dispatchers.Main) { block() }, tool)

    private suspend fun onIo(tool: String, block: () -> String): FastAnswer =
        FastAnswer(withContext(Dispatchers.IO) { block() }, tool)
}

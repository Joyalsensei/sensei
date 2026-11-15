package com.sensei.phone.control

import android.app.AlarmManager
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.provider.AlarmClock
import java.util.Calendar
import java.util.Locale

/**
 * Alarms, timers and reminders.
 *
 * Alarms and timers are handed to the system Clock app rather than reimplemented:
 * it survives this app being killed, it rings through Do Not Disturb the way the
 * user configured, and it needs no permission. A reminder has no system
 * equivalent, so it is a notification scheduled with AlarmManager — deliberately
 * inexact, because exact alarms need a permission the user would have to hunt
 * for in settings, and "a couple of minutes late" beats "refused to set".
 */
class Scheduler(private val context: Context) {

    fun setAlarm(timeText: String, label: String): String {
        val time = parseClock(timeText)
            ?: return "Give me a time like 7:30 am and I'll set it."
        val intent = Intent(AlarmClock.ACTION_SET_ALARM).apply {
            putExtra(AlarmClock.EXTRA_HOUR, time.first)
            putExtra(AlarmClock.EXTRA_MINUTES, time.second)
            putExtra(AlarmClock.EXTRA_SKIP_UI, true)
            if (label.isNotBlank()) putExtra(AlarmClock.EXTRA_MESSAGE, label)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        if (!start(intent)) return "There's no clock app here that takes alarms."
        return "Alarm set for ${clockLabel(time.first, time.second)}${withLabel(label)}."
    }

    fun setTimer(durationText: String, label: String): String {
        val seconds = parseDuration(durationText)
            ?: return "How long? Try 10 minutes, or 1 hour 30 minutes."
        val intent = Intent(AlarmClock.ACTION_SET_TIMER).apply {
            putExtra(AlarmClock.EXTRA_LENGTH, seconds.toInt())
            putExtra(AlarmClock.EXTRA_SKIP_UI, true)
            if (label.isNotBlank()) putExtra(AlarmClock.EXTRA_MESSAGE, label)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        if (!start(intent)) return "There's no clock app here that takes timers."
        return "Timer running for ${humanDuration(seconds)}${withLabel(label)}."
    }

    fun setReminder(whenText: String, text: String): String {
        val triggerAt = triggerTime(whenText)
            ?: return "When should I remind you? Try \"in 20 minutes\" or \"at 5pm\"."
        val what = text.trim().ifBlank { return "What should I remind you about?" }

        val manager = context.getSystemService(Context.ALARM_SERVICE) as? AlarmManager
            ?: return "This phone won't let me schedule reminders."
        ensureChannel()

        val intent = Intent(context, ReminderReceiver::class.java)
            .putExtra(ReminderReceiver.EXTRA_TEXT, what)
        val pending = PendingIntent.getBroadcast(
            context,
            // Distinct request code per reminder, so two reminders don't collide.
            (triggerAt / 1000L).toInt(),
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        return try {
            manager.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, triggerAt, pending)
            "I'll remind you ${relativeLabel(triggerAt)}: $what."
        } catch (e: SecurityException) {
            "Android blocked the reminder — check this app's notification permission."
        }
    }

    // ── Talking about time ───────────────────────────────────────────────────

    private fun triggerTime(raw: String): Long? {
        parseDuration(raw)?.let { return System.currentTimeMillis() + it * 1000L }
        val clock = parseClock(raw) ?: return null
        val now = Calendar.getInstance()
        val at = Calendar.getInstance().apply {
            set(Calendar.HOUR_OF_DAY, clock.first)
            set(Calendar.MINUTE, clock.second)
            set(Calendar.SECOND, 0)
            set(Calendar.MILLISECOND, 0)
        }
        // "at 7am" said at 9pm means tomorrow, not a reminder in the past.
        if (at.timeInMillis <= now.timeInMillis) at.add(Calendar.DAY_OF_YEAR, 1)
        return at.timeInMillis
    }

    /** "7:30 am", "7am", "19:45", "noon", "midnight". */
    private fun parseClock(raw: String): Pair<Int, Int>? {
        val text = raw.lowercase(Locale.US)
            .replace("o'clock", "")
            .replace(Regex("\\bat\\b"), " ")
            .trim()
        if (text.contains("noon")) return 12 to 0
        if (text.contains("midnight")) return 0 to 0

        CLOCK.find(text)?.let { match ->
            val minute = match.groupValues[2].toIntOrNull() ?: return null
            val hour = to24(match.groupValues[1].toIntOrNull() ?: return null, match.groupValues[3])
                ?: return null
            if (minute !in 0..59) return null
            return hour to minute
        }
        HOUR.find(text)?.let { match ->
            val hour = to24(match.groupValues[1].toIntOrNull() ?: return null, match.groupValues[2])
                ?: return null
            return hour to 0
        }
        return null
    }

    private fun to24(hour: Int, ampm: String): Int? {
        if (ampm.isEmpty()) return hour.takeIf { it in 0..23 }
        if (hour !in 1..12) return null
        return when (ampm) {
            "am" -> if (hour == 12) 0 else hour
            else -> if (hour == 12) 12 else hour + 12
        }
    }

    /**
     * Seconds, from "10 minutes", "1 hour 30 minutes", "90s", or a bare "10".
     *
     * A colon means it's a clock time ("7:30"), not a duration, so that is
     * rejected here rather than being misread as 7 minutes.
     */
    private fun parseDuration(raw: String): Long? {
        val text = raw.lowercase(Locale.US).replace("an hour", "1 hour").replace("a minute", "1 minute")
        if (text.contains(':')) return null

        var total = 0.0
        var found = false
        for (match in DURATION.findAll(text)) {
            val value = match.groupValues[1].toDoubleOrNull() ?: continue
            total += when (match.groupValues[2].first()) {
                'h' -> value * 3600
                'm' -> value * 60
                else -> value
            }
            found = true
        }
        if (found) return total.toLong().takeIf { it > 0 }

        // A bare number means minutes, but ONLY when nothing else is in the
        // text: "7am" and "at 5pm" are clock times, and reading their digits as
        // minutes would set a reminder for 5 minutes instead of 5 o'clock.
        val bare = text.replace(Regex("\\b(for|in|a|an|the)\\b"), " ").trim()
        if (bare.any { !it.isDigit() }) return null
        return (bare.toLongOrNull()?.times(60))?.takeIf { it > 0 }
    }

    private fun clockLabel(hour: Int, minute: Int): String {
        val suffix = if (hour < 12) "am" else "pm"
        val display = when {
            hour == 0 -> 12
            hour > 12 -> hour - 12
            else -> hour
        }
        return if (minute == 0) "$display$suffix" else "$display:${minute.toString().padStart(2, '0')}$suffix"
    }

    private fun humanDuration(seconds: Long): String {
        val parts = buildList {
            val hours = seconds / 3600
            val minutes = (seconds % 3600) / 60
            val secs = seconds % 60
            if (hours > 0) add("$hours hour${plural(hours)}")
            if (minutes > 0) add("$minutes minute${plural(minutes)}")
            if (secs > 0) add("$secs second${plural(secs)}")
        }
        return parts.joinToString(" ")
    }

    private fun plural(count: Long): String = if (count == 1L) "" else "s"

    private fun relativeLabel(triggerAt: Long): String {
        val minutes = ((triggerAt - System.currentTimeMillis()) / 60000L).coerceAtLeast(0)
        return when {
            minutes < 1 -> "in a moment"
            minutes < 60 -> "in $minutes minute${plural(minutes)}"
            else -> "at " + java.text.SimpleDateFormat("h:mm a", Locale.US).format(triggerAt)
        }
    }

    private fun withLabel(label: String): String =
        label.trim().takeIf { it.isNotEmpty() }?.let { " — $it" } ?: ""

    /** Shared by the receiver, so both sides agree on the channel. */
    private fun ensureChannel() {
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
            ?: return
        manager.createNotificationChannel(
            NotificationChannel(
                ReminderReceiver.CHANNEL_ID,
                "Reminders",
                NotificationManager.IMPORTANCE_HIGH,
            ),
        )
    }

    /** Starting a system activity: false when this phone has nothing to handle it. */
    private fun start(intent: Intent): Boolean = try {
        context.startActivity(intent)
        true
    } catch (e: Exception) {
        false
    }

    private companion object {
        /** "7:30", "07.30 am" — minutes present. */
        val CLOCK = Regex("""(\d{1,2})[:.](\d{2})\s*(am|pm)?""")
        /** "7 am", "7pm" — hours only. */
        val HOUR = Regex("""(\d{1,2})\s*(am|pm)""")
        val DURATION = Regex("""(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b""")
    }
}

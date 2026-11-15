package com.sensei.phone.control

import android.app.AlarmManager
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.provider.AlarmClock
import android.provider.CalendarContract
import java.text.SimpleDateFormat
import java.util.Locale

/**
 * Alarms, timers, reminders and calendar events.
 *
 * Alarms and timers are handed to the system Clock app rather than
 * reimplemented: it survives this app being killed, it rings through Do Not
 * Disturb the way the user configured, and it needs no permission. A reminder
 * has no system equivalent, so it is a notification scheduled with AlarmManager
 * — deliberately inexact, because exact alarms need a permission the user would
 * have to hunt for, and "a couple of minutes late" beats "refused to set".
 *
 * Calendar events open the calendar's own editor prefilled. That avoids the
 * READ/WRITE_CALENDAR permissions entirely, and leaves the save button with the
 * user, where a shared calendar deserves it.
 */
class Scheduler(private val context: Context) {

    fun setAlarm(timeText: String, label: String): String {
        val time = TimeWords.parseClock(timeText)
            ?: return askMeridiem(timeText) ?: "Give me a time like 7:30 am and I'll set it."
        val intent = Intent(AlarmClock.ACTION_SET_ALARM).apply {
            putExtra(AlarmClock.EXTRA_HOUR, time.first)
            putExtra(AlarmClock.EXTRA_MINUTES, time.second)
            putExtra(AlarmClock.EXTRA_SKIP_UI, true)
            if (label.isNotBlank()) putExtra(AlarmClock.EXTRA_MESSAGE, label)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        val label2 = TimeWords.clockLabel(time.first, time.second)
        if (!launch(intent)) {
            // Some clock apps only accept the request when they can show it.
            // A prefilled clock the user taps is better than a silent nothing.
            if (!launch(Intent(intent).putExtra(AlarmClock.EXTRA_SKIP_UI, false))) {
                return "There's no clock app here that takes alarms."
            }
            return "I opened your clock with $label2 in it — tap save to keep it."
        }
        return "Alarm set for $label2${withLabel(label)}."
    }

    fun setTimer(durationText: String, label: String): String {
        val seconds = TimeWords.parseDuration(durationText)
            ?: return "How long? Try 10 minutes, or 1 hour 30 minutes."
        val intent = Intent(AlarmClock.ACTION_SET_TIMER).apply {
            putExtra(AlarmClock.EXTRA_LENGTH, seconds.toInt())
            putExtra(AlarmClock.EXTRA_SKIP_UI, true)
            if (label.isNotBlank()) putExtra(AlarmClock.EXTRA_MESSAGE, label)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        val label2 = TimeWords.humanDuration(seconds)
        if (!launch(intent)) {
            if (!launch(Intent(intent).putExtra(AlarmClock.EXTRA_SKIP_UI, false))) {
                return "There's no clock app here that takes timers."
            }
            return "I opened your clock with a $label2 timer ready — tap start."
        }
        return "Timer running for $label2${withLabel(label)}."
    }

    fun setReminder(whenText: String, text: String): String {
        val triggerAt = TimeWords.resolve(whenText)
            ?: return askMeridiem(whenText)
            ?: "When should I remind you? Try \"in 20 minutes\" or \"at 5pm\"."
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
            val promise = "I'll remind you ${relativeLabel(triggerAt)}: $what."
            if (notificationsOn()) promise else "$promise Notifications are off for me, so " +
                "turn them on or it won't show up."
        } catch (e: SecurityException) {
            "Android blocked the reminder — check this app's notification permission."
        }
    }

    fun addEvent(title: String, whenText: String, durationText: String): String {
        val name = title.trim().ifBlank { return "What should I call the event?" }
        val start = TimeWords.resolve(whenText)
            ?: return askMeridiem(whenText)
            ?: "When is it? Try \"at 5pm\", \"tomorrow at 9am\" or \"in 2 hours\"."
        // Calendar reads in whole minutes; an hour is the sane default.
        val minutes = TimeWords.parseDuration(durationText)?.div(60)?.takeIf { it > 0 } ?: 60L

        val intent = Intent(Intent.ACTION_INSERT)
            .setData(CalendarContract.Events.CONTENT_URI)
            .putExtra(CalendarContract.Events.TITLE, name)
            .putExtra(CalendarContract.EXTRA_EVENT_BEGIN_TIME, start)
            .putExtra(CalendarContract.EXTRA_EVENT_END_TIME, start + minutes * 60_000L)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)

        val label = SimpleDateFormat("EEE h:mm a", Locale.US).format(start)
        if (launch(intent)) {
            return "Opened your calendar with \"$name\" at $label — tap save to keep it."
        }

        // Older calendars only answer the pre-content-URI contract, so try it
        // before telling the user there is no calendar at all.
        val legacy = Intent(Intent.ACTION_INSERT_OR_EDIT)
            .setType("vnd.android.cursor.dir/event")
            .putExtra(CalendarContract.Events.TITLE, name)
            .putExtra(CalendarContract.EXTRA_EVENT_BEGIN_TIME, start)
            .putExtra(CalendarContract.EXTRA_EVENT_END_TIME, start + minutes * 60_000L)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        if (!launch(legacy)) return "There's no calendar app here to add that to."
        return "Opened your calendar with \"$name\" at $label — tap save to keep it."
    }

    /** Whether Android will let a reminder notification through at all. */
    private fun notificationsOn(): Boolean {
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
            ?: return false
        return manager.areNotificationsEnabled()
    }

    /** "at 4" could be 4am or 4pm; only the user knows which. */
    private fun askMeridiem(whenText: String): String? {
        // "in 10 minutes" is a duration, not an ambiguous hour.
        if (TimeWords.parseDuration(whenText) != null) return null
        val hour = TimeWords.bareHour(whenText) ?: return null
        return "Did you mean $hour in the morning, or $hour in the afternoon?"
    }

    private fun relativeLabel(triggerAt: Long): String {
        val minutes = ((triggerAt - System.currentTimeMillis()) / 60_000L).coerceAtLeast(0)
        return when {
            minutes < 1 -> "in a moment"
            minutes < 60 -> "in $minutes minute${if (minutes == 1L) "" else "s"}"
            else -> "at " + SimpleDateFormat("h:mm a", Locale.US).format(triggerAt)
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
    private fun launch(intent: Intent): Boolean = try {
        context.startActivity(intent)
        true
    } catch (e: Exception) {
        false
    }
}

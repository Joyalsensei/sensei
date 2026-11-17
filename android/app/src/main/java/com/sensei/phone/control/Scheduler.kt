package com.sensei.phone.control

import android.Manifest
import android.app.AlarmManager
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.provider.AlarmClock
import android.provider.CalendarContract
import com.sensei.phone.MainActivity
import com.sensei.phone.memory.MemoryStore
import com.sensei.phone.memory.Reminder
import java.text.SimpleDateFormat
import java.util.Locale
import java.util.TimeZone

/**
 * Alarms, timers, reminders and calendar events.
 *
 * Alarms and timers are handed to the system Clock app rather than
 * reimplemented: it survives this app being killed, it rings through Do Not
 * Disturb the way the user configured, and it needs no permission.
 *
 * A reminder has no system equivalent, so it is scheduled with
 * [AlarmManager.setAlarmClock] — the exact path Android reserves for alarms
 * people actually depend on. It fires through Doze, needs no exact-alarm
 * permission (unlike `setExact`), and shows the upcoming alarm the way the
 * clock app does. The previous `setAndAllowWhileIdle` call was inexact by
 * design and could slip 15 minutes or more under Doze, which is indistinguishable
 * from "it never went off". The reminder is also stored in SQLite now, so it
 * survives a reboot and can be listed or cancelled.
 *
 * Calendar events are written straight in once WRITE_CALENDAR has been allowed,
 * and fall back to opening the calendar's own editor prefilled when it hasn't —
 * a tap-to-save beats "I added it" when nothing was added.
 */
class Scheduler(private val context: Context, private val memory: MemoryStore) {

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

        val reminder = memory.addReminder(what, triggerAt)
        return try {
            arm(manager, reminder.id, what, triggerAt)
            val late = if (exactAllowed(manager)) "" else
                " I only have an approximate alarm though, so it may be a few minutes late " +
                    "until you allow exact alarms in settings."
            val promise = "I'll remind you ${relativeLabel(triggerAt)}: $what.$late"
            // Saying it is set and then staying silent is the worst outcome, so
            // a switch that would swallow the notification is reported here,
            // while the user is still looking at the phone.
            when {
                !notificationsOn() ->
                    "$promise But notifications are off for me — say \"open notification settings\" " +
                        "and turn them on, or it won't show up."
                channelOff() ->
                    "$promise But my reminder channel is switched off in Android settings, " +
                        "so it won't show up."
                else -> promise
            }
        } catch (e: SecurityException) {
            memory.deleteReminder(reminder.id)
            "Android blocked the reminder — check this app's notification permission."
        }
    }

    /** Reminders the user still has waiting, soonest first. */
    fun listReminders(): String {
        val reminders = memory.pendingReminders()
        if (reminders.isEmpty()) return "Nothing pending, boss."
        return "You have ${reminders.size} reminder${if (reminders.size == 1) "" else "s"}:\n" +
            reminders.joinToString("\n") { reminder ->
                "- ${relativeLabel(reminder.triggerAt)}: ${reminder.text}"
            }
    }

    /** Cancel by what it was about, or "all". */
    fun cancelReminder(text: String): String {
        val wanted = text.trim()
        val manager = context.getSystemService(Context.ALARM_SERVICE) as? AlarmManager

        if (wanted.equals("all", true) || wanted.equals("everything", true)) {
            val stored = memory.storedReminders()
            for (reminder in stored) disArm(manager, reminder)
            val gone = memory.deleteAllReminders()
            return if (gone == 0) "Nothing to cancel." else
                "Cancelled $gone reminder${if (gone == 1) "" else "s"}."
        }

        val matches = memory.pendingReminders()
            .filter { wanted.isNotEmpty() && it.text.contains(wanted, ignoreCase = true) }
        if (matches.isEmpty()) {
            return if (wanted.isEmpty()) "Which reminder?" else "I have no reminder about \"$wanted\"."
        }
        for (reminder in matches) {
            disArm(manager, reminder)
            memory.deleteReminder(reminder.id)
        }
        return "Cancelled: " + matches.joinToString("; ") { it.text }
    }

    /**
     * Put every stored reminder back after a reboot or an app update.
     *
     * Anything already due is fired a few seconds from now rather than dropped:
     * a reminder that arrives late because the phone was off is still useful,
     * one that silently disappears is not.
     */
    fun rescheduleAll(): Int {
        val manager = context.getSystemService(Context.ALARM_SERVICE) as? AlarmManager ?: return 0
        ensureChannel()
        val now = System.currentTimeMillis()
        var armed = 0
        for (reminder in memory.storedReminders()) {
            try {
                arm(manager, reminder.id, reminder.text, maxOf(reminder.triggerAt, now + 3_000L))
                armed++
            } catch (e: Exception) {
                // One bad row shouldn't stop the others.
            }
        }
        return armed
    }

    fun addEvent(title: String, whenText: String, durationText: String): String {
        val name = title.trim().ifBlank { return "What should I call the event?" }
        val start = TimeWords.resolve(whenText)
            ?: return askMeridiem(whenText)
            ?: "When is it? Try \"at 5pm\", \"tomorrow at 9am\" or \"in 2 hours\"."
        // Calendar reads in whole minutes; an hour is the sane default.
        val minutes = TimeWords.parseDuration(durationText)?.div(60)?.takeIf { it > 0 } ?: 60L
        val label = SimpleDateFormat("EEE h:mm a", Locale.US).format(start)

        if (canWriteCalendar() && insertEvent(name, start, minutes)) {
            return "Added \"$name\" to your calendar for $label."
        }
        return openEventEditor(name, start, minutes, label)
    }

    // ── Reminder plumbing ────────────────────────────────────────────────────

    private fun arm(manager: AlarmManager, id: Long, text: String, triggerAt: Long) {
        val pending = alarmIntent(id, text)
        if (exactAllowed(manager)) {
            manager.setAlarmClock(AlarmManager.AlarmClockInfo(triggerAt, showIntent(id)), pending)
            return
        }
        // Android 12+ refuses the exact path outright without the user's grant,
        // and that SecurityException is what read as "Android blocked the
        // reminder" while nothing was scheduled at all. A reminder that may be a
        // few minutes late is worth far more than one that never exists.
        manager.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, triggerAt, pending)
    }

    /** Whether this phone lets us have a minute-precise alarm. */
    private fun exactAllowed(manager: AlarmManager): Boolean =
        Build.VERSION.SDK_INT < Build.VERSION_CODES.S || manager.canScheduleExactAlarms()

    private fun disArm(manager: AlarmManager?, reminder: Reminder) {
        val pending = alarmIntent(reminder.id, reminder.text)
        try {
            manager?.cancel(pending)
        } catch (e: Exception) {
            // The row is what matters; a stale alarm is cleaned up by the
            // receiver, which removes anything it can no longer find.
        }
    }

    /**
     * Extras are not part of a PendingIntent's identity, so the text can differ
     * between arming and cancelling without breaking the match.
     */
    private fun alarmIntent(id: Long, text: String): PendingIntent {
        val intent = Intent(context, ReminderReceiver::class.java)
            .putExtra(ReminderReceiver.EXTRA_TEXT, text)
            .putExtra(ReminderReceiver.EXTRA_ID, id)
        return PendingIntent.getBroadcast(
            context,
            id.toInt(),
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
    }

    /** Tapping the alarm icon goes to SENSEI, not to nothing. */
    private fun showIntent(id: Long): PendingIntent = PendingIntent.getActivity(
        context,
        id.toInt(),
        Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
    )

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

    /** Whether Android will let a reminder notification through at all. */
    private fun notificationsOn(): Boolean {
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
            ?: return false
        return manager.areNotificationsEnabled()
    }

    /** True when the channel exists but the user switched it down to nothing. */
    private fun channelOff(): Boolean {
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
            ?: return false
        val channel = manager.getNotificationChannel(ReminderReceiver.CHANNEL_ID) ?: return false
        return channel.importance == NotificationManager.IMPORTANCE_NONE
    }

    /** Shared by the receiver, so both sides agree on the channel. */
    private fun ensureChannel() {
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
            ?: return
        manager.createNotificationChannel(
            NotificationChannel(
                ReminderReceiver.CHANNEL_ID,
                "Reminders",
                NotificationManager.IMPORTANCE_HIGH,
            ).apply {
                description = "Reminders you asked SENSEI to keep"
                enableVibration(true)
                vibrationPattern = longArrayOf(0, 400, 200, 400)
            },
        )
    }

    // ── Calendar writes ─────────────────────────────────────────────────────

    private fun canWriteCalendar(): Boolean = try {
        context.checkSelfPermission(Manifest.permission.WRITE_CALENDAR) ==
            PackageManager.PERMISSION_GRANTED
    } catch (e: Exception) {
        false
    }

    private fun insertEvent(name: String, start: Long, minutes: Long): Boolean {
        val calendarId = writableCalendarId() ?: return false
        val values = ContentValues().apply {
            put(CalendarContract.Events.CALENDAR_ID, calendarId)
            put(CalendarContract.Events.TITLE, name)
            put(CalendarContract.Events.DTSTART, start)
            put(CalendarContract.Events.DTEND, start + minutes * 60_000L)
            put(CalendarContract.Events.EVENT_TIMEZONE, TimeZone.getDefault().id)
            put(CalendarContract.Events.HAS_ALARM, 0)
        }
        return try {
            context.contentResolver.insert(CalendarContract.Events.CONTENT_URI, values) != null
        } catch (e: Exception) {
            false
        }
    }

    /**
     * The calendar a new event belongs in: the primary one when the phone says
     * which it is, otherwise the first visible calendar, which is what the
     * calendar app itself would pick.
     */
    private fun writableCalendarId(): Long? = try {
        val rows = mutableListOf<Pair<Long, Boolean>>()
        context.contentResolver.query(
            CalendarContract.Calendars.CONTENT_URI,
            arrayOf(CalendarContract.Calendars._ID, CalendarContract.Calendars.IS_PRIMARY),
            "${CalendarContract.Calendars.VISIBLE} = 1",
            null,
            "${CalendarContract.Calendars.IS_PRIMARY} DESC",
        )?.use { cursor ->
            while (cursor.moveToNext()) rows += cursor.getLong(0) to (cursor.getInt(1) != 0)
        }
        rows.firstOrNull { it.second }?.first ?: rows.firstOrNull()?.first
    } catch (e: Exception) {
        null
    }

    private fun openEventEditor(name: String, start: Long, minutes: Long, label: String): String {
        val intent = Intent(Intent.ACTION_INSERT)
            .setData(CalendarContract.Events.CONTENT_URI)
            .putExtra(CalendarContract.Events.TITLE, name)
            .putExtra(CalendarContract.EXTRA_EVENT_BEGIN_TIME, start)
            .putExtra(CalendarContract.EXTRA_EVENT_END_TIME, start + minutes * 60_000L)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        if (launch(intent)) {
            return "Opened your calendar with \"$name\" at $label — the calendar app needs " +
                "Calendar write access for me to save it myself, so tap save to keep it."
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

    /** Starting a system activity: false when this phone has nothing to handle it. */
    private fun launch(intent: Intent): Boolean = try {
        context.startActivity(intent)
        true
    } catch (e: Exception) {
        false
    }
}

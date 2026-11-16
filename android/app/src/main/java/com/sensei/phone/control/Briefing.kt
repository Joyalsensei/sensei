package com.sensei.phone.control

import android.app.AlarmManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import com.sensei.phone.MainActivity
import com.sensei.phone.memory.MemoryStore
import java.util.Calendar

/**
 * The morning briefing: what to say, and when to say it.
 *
 * The same three facts the user would otherwise ask for separately, gathered in
 * one place so the model can speak a day instead of three answers. Each part is
 * allowed to fail on its own — losing the network must not cost the calendar
 * and the reminders as well.
 *
 * The schedule uses [AlarmManager.setAlarmClock] for the same reason reminders
 * do: it is the exact path Android reserves for alarms people depend on, so a
 * briefing set for 7am is not quietly delivered at 7:20 after Doze.
 */
class Briefing(private val context: Context, memory: MemoryStore) {

    private val info = Info(context)
    private val agenda = Agenda(context)
    private val scheduler = Scheduler(context, memory)

    /** Plain facts, one per line; whoever speaks them adds the performance. */
    suspend fun facts(): String =
        "Weather: ${info.weather("")}\n" +
            "Calendar today: ${agenda.whatsOn("today")}\n" +
            "Reminders: ${scheduler.listReminders()}"

    companion object {
        const val PREFS = "sensei"

        /** Minutes after midnight, or -1 when the briefing is off. */
        const val KEY_MINUTES = "briefing_minutes"

        private const val REQUEST_CODE = 9001

        fun minutes(context: Context): Int = prefs(context).getInt(KEY_MINUTES, -1)

        fun isSet(context: Context): Boolean = minutes(context) >= 0

        /** "7:30 am", or "off". */
        fun label(context: Context): String {
            val stored = minutes(context)
            return if (stored < 0) "off" else TimeWords.clockLabel(stored / 60, stored % 60)
        }

        /** Set it to a clock time, or switch it off. */
        fun set(context: Context, whenText: String): String {
            val text = whenText.trim()
            if (text.isEmpty() || text.equals("off", true) || text.equals("stop", true) ||
                text.equals("cancel", true) || text.equals("none", true)
            ) {
                return cancel(context)
            }
            val clock = TimeWords.parseClock(text)
                ?: return "Give me a time like 7:30 am and I'll brief you then."
            prefs(context).edit()
                .putInt(KEY_MINUTES, clock.first * 60 + clock.second)
                .apply()
            arm(context, nextTrigger(clock.first, clock.second))
            return "Morning briefing set for ${TimeWords.clockLabel(clock.first, clock.second)}, boss."
        }

        fun cancel(context: Context): String {
            prefs(context).edit().putInt(KEY_MINUTES, -1).apply()
            val manager = context.getSystemService(Context.ALARM_SERVICE) as? AlarmManager
            manager?.cancel(alarmIntent(context))
            return "Morning briefing off."
        }

        /**
         * Re-arm after a reboot, an app update or the alarm firing: Android
         * drops scheduled alarms on all three, and a briefing that silently
         * stops arriving is indistinguishable from one that was never set.
         */
        fun reschedule(context: Context): Boolean {
            val stored = minutes(context)
            if (stored < 0) return false
            arm(context, nextTrigger(stored / 60, stored % 60))
            return true
        }

        fun nextTrigger(hour: Int, minute: Int): Long {
            val at = Calendar.getInstance().apply {
                set(Calendar.HOUR_OF_DAY, hour)
                set(Calendar.MINUTE, minute)
                set(Calendar.SECOND, 0)
                set(Calendar.MILLISECOND, 0)
            }
            if (at.timeInMillis <= System.currentTimeMillis() + 1_000L) {
                at.add(Calendar.DAY_OF_YEAR, 1)
            }
            return at.timeInMillis
        }

        private fun arm(context: Context, at: Long) {
            val manager = context.getSystemService(Context.ALARM_SERVICE) as? AlarmManager ?: return
            try {
                manager.setAlarmClock(
                    AlarmManager.AlarmClockInfo(at, showIntent(context)),
                    alarmIntent(context),
                )
            } catch (e: Exception) {
                // Nothing to fall back to: the time stays stored, so the next
                // app launch or reboot arms it again.
            }
        }

        private fun alarmIntent(context: Context): PendingIntent = PendingIntent.getBroadcast(
            context,
            REQUEST_CODE,
            Intent(context, BriefingReceiver::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        private fun showIntent(context: Context): PendingIntent = PendingIntent.getActivity(
            context,
            REQUEST_CODE,
            Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        private fun prefs(context: Context) =
            context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
    }
}

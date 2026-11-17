package com.sensei.phone.control

import android.app.AlarmManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import com.sensei.phone.MainActivity
import java.util.Calendar

/**
 * One question a day, asked by her.
 *
 * Every other feature waits to be asked. A check-in is the opposite: at a time
 * the user picks, she speaks first with a question built from something they
 * actually told her ("you said you'd finish the report — how's that going?")
 * rather than a generic "how are you". Facts come from the phone's own memory,
 * so this costs no API calls and can't fail because a provider is out of quota.
 *
 * Three rules keep it from becoming a notification people mute:
 *
 * - **One a day**, at one clock time. Not a drip.
 * - **Quiet hours** 9 pm–8 am, refused rather than silently shifted — a
 *   question at 22:30 is a bug, not a feature.
 * - **Two ignored in a row and she stops** for the day. [answered] is called on
 *   every real turn, so replying to her resets the count; being ignored twice
 *   means the timing is wrong, and the right response is silence, not volume.
 *
 * Uses `setAlarmClock` like reminders and the briefing: it is the exact path the
 * platform reserves for alarms people depend on, so Doze can't quietly slide the
 * question into the afternoon.
 */
object CheckIn {

    private const val PREFS = "sensei"

    /** Minutes after midnight, or -1 when it's off. */
    private const val KEY_MINUTES = "checkin_minutes"

    /** How many in a row went unanswered. */
    private const val KEY_IGNORED = "checkin_ignored"

    private const val REQUEST_CODE = 9002

    /** 9 pm to 8 am is for sleeping, not for being asked about your goals. */
    private const val QUIET_FROM_MIN = 21 * 60
    private const val QUIET_TO_MIN = 8 * 60
    const val QUIET_LABEL = "9 pm to 8 am"

    /** After this many unanswered questions in a row, the day goes quiet. */
    private const val MAX_IGNORED = 2

    fun minutes(context: Context): Int = prefs(context).getInt(KEY_MINUTES, -1)

    fun isSet(context: Context): Boolean = minutes(context) >= 0

    /** "7:00 pm", or "off". */
    fun label(context: Context): String {
        val stored = minutes(context)
        return if (stored < 0) "off" else TimeWords.clockLabel(stored / 60, stored % 60)
    }

    /** Is this clock time inside the hours she keeps quiet? */
    fun inQuietHours(minutesAfterMidnight: Int): Boolean =
        minutesAfterMidnight >= QUIET_FROM_MIN || minutesAfterMidnight < QUIET_TO_MIN

    /** Set the question for a clock time, or switch it off. */
    fun set(context: Context, whenText: String): String {
        val text = whenText.trim()
        if (text.isEmpty() || text.equals("off", true) || text.equals("stop", true) ||
            text.equals("cancel", true) || text.equals("none", true)
        ) {
            return cancel(context)
        }
        val clock = TimeWords.parseClock(text)
            ?: return "Give me a time like 7 pm and I'll ask you something then."
        val afterMidnight = clock.first * 60 + clock.second
        if (inQuietHours(afterMidnight)) {
            return "That's inside my quiet hours ($QUIET_LABEL). Pick a time between 8 am and 9 pm."
        }
        prefs(context).edit()
            .putInt(KEY_MINUTES, afterMidnight)
            .putInt(KEY_IGNORED, 0)
            .apply()
        arm(context, nextTrigger(clock.first, clock.second))
        return "I'll ask you about something you told me at " +
            "${TimeWords.clockLabel(clock.first, clock.second)}, once a day."
    }

    fun cancel(context: Context): String {
        prefs(context).edit().putInt(KEY_MINUTES, -1).putInt(KEY_IGNORED, 0).apply()
        val manager = context.getSystemService(Context.ALARM_SERVICE) as? AlarmManager
        manager?.cancel(alarmIntent(context))
        return "Check-ins off."
    }

    /**
     * A real turn happened, so the last question was answered (or at least
     * noticed). The next check-in starts from a clean slate.
     */
    fun answered(context: Context) {
        val stored = prefs(context)
        if (stored.getInt(KEY_IGNORED, 0) == 0) return
        stored.edit().putInt(KEY_IGNORED, 0).apply()
    }

    /** The question was delivered and nothing came back. */
    fun noteIgnored(context: Context) {
        val stored = prefs(context)
        stored.edit()
            .putInt(KEY_IGNORED, stored.getInt(KEY_IGNORED, 0) + 1)
            .apply()
    }

    /** False once two in a row went unanswered: stay silent, keep the slot. */
    fun shouldFire(context: Context): Boolean =
        isSet(context) && prefs(context).getInt(KEY_IGNORED, 0) < MAX_IGNORED

    /** Re-arm after a reboot, an app update or the alarm firing. */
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
            // The time stays stored, so the next launch or reboot arms it again.
            try {
                manager.setAndAllowWhileIdle(
                    AlarmManager.RTC_WAKEUP,
                    at,
                    alarmIntent(context),
                )
            } catch (ignored: Exception) {
                // Nothing else to try.
            }
        }
    }

    private fun alarmIntent(context: Context): PendingIntent = PendingIntent.getBroadcast(
        context,
        REQUEST_CODE,
        Intent(context, CheckInReceiver::class.java),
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

package com.sensei.phone.control

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import com.sensei.phone.MainActivity
import com.sensei.phone.memory.MemoryStore
import java.time.Instant
import java.time.ZoneId

/**
 * Questions she asks without being asked.
 *
 * The daily check-in fires on a clock. This fires on *life*: the moment the
 * phone is unlocked, she may already have something waiting — a question built
 * from a fact the user actually gave her ("you said the report was due Friday —
 * how did it go?"), never a generic "how are you".
 *
 * It is deliberately hard to trigger, because an assistant that interrupts is
 * the fastest way to get muted:
 *
 * - **Four hours between questions**, so unlocking twice in an afternoon is
 *   not two interruptions.
 * - **Two a day at most**, and only when a fact exists to ask about.
 * - **Quiet hours** shared with the check-in (9 pm–8 am).
 * - **Two ignored in a row and it stops** until a real turn happens.
 * - **Notification only** — no speaking. Being spoken to on unlock, in public,
 *   is worse than a tinted notification.
 *
 * Off with one sentence: "stop asking me things when I unlock".
 */
object TriggeredQuestions {

    private const val PREFS = "sensei"
    private const val KEY_ENABLED = "triggers_enabled"
    private const val KEY_DAY = "triggers_day"
    private const val KEY_COUNT = "triggers_count"
    private const val KEY_LAST = "triggers_last"
    private const val KEY_IGNORED = "triggers_ignored"

    private const val MAX_PER_DAY = 2
    private const val MIN_GAP_MS = 4 * 60 * 60 * 1000L
    private const val MAX_IGNORED = 2
    private const val MAX_FACT_CHARS = 120

    private const val CHANNEL_ID = "sensei_triggers"
    private const val NOTIFICATION_ID = 4_244

    fun enabled(context: Context): Boolean =
        prefs(context).getBoolean(KEY_ENABLED, true)

    /** "on" / "off" / anything else for status — the tool's whole surface. */
    fun set(context: Context, state: String): String {
        return when (state.trim().lowercase()) {
            "on", "yes", "true", "enable", "start" -> {
                prefs(context).edit()
                    .putBoolean(KEY_ENABLED, true)
                    .putInt(KEY_IGNORED, 0)
                    .apply()
                "I'll ask you something when you pick the phone up — twice a day at most."
            }
            "off", "no", "false", "disable", "stop" -> {
                prefs(context).edit().putBoolean(KEY_ENABLED, false).apply()
                "I'll wait to be asked."
            }
            else -> when {
                !enabled(context) -> "Off — I only ask when you start the conversation."
                prefs(context).getInt(KEY_COUNT, 0) > 0 ->
                    "On — twice a day at most, with at least four hours between them."
                else -> "On — I'll ask something the next time you unlock, if I have something to ask about."
            }
        }
    }

    /** A real turn happened, so the last question was noticed. */
    fun noteAnswered(context: Context) {
        val stored = prefs(context)
        if (stored.getInt(KEY_IGNORED, 0) == 0) return
        stored.edit().putInt(KEY_IGNORED, 0).apply()
    }

    /** Delivered and nothing came back. */
    fun noteIgnored(context: Context) {
        val stored = prefs(context)
        stored.edit().putInt(KEY_IGNORED, stored.getInt(KEY_IGNORED, 0) + 1).apply()
    }

    /**
     * Would a question be welcome right now? No memory read, no notification.
     *
     * Split out from [maybeAsk] so the rules can be exercised without a
     * database, a notification or a clock.
     */
    fun due(context: Context, now: Long = System.currentTimeMillis()): Boolean {
        if (!enabled(context)) return false
        val stored = prefs(context)
        if (stored.getInt(KEY_IGNORED, 0) >= MAX_IGNORED) return false

        val stamp = Instant.ofEpochMilli(now).atZone(ZoneId.systemDefault())
        val minutes = stamp.hour * 60 + stamp.minute
        if (CheckIn.inQuietHours(minutes)) return false

        val day = stamp.toLocalDate().toEpochDay()
        val count = if (stored.getLong(KEY_DAY, Long.MIN_VALUE) == day) {
            stored.getInt(KEY_COUNT, 0)
        } else {
            0
        }
        if (count >= MAX_PER_DAY) return false

        val last = stored.getLong(KEY_LAST, 0L)
        return last <= 0L || now - last >= MIN_GAP_MS
    }

    /**
     * Post a question if memory has something worth asking about.
     *
     * Returns true only when a notification actually went up — a decided "no"
     * must not spend one of the day's two slots.
     */
    fun maybeAsk(context: Context, reason: String): Boolean {
        if (!due(context)) return false
        val memory = MemoryStore(context)
        val facts = try {
            memory.recall("", 6)
        } catch (e: Exception) {
            emptyList()
        } finally {
            memory.close()
        }
        val fact = facts.firstOrNull { it.isNotBlank() }?.trim()
            ?.take(MAX_FACT_CHARS)
            ?: return false

        notify(context, fact)

        val stored = prefs(context)
        val now = System.currentTimeMillis()
        val day = Instant.ofEpochMilli(now).atZone(ZoneId.systemDefault())
            .toLocalDate().toEpochDay()
        val count = if (stored.getLong(KEY_DAY, Long.MIN_VALUE) == day) {
            stored.getInt(KEY_COUNT, 0)
        } else {
            0
        }
        stored.edit()
            .putLong(KEY_DAY, day)
            .putInt(KEY_COUNT, count + 1)
            .putLong(KEY_LAST, now)
            .putString("triggers_reason", reason)
            .apply()
        noteIgnored(context)
        return true
    }

    private fun notify(context: Context, fact: String) {
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
            ?: return
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL_ID, "Questions", NotificationManager.IMPORTANCE_DEFAULT)
                .apply { description = "Things SENSEI asks when you pick the phone up" },
        )

        val open = PendingIntent.getActivity(
            context,
            NOTIFICATION_ID,
            Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        val notification = Notification.Builder(context, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_dialog_info)
            .setContentTitle("SENSEI has a question")
            .setContentText(fact)
            .setStyle(Notification.BigTextStyle().bigText("You told me: $fact How's that going?"))
            .setContentIntent(open)
            .setAutoCancel(true)
            .setWhen(System.currentTimeMillis())
            .setShowWhen(true)
            .build()

        try {
            manager.notify(NOTIFICATION_ID, notification)
        } catch (e: SecurityException) {
            // Notifications denied; nothing else to do, and nothing is lost.
        }
    }

    private fun prefs(context: Context) =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
}

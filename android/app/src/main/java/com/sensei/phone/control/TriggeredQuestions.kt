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
        val stored = prefs(context)
        val stamp = Instant.ofEpochMilli(now).atZone(ZoneId.systemDefault())
        val day = stamp.toLocalDate().toEpochDay()
        val firedToday = if (stored.getLong(KEY_DAY, Long.MIN_VALUE) == day) {
            stored.getInt(KEY_COUNT, 0)
        } else {
            0
        }
        return TriggerRules.due(
            enabled = enabled(context),
            ignored = stored.getInt(KEY_IGNORED, 0),
            firedToday = firedToday,
            lastFiredAt = stored.getLong(KEY_LAST, 0L),
            quietHours = CheckIn.inQuietHours(stamp.hour * 60 + stamp.minute),
            now = now,
        )
    }

    /**
     * Post a question if memory has something worth asking about.
     *
     * Returns true only when a notification actually went up — a decided "no"
     * must not spend one of the day's two slots.
     */
    fun maybeAsk(context: Context, reason: String): Boolean {
        if (!due(context)) return false

        // A meeting that just ended beats a fact from last week: it is the one
        // thing the user is actually still thinking about.
        val meeting = try {
            Agenda(context).justEnded()
        } catch (e: Exception) {
            null
        }

        val fact = if (meeting == null) {
            val memory = MemoryStore(context)
            try {
                memory.recall("", 6).firstOrNull { it.isNotBlank() }
            } catch (e: Exception) {
                null
            } finally {
                memory.close()
            }
        } else {
            null
        }

        val question = TriggerQuestion.from(meeting, fact) ?: return false

        notify(context, question)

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
            .putString("triggers_reason", if (meeting != null) "meeting" else reason)
            .apply()
        noteIgnored(context)
        return true
    }

    private fun notify(context: Context, question: String) {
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
            .setContentText(question)
            .setStyle(Notification.BigTextStyle().bigText(question))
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

/**
 * The sentence she asks, with no Android in sight.
 *
 * A just-ended meeting wins over a stored fact: it's the thing the user is
 * still holding in their head, and "how did the stand-up go?" a quarter of an
 * hour later is worth more than "how's the report going?" for the tenth day.
 * When neither exists she says nothing at all — a generic "how are you" is
 * exactly the notification people mute.
 */
object TriggerQuestion {

    /** Longer than this and the notification is a paragraph, not a question. */
    const val MAX_CHARS = 120

    fun from(meeting: String?, fact: String?): String? {
        val title = meeting?.trim()?.take(MAX_CHARS)
        if (!title.isNullOrBlank()) return "How did \"$title\" go?"

        val remembered = fact?.trim()?.take(MAX_CHARS)
        if (remembered.isNullOrBlank()) return null
        return "You told me: $remembered How's that going?"
    }
}

/**
 * The caps and the clock, with no Android in sight.
 *
 * Pulled out of [TriggeredQuestions] so the rules that keep her quiet can be
 * tested on a plain JVM — no Robolectric, no emulator, no phone. "At most twice
 * a day, four hours apart, never at night, silent after two ignored" is exactly
 * the kind of policy that drifts during a refactor and is invisible until it
 * annoys someone, so it gets tests of its own.
 */
object TriggerRules {

    /** After this many, the day goes quiet — twice is a nudge, three is a pest. */
    const val MAX_PER_DAY = 2

    /** Unlocking twice in an afternoon must not be two interruptions. */
    const val MIN_GAP_MS = 4 * 60 * 60 * 1000L

    /** Two unanswered in a row means the timing is wrong, not the volume. */
    const val MAX_IGNORED = 2

    fun due(
        enabled: Boolean,
        ignored: Int,
        firedToday: Int,
        lastFiredAt: Long,
        quietHours: Boolean,
        now: Long,
    ): Boolean {
        if (!enabled) return false
        if (ignored >= MAX_IGNORED) return false
        if (quietHours) return false
        if (firedToday >= MAX_PER_DAY) return false
        return lastFiredAt <= 0L || now - lastFiredAt >= MIN_GAP_MS
    }
}

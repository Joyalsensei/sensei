package com.sensei.phone.control

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.PowerManager
import com.sensei.phone.MainActivity
import com.sensei.phone.memory.MemoryStore
import com.sensei.phone.voice.PhoneVoice
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch

/**
 * Speaks the daily check-in.
 *
 * Unlike the briefing, this asks nothing of the network: the question is built
 * from a fact already on the phone, so it works with no signal, no key and no
 * quota left. That is the point — the one feature that still feels like her when
 * everything else is offline.
 *
 * The notification goes up first, because a phone in a pocket at 7 pm should
 * still have the question waiting even if the speaker was muted.
 */
class CheckInReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        val pending = goAsync()

        // Two in a row went unanswered: today is a bad time for it, so she says
        // nothing at all rather than nudging again. The slot stays armed, which
        // means tomorrow is automatic.
        if (!CheckIn.shouldFire(context)) {
            CheckIn.reschedule(context)
            pending.finish()
            return
        }

        val wake = try {
            (context.getSystemService(Context.POWER_SERVICE) as? PowerManager)
                ?.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "sensei:checkin")
                ?.apply { acquire(WAKE_LOCK_MS) }
        } catch (e: Exception) {
            null
        }

        notify(context)

        CoroutineScope(Dispatchers.IO).launch {
            val memory = MemoryStore(context)
            val voice = PhoneVoice(context)
            try {
                voice.speakToEnd(question(memory))
            } catch (e: Exception) {
                // The notification is already up; nothing else to recover.
            } finally {
                voice.shutdown()
                memory.close()
                try {
                    wake?.let { if (it.isHeld) it.release() }
                } catch (e: Exception) {
                    // Already released.
                }
                // Counted as ignored until a real turn happens — that's what
                // makes "two in a row" honest instead of optimistic.
                CheckIn.noteIgnored(context)
                CheckIn.reschedule(context)
                pending.finish()
            }
        }
    }

    /**
     * A question about something the user actually said.
     *
     * Deliberately not model-generated: a check-in that costs a request would be
     * the first thing to break when the quota runs out, and it would also be the
     * first thing to invent a fact. This reads memory, and when memory is empty
     * it asks a question that needs no fact at all.
     */
    private suspend fun question(memory: MemoryStore): String {
        val facts = try {
            memory.recall("", 5)
        } catch (e: Exception) {
            emptyList()
        }
        val fact = facts.firstOrNull { it.isNotBlank() }?.trim()?.take(MAX_FACT_CHARS)
        return if (fact.isNullOrBlank()) {
            "Nothing on my list for you today, boss. What's the one thing you want done before it ends?"
        } else {
            "You told me: $fact. How's that going?"
        }
    }

    private fun notify(context: Context) {
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
            ?: return
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL_ID, "Check-ins", NotificationManager.IMPORTANCE_DEFAULT)
                .apply { description = "The daily question you asked SENSEI to ask" },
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
            .setContentText("Open her and tap Talk to answer.")
            .setContentIntent(open)
            .setAutoCancel(true)
            .setWhen(System.currentTimeMillis())
            .setShowWhen(true)
            .build()

        try {
            manager.notify(NOTIFICATION_ID, notification)
        } catch (e: SecurityException) {
            // Notifications denied; the spoken question still happens.
        }
    }

    private companion object {
        const val CHANNEL_ID = "sensei_checkin"
        const val NOTIFICATION_ID = 4_243
        const val WAKE_LOCK_MS = 90_000L
        const val MAX_FACT_CHARS = 140
    }
}

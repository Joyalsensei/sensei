package com.sensei.phone.control

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import com.sensei.phone.MainActivity
import com.sensei.phone.memory.MemoryStore

/**
 * Fires when a reminder is due.
 *
 * A receiver rather than an in-app timer: the reminder has to arrive whether or
 * not SENSEI is still on screen, which is the whole point of setting one.
 *
 * Two things matter here. The channel is re-created because Android silently
 * drops a notification whose channel is missing, and the alarm can outlive the
 * channel. And the row is deleted afterwards, so a reminder that has already
 * fired doesn't come back the next time alarms are re-armed after a reboot.
 */
class ReminderReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        val text = intent.getStringExtra(EXTRA_TEXT)?.trim().orEmpty().ifEmpty { "Reminder" }
        val id = intent.getLongExtra(EXTRA_ID, -1L)
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
            ?: return

        // Android silently drops a notification whose channel doesn't exist,
        // and the channel can be gone (deleted by the user, cleared data) even
        // though the alarm we scheduled survived. Creating it here is cheap and
        // is the difference between ringing and vanishing.
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL_ID, "Reminders", NotificationManager.IMPORTANCE_HIGH)
                .apply {
                    description = "Reminders you asked SENSEI to keep"
                    enableVibration(true)
                    vibrationPattern = longArrayOf(0, 400, 200, 400)
                },
        )

        val open = PendingIntent.getActivity(
            context,
            id.toInt().coerceAtLeast(0),
            Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        val notification = Notification.Builder(context, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_popup_reminder)
            .setContentTitle("SENSEI reminder")
            .setContentText(text)
            .setStyle(Notification.BigTextStyle().bigText(text))
            .setContentIntent(open)
            .setAutoCancel(true)
            .setWhen(System.currentTimeMillis())
            .setShowWhen(true)
            .build()

        try {
            manager.notify(id.takeIf { it > 0 }?.toInt() ?: text.hashCode(), notification)
        } catch (e: SecurityException) {
            // Notifications were denied at the app level; nothing to do here,
            // and crashing a receiver over it would be worse than silence.
        }

        // Once it has rung it is no longer pending, whatever happened above.
        if (id > 0) {
            val memory = MemoryStore(context)
            try {
                memory.deleteReminder(id)
            } catch (e: Exception) {
                // A stale row is harmless: it is past, so it won't be re-armed
                // as pending and gets pruned on the next read.
            } finally {
                memory.close()
            }
        }
    }

    companion object {
        const val CHANNEL_ID = "sensei_reminders"
        const val EXTRA_TEXT = "text"
        const val EXTRA_ID = "reminder_id"
    }
}

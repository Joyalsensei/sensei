package com.sensei.phone.control

import android.app.Notification
import android.app.NotificationManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/**
 * Fires when a reminder is due.
 *
 * A receiver rather than an in-app timer: the reminder has to arrive whether or
 * not SENSEI is still on screen, which is the whole point of setting one.
 */
class ReminderReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        val text = intent.getStringExtra(EXTRA_TEXT)?.trim().orEmpty().ifEmpty { "Reminder" }
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
            ?: return

        val notification = Notification.Builder(context, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_popup_reminder)
            .setContentTitle("SENSEI reminder")
            .setContentText(text)
            .setStyle(Notification.BigTextStyle().bigText(text))
            .setAutoCancel(true)
            .build()

        try {
            manager.notify(text.hashCode(), notification)
        } catch (e: SecurityException) {
            // Notifications were denied at the app level; nothing to do here,
            // and crashing a receiver over it would be worse than silence.
        }
    }

    companion object {
        const val CHANNEL_ID = "sensei_reminders"
        const val EXTRA_TEXT = "text"
    }
}

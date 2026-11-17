package com.sensei.phone.control

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import com.sensei.phone.memory.MemoryStore

/**
 * Puts reminders back after the phone restarts or SENSEI is updated.
 *
 * Android drops every scheduled alarm on reboot, and an app update does the
 * same. Without this, a reminder set yesterday simply never arrives — with no
 * notification and nothing in the app to explain it, which is indistinguishable
 * from the app being broken. The reminders themselves live in SQLite, so they
 * can always be re-armed.
 */
class BootReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        val action = intent.action ?: return
        if (action != Intent.ACTION_BOOT_COMPLETED &&
            action != Intent.ACTION_MY_PACKAGE_REPLACED &&
            action != Intent.ACTION_TIME_CHANGED &&
            action != Intent.ACTION_TIMEZONE_CHANGED
        ) {
            return
        }
        // A receiver gets a few seconds at most; opening the store is small.
        val memory = MemoryStore(context)
        try {
            Scheduler(context, memory).rescheduleAll()
            // The daily briefing is an alarm too, and Android drops it on the
            // same events; without this it would stop arriving after a reboot.
            Briefing.reschedule(context)
            // Same for the daily check-in: an appointment she has to keep with
            // the user, so it can't be the thing that quietly forgets.
            CheckIn.reschedule(context)
        } catch (e: Exception) {
            // Nothing to recover — the reminders stay in the table and are
            // re-armed on the next launch.
        } finally {
            memory.close()
        }
    }
}

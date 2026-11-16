package com.sensei.phone.control

import android.app.NotificationManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.PowerManager
import android.provider.AlarmClock
import android.provider.CalendarContract

/**
 * Can this phone actually do what she promised?
 *
 * Written because "she said she set it and nothing rang" is impossible to debug
 * from the outside: the request may have been dropped by the clock app, the
 * notification permission may be off, or another app may be invisible to her.
 * Each of those looks identical to the user. So she can be asked to check
 * herself and say which link is broken, in one sentence, out loud.
 *
 * Every probe answers a question the tools genuinely depend on:
 * [canHandle] mirrors whether `startActivity` has a target, the alarm probes
 * matter because that is what a silent alarm request is refused for, and the
 * launcher count is the package-visibility check behind `open_app`.
 */
class SelfCheck(private val context: Context) {

    fun report(): String {
        val checks = mutableListOf<String>()

        checks += "version ${versionName()}"
        checks += if (notificationsOn()) "notifications allowed" else "notifications blocked"
        checks += "clock app for alarms: ${yesNo(canHandle(Intent(AlarmClock.ACTION_SET_ALARM)))}"
        checks += "clock app for timers: ${yesNo(canHandle(Intent(AlarmClock.ACTION_SET_TIMER)))}"
        checks += "calendar app: ${yesNo(canHandle(Intent(Intent.ACTION_INSERT)
            .setData(CalendarContract.Events.CONTENT_URI)))}"
        checks += if (canReadCalendar()) "calendar readable" else "calendar not readable"

        val apps = launcherCount()
        checks += if (apps == 0) {
            "she can see no installed apps at all, so opening one can't work"
        } else {
            "$apps apps visible to her"
        }

        // Reminders now use the system alarm-clock path, which needs no
        // permission, so what can still silence one is the channel itself.
        checks += if (reminderChannelOn()) "reminder channel on" else "reminder channel off in settings"
        checks += if (canWriteCalendar()) "calendar writable" else "calendar not writable"
        checks += if (ignoringBattery()) "battery: unrestricted" else "battery: may delay reminders"

        return checks.joinToString("; ") + "."
    }

    private fun versionName(): String = try {
        context.packageManager.getPackageInfo(context.packageName, 0).versionName ?: "unknown"
    } catch (e: Exception) {
        "unknown"
    }

    private fun yesNo(value: Boolean): String = if (value) "yes" else "no"

    /** Whether anything on the phone would open this intent. */
    private fun canHandle(intent: Intent): Boolean = try {
        context.packageManager.queryIntentActivities(intent, 0).isNotEmpty()
    } catch (e: Exception) {
        false
    }

    /** Everything the launcher shows — zero means package visibility is broken. */
    private fun launcherCount(): Int = try {
        val launcher = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        context.packageManager
            .queryIntentActivities(launcher, PackageManager.MATCH_ALL)
            .map { it.activityInfo?.packageName }
            .distinct()
            .size
    } catch (e: Exception) {
        0
    }

    private fun canReadCalendar(): Boolean = try {
        context.checkSelfPermission(android.Manifest.permission.READ_CALENDAR) ==
            PackageManager.PERMISSION_GRANTED
    } catch (e: Exception) {
        false
    }

    private fun notificationsOn(): Boolean {
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
            ?: return false
        return manager.areNotificationsEnabled()
    }

    private fun reminderChannelOn(): Boolean {
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
            ?: return false
        val channel = manager.getNotificationChannel(ReminderReceiver.CHANNEL_ID) ?: return false
        return channel.importance != NotificationManager.IMPORTANCE_NONE
    }

    private fun canWriteCalendar(): Boolean = try {
        context.checkSelfPermission(android.Manifest.permission.WRITE_CALENDAR) ==
            PackageManager.PERMISSION_GRANTED
    } catch (e: Exception) {
        false
    }

    private fun ignoringBattery(): Boolean {
        val manager = context.getSystemService(Context.POWER_SERVICE) as? PowerManager
            ?: return false
        return manager.isIgnoringBatteryOptimizations(context.packageName)
    }
}

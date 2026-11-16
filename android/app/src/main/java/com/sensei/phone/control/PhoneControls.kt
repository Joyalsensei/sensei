package com.sensei.phone.control

import android.Manifest
import android.content.Context
import android.content.Intent
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager
import android.media.AudioManager
import android.net.Uri
import android.provider.ContactsContract
import android.provider.Settings
import android.view.KeyEvent

/**
 * The handful of phone controls SENSEI is allowed to touch.
 *
 * Kept apart from [com.sensei.phone.brain.ToolRegistry] so the risky part — the
 * actual system calls — is in one place and every entry point validates its own
 * arguments. Nothing here reads user data; it only presses buttons the user
 * could press.
 */
class PhoneControls(private val context: Context) {

    private val audio: AudioManager? =
        context.getSystemService(Context.AUDIO_SERVICE) as? AudioManager

    private var torchOn = false

    /**
     * Volume as the user thinks of it: 0-100, or a direction.
     *
     * Music stream rather than ring, because "turn it up" while something is
     * playing means the thing that is playing.
     */
    fun setVolume(command: String): String {
        val manager = audio ?: return "This phone won't let me change the volume."
        val wanted = command.trim().lowercase()
        return try {
            when (wanted) {
                "up", "louder", "higher" -> {
                    manager.adjustStreamVolume(AudioManager.STREAM_MUSIC, AudioManager.ADJUST_RAISE, 0)
                    "Louder."
                }
                "down", "quieter", "lower" -> {
                    manager.adjustStreamVolume(AudioManager.STREAM_MUSIC, AudioManager.ADJUST_LOWER, 0)
                    "Quieter."
                }
                "mute", "silent", "off" -> {
                    manager.setStreamVolume(AudioManager.STREAM_MUSIC, 0, 0)
                    "Muted."
                }
                "max", "full", "loudest" -> {
                    val max = manager.getStreamMaxVolume(AudioManager.STREAM_MUSIC)
                    manager.setStreamVolume(AudioManager.STREAM_MUSIC, max, 0)
                    "Volume at maximum."
                }
                else -> {
                    val percent = wanted.filter { it.isDigit() }.toIntOrNull()
                        ?: return "Tell me a number from 0 to 100, or say up, down, mute or max."
                    val max = manager.getStreamMaxVolume(AudioManager.STREAM_MUSIC)
                    val level = percent.coerceIn(0, 100)
                    // Round to the nearest step the stream actually has, so 40%
                    // doesn't silently become 33% with no explanation.
                    val step = (level * max + 50) / 100
                    manager.setStreamVolume(AudioManager.STREAM_MUSIC, step, 0)
                    "Volume set to $level percent."
                }
            }
        } catch (e: SecurityException) {
            "Android blocked the volume change — is Do Not Disturb on?"
        }
    }

    /** Play/pause, skip, stop — whatever is currently playing hears it. */
    fun media(action: String): String {
        val manager = audio ?: return "This phone won't let me control playback."
        val key = when (action.trim().lowercase()) {
            "play", "pause", "resume", "play_pause", "toggle", "" ->
                KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE
            "next", "skip" -> KeyEvent.KEYCODE_MEDIA_NEXT
            "previous", "prev", "back" -> KeyEvent.KEYCODE_MEDIA_PREVIOUS
            "stop" -> KeyEvent.KEYCODE_MEDIA_STOP
            else -> return "I know play, pause, next, previous and stop."
        }
        manager.dispatchMediaKeyEvent(KeyEvent(KeyEvent.ACTION_DOWN, key))
        manager.dispatchMediaKeyEvent(KeyEvent(KeyEvent.ACTION_UP, key))
        return when (key) {
            KeyEvent.KEYCODE_MEDIA_NEXT -> "Skipped to the next track."
            KeyEvent.KEYCODE_MEDIA_PREVIOUS -> "Went back a track."
            KeyEvent.KEYCODE_MEDIA_STOP -> "Stopped playback."
            else -> "Toggled playback."
        }
    }

    /**
     * Torch without opening the camera. No CAMERA permission is needed for this
     * since Android 6, and asking for one would be a scary prompt for a lamp.
     */
    fun setTorch(state: String): String {
        val manager = context.getSystemService(Context.CAMERA_SERVICE) as? CameraManager
            ?: return "This phone has no camera service."
        val on = when (state.trim().lowercase()) {
            "on", "true", "yes" -> true
            "off", "false", "no" -> false
            "toggle", "" -> !torchOn
            else -> return "Say on, off or toggle."
        }
        return try {
            val id = manager.cameraIdList.firstOrNull { camera ->
                manager.getCameraCharacteristics(camera)
                    .get(CameraCharacteristics.FLASH_INFO_AVAILABLE) == true
            } ?: return "This phone has no flashlight."
            manager.setTorchMode(id, on)
            torchOn = on
            if (on) "Flashlight on." else "Flashlight off."
        } catch (e: Exception) {
            // Usually the camera is already open in another app.
            "I couldn't reach the flashlight — another app may be using the camera."
        }
    }

    /** A short whitelist of settings pages, each one a real Settings action. */
    fun openSettings(page: String): String {
        val wanted = page.trim().lowercase()
        // SENSEI's own notification switches are the one page she may need to
        // send the user to on purpose: reminders are only as loud as this.
        if (wanted.contains("notification")) {
            val own = Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                .putExtra(Settings.EXTRA_APP_PACKAGE, context.packageName)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            return if (launch(own)) {
                "Opened my notification settings — turn notifications on, and keep the " +
                    "Reminders channel loud."
            } else {
                "There's no notification settings screen here."
            }
        }
        val (action, label) = when (page.trim().lowercase()) {
            "", "settings", "main" -> Settings.ACTION_SETTINGS to "Settings"
            "wifi", "wi-fi", "wireless", "network" -> Settings.ACTION_WIFI_SETTINGS to "Wi-Fi"
            "bluetooth" -> Settings.ACTION_BLUETOOTH_SETTINGS to "Bluetooth"
            "display", "screen", "brightness" -> Settings.ACTION_DISPLAY_SETTINGS to "Display"
            "sound", "audio", "volume" -> Settings.ACTION_SOUND_SETTINGS to "Sound"
            "battery", "power" -> Settings.ACTION_BATTERY_SAVER_SETTINGS to "Battery saver"
            "apps", "applications", "app" -> Settings.ACTION_APPLICATION_SETTINGS to "Apps"
            "location", "gps" -> Settings.ACTION_LOCATION_SOURCE_SETTINGS to "Location"
            "data", "mobile data", "sim" -> Settings.ACTION_DATA_ROAMING_SETTINGS to "Mobile data"
            "storage" -> Settings.ACTION_INTERNAL_STORAGE_SETTINGS to "Storage"
            else -> return "I don't know a '$page' page. I can open Wi-Fi, Bluetooth, display, " +
                "sound, battery, apps, location, data or storage."
        }
        // startActivity from a non-Activity context needs the task flag.
        if (!launch(Intent(action).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))) {
            return "There's no settings app that opens $label."
        }
        return "Opened $label settings."
    }

    /**
     * Place a call, or get as close as the permissions allow.
     *
     * Three tiers, and she says which one she used: a plain number dials
     * straight away; a name needs READ_CONTACTS to become a number; and
     * CALL_PHONE is what turns "open the dialer with the number" into an actual
     * call. Denied permissions degrade to the next tier down instead of failing,
     * so "call Jo" still ends with Jo's number on screen.
     */
    fun call(who: String): String {
        val wanted = who.trim()
        if (wanted.isEmpty()) return "Who should I call?"

        val looksLikeNumber = wanted.count { it.isLetter() } == 0 && wanted.count { it.isDigit() } >= 3
        val number = if (looksLikeNumber) {
            wanted.filter { it == '+' || it.isDigit() }
        } else {
            if (!hasPermission(Manifest.permission.READ_CONTACTS)) {
                return "I can't see your contacts — allow Contacts for SENSEI, " +
                    "or tell me the number and I'll dial it."
            }
            findNumber(wanted)
                ?: return "I couldn't find $wanted in your contacts. Tell me the number if " +
                    "I should dial it."
        }

        val uri = Uri.parse("tel:" + Uri.encode(number))
        if (hasPermission(Manifest.permission.CALL_PHONE)) {
            if (launch(Intent(Intent.ACTION_CALL, uri).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))) {
                return "Calling $who."
            }
        }
        if (launch(Intent(Intent.ACTION_DIAL, uri).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))) {
            return "$number is on screen — tap the green button to call $who."
        }
        return "There's no phone app here to call with."
    }

    /** First contact whose display name matches, preferring a prefix match. */
    private fun findNumber(name: String): String? {
        val columns = arrayOf(
            ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME,
            ContactsContract.CommonDataKinds.Phone.NUMBER,
        )
        val uri = ContactsContract.CommonDataKinds.Phone.CONTENT_URI
        return try {
            val rows = mutableListOf<Pair<String, String>>()
            context.contentResolver.query(
                uri,
                columns,
                "${ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME} LIKE ?",
                arrayOf("%$name%"),
                null,
            )?.use { cursor ->
                while (cursor.moveToNext()) {
                    val label = cursor.getString(0) ?: continue
                    val number = cursor.getString(1) ?: continue
                    rows += label to number
                }
            }
            val wanted = name.lowercase()
            rows.firstOrNull { it.first.lowercase() == wanted }?.second
                ?: rows.firstOrNull { it.first.lowercase().startsWith(wanted) }?.second
                ?: rows.firstOrNull()?.second
        } catch (e: SecurityException) {
            null
        }
    }

    private fun hasPermission(permission: String): Boolean = try {
        context.checkSelfPermission(permission) == android.content.pm.PackageManager.PERMISSION_GRANTED
    } catch (e: Exception) {
        false
    }

    /**
     * Turn-by-turn when a maps app is installed, otherwise a map view of the
     * place. Two intents rather than one because `google.navigation:` is the
     * only way to start actual navigation, and it only exists on Google Maps.
     */
    fun directions(destination: String): String {
        val place = destination.trim().ifBlank { return "Where do you want to go?" }
        val encoded = Uri.encode(place)

        val navigate = Intent(Intent.ACTION_VIEW, Uri.parse("google.navigation:q=$encoded"))
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        if (launch(navigate)) return "Starting directions to $place."

        val map = Intent(Intent.ACTION_VIEW, Uri.parse("geo:0,0?q=$encoded"))
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        if (launch(map)) return "Opened $place on the map."

        return "There's no maps app here to navigate with."
    }

    private fun launch(intent: Intent): Boolean = try {
        context.startActivity(intent)
        true
    } catch (e: Exception) {
        false
    }
}

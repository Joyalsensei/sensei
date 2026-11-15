package com.sensei.phone.control

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.BatteryManager
import android.os.Environment
import android.os.StatFs
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import java.net.URLEncoder
import java.util.Locale
import java.util.concurrent.TimeUnit

/**
 * Questions about the world and about the phone itself.
 *
 * Weather uses two keyless, free services (Open-Meteo for the forecast, ipwho.is
 * for "where am I") so nothing has to be signed up for or rotated. Location
 * comes from the network's idea of where the phone is — city-level, which is
 * exactly the accuracy a weather answer needs — because asking for location
 * permission just to say "it's 27 degrees" would be a bad trade.
 */
class Info(private val context: Context) {

    private val http = OkHttpClient.Builder()
        .connectTimeout(CONNECT_TIMEOUT_S, TimeUnit.SECONDS)
        .readTimeout(READ_TIMEOUT_S, TimeUnit.SECONDS)
        .build()

    // ── Weather ──────────────────────────────────────────────────────────────

    suspend fun weather(place: String): String = withContext(Dispatchers.IO) {
        val where = place.trim()
        // The elvis has to cover both branches, or spot stays nullable.
        val spot = (if (where.isEmpty()) whereAmI() else geocode(where))
            ?: return@withContext if (where.isEmpty()) {
                "I couldn't work out where this phone is — name the city and I'll check."
            } else {
                "I couldn't find a place called '$where'."
            }

        val body = try {
            fetch(
                "https://api.open-meteo.com/v1/forecast?latitude=${spot.lat}&longitude=${spot.lon}" +
                    "&current=temperature_2m,apparent_temperature,relative_humidity_2m," +
                    "precipitation,weather_code,wind_speed_10m" +
                    "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max" +
                    "&timezone=auto&forecast_days=1",
            )
        } catch (e: Exception) {
            return@withContext "I couldn't reach the weather service — is the phone online?"
        }

        val current = body.optJSONObject("current")
            ?: return@withContext "The weather service sent something I couldn't read."
        val daily = body.optJSONObject("daily")

        // Rounding only at the end, and never over a missing value: rounding
        // NaN would happily announce "0 degrees".
        val temp = current.roundedInt("temperature_2m")
        val feels = current.roundedInt("apparent_temperature")
        val code = current.optInt("weather_code", -1)
        val high = daily?.optJSONArray("temperature_2m_max")?.firstRoundedInt()
        val low = daily?.optJSONArray("temperature_2m_min")?.firstRoundedInt()
        val rain = daily?.optJSONArray("precipitation_probability_max")?.optInt(0, -1) ?: -1

        val out = StringBuilder()
        out.append(
            if (temp != null) "It's $temp degrees in ${spot.label}" else "Here's ${spot.label}",
        )
        if (temp != null && feels != null && feels != temp) out.append(", feels like $feels")
        out.append(". ")

        val sky = describe(code)
        if (sky.isNotEmpty()) out.append(sky.replaceFirstChar { it.uppercase() }).append(". ")

        if (high != null && low != null) out.append("Today $low to $high. ")
        if (rain in 30..100) out.append("$rain percent chance of rain.")

        out.toString().trim()
    }

    /** Network-level location: no permission, city-level accuracy. */
    private fun whereAmI(): Spot? = try {
        val json = fetch("https://ipwho.is/")
        if (json.optBoolean("success", false) && json.has("latitude")) {
            val label = listOf(json.optString("city"), json.optString("region"))
                .filter { it.isNotBlank() }
                .distinct()
                .joinToString(", ")
            Spot(
                lat = json.optDouble("latitude"),
                lon = json.optDouble("longitude"),
                label = label.ifBlank { json.optString("country", "here") },
            )
        } else {
            null
        }
    } catch (e: Exception) {
        null
    }

    private fun geocode(place: String): Spot? = try {
        val query = URLEncoder.encode(place, "UTF-8")
        val first = fetch(
            "https://geocoding-api.open-meteo.com/v1/search?name=$query&count=1&language=en",
        ).optJSONArray("results")?.optJSONObject(0)
        if (first == null) {
            null
        } else {
            Spot(
                lat = first.optDouble("latitude"),
                lon = first.optDouble("longitude"),
                label = listOf(first.optString("name"), first.optString("country"))
                    .filter { it.isNotBlank() }
                    .distinct()
                    .joinToString(", "),
            )
        }
    } catch (e: Exception) {
        null
    }

    private fun fetch(url: String): JSONObject {
        val request = Request.Builder().url(url).header("User-Agent", "sensei-phone").build()
        http.newCall(request).execute().use { response ->
            val text = response.body?.string().orEmpty()
            if (!response.isSuccessful) throw IllegalStateException("HTTP ${response.code}")
            return JSONObject(text)
        }
    }

    /** WMO weather codes, in the words someone would actually say. */
    private fun describe(code: Int): String = when (code) {
        0 -> "clear skies"
        1, 2 -> "mostly clear"
        3 -> "overcast"
        45, 48 -> "foggy"
        in 51..57 -> "drizzling"
        in 61..67 -> "raining"
        in 71..77, in 85..86 -> "snowing"
        in 80..82 -> "showers"
        in 95..99 -> "thunderstorms"
        else -> ""
    }

    private fun JSONObject.roundedInt(name: String): Int? {
        if (!has(name) || isNull(name)) return null
        val value = optDouble(name, Double.NaN)
        return if (value.isNaN()) null else Math.round(value).toInt()
    }

    private fun JSONArray.firstRoundedInt(): Int? {
        if (length() == 0) return null
        val value = optDouble(0, Double.NaN)
        return if (value.isNaN()) null else Math.round(value).toInt()
    }

    // ── The phone itself ─────────────────────────────────────────────────────

    fun deviceStatus(topic: String): String {
        val want = topic.trim().lowercase(Locale.US)
        val parts = mutableListOf<String>()

        val everything = want.isEmpty() || want == "all" || want == "status"
        if (everything || want.contains("batt") || want.contains("charge")) {
            parts += batteryLine()
        }
        if (everything || want.contains("stor") || want.contains("space") || want.contains("disk")) {
            parts += storageLine()
        }
        if (everything || want.contains("net") || want.contains("wifi") ||
            want.contains("internet") || want.contains("connect") || want.contains("data")
        ) {
            parts += networkLine()
        }

        if (parts.isEmpty()) return "I can check the battery, storage or the network."
        return parts.joinToString(" ")
    }

    private fun batteryLine(): String {
        val battery = context.getSystemService(Context.BATTERY_SERVICE) as? BatteryManager
            ?: return "I can't read the battery on this phone."
        val percent = battery.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)
        if (percent < 0) return "I can't read the battery right now."
        val charging = if (battery.isCharging) " and charging" else ""
        return "Battery is $percent percent$charging."
    }

    private fun storageLine(): String = try {
        val stat = StatFs(Environment.getDataDirectory().path)
        val freeGb = stat.availableBytes / 1_000_000_000.0
        val totalGb = stat.totalBytes / 1_000_000_000.0
        "Storage: ${oneDecimal(freeGb)} GB free of ${oneDecimal(totalGb)}."
    } catch (e: Exception) {
        "I can't read storage on this phone."
    }

    private fun networkLine(): String {
        val manager = context.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
            ?: return "I can't read the network state."
        val caps = manager.activeNetwork?.let { manager.getNetworkCapabilities(it) }
            ?: return "The phone isn't connected to anything right now."
        val kind = when {
            caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) -> "Wi-Fi"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) -> "mobile data"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) -> "ethernet"
            else -> "a network"
        }
        val online = if (caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)) {
            "with internet"
        } else {
            "but there's no internet on it"
        }
        return "You're on $kind, $online."
    }

    private fun oneDecimal(value: Double): String = String.format(Locale.US, "%.1f", value)

    private data class Spot(val lat: Double, val lon: Double, val label: String)

    private companion object {
        const val CONNECT_TIMEOUT_S = 6L
        const val READ_TIMEOUT_S = 10L
    }
}

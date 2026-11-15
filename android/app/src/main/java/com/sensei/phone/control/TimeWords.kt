package com.sensei.phone.control

import java.util.Calendar
import java.util.Locale

/**
 * Turning what the user said into a point in time.
 *
 * Shared by alarms, timers, reminders and calendar events. These rules are
 * subtle — "at 5pm" is a clock time, not a five-minute duration — and they were
 * got wrong once already, so they live in one place instead of being re-derived
 * per feature.
 */
object TimeWords {

    /** "7:30 am", "7am", "19:45", "6.30 am", "noon", "midnight". */
    fun parseClock(raw: String): Pair<Int, Int>? {
        val text = raw.lowercase(Locale.US)
            .replace("o'clock", "")
            .replace(Regex("\\bat\\b"), " ")
            .trim()
        if (text.contains("noon")) return 12 to 0
        if (text.contains("midnight")) return 0 to 0

        CLOCK.find(text)?.let { match ->
            val minute = match.groupValues[2].toIntOrNull() ?: return null
            val hour = to24(match.groupValues[1].toIntOrNull() ?: return null, match.groupValues[3])
                ?: return null
            if (minute !in 0..59) return null
            return hour to minute
        }
        HOUR.find(text)?.let { match ->
            val hour = to24(match.groupValues[1].toIntOrNull() ?: return null, match.groupValues[2])
                ?: return null
            return hour to 0
        }
        return null
    }

    /**
     * Seconds, from "10 minutes", "1 hour 30 minutes", "90s", or a bare "10".
     *
     * A colon means a clock time ("7:30"), not a duration, so that is rejected
     * here. A bare number is minutes only when the text holds nothing else —
     * otherwise "at 5pm" would read as five minutes.
     */
    fun parseDuration(raw: String): Long? {
        val text = raw.lowercase(Locale.US)
            .replace("an hour", "1 hour")
            .replace("a minute", "1 minute")
        if (text.contains(':')) return null

        var total = 0.0
        var found = false
        for (match in DURATION.findAll(text)) {
            val value = match.groupValues[1].toDoubleOrNull() ?: continue
            total += when (match.groupValues[2].first()) {
                'h' -> value * 3600
                'm' -> value * 60
                else -> value
            }
            found = true
        }
        if (found) return total.toLong().takeIf { it > 0 }

        val bare = text.replace(Regex("\\b(for|in|a|an|the)\\b"), " ").trim()
        if (bare.isEmpty() || bare.any { !it.isDigit() }) return null
        return (bare.toLongOrNull()?.times(60))?.takeIf { it > 0 }
    }

    /** Clock time today, or tomorrow when it has already passed. */
    fun nextOccurrence(clock: Pair<Int, Int>): Long {
        val at = Calendar.getInstance().apply {
            set(Calendar.HOUR_OF_DAY, clock.first)
            set(Calendar.MINUTE, clock.second)
            set(Calendar.SECOND, 0)
            set(Calendar.MILLISECOND, 0)
        }
        if (at.timeInMillis <= System.currentTimeMillis()) at.add(Calendar.DAY_OF_YEAR, 1)
        return at.timeInMillis
    }

    /**
     * "in 20 minutes" → now + 20m; "at 5pm" → the next 5pm; "friday at 1pm" →
     * the coming Friday. Null when no time can be read at all.
     */
    fun resolve(whenText: String): Long? {
        parseDuration(whenText)?.let { return System.currentTimeMillis() + it * 1000L }
        val clock = parseClock(whenText) ?: return null
        val text = whenText.lowercase(Locale.US)
        val now = System.currentTimeMillis()

        val at = Calendar.getInstance().apply {
            set(Calendar.HOUR_OF_DAY, clock.first)
            set(Calendar.MINUTE, clock.second)
            set(Calendar.SECOND, 0)
            set(Calendar.MILLISECOND, 0)
        }

        val weekday = WEEKDAYS.indexOfFirst { text.contains(it) }
        when {
            text.contains("tomorrow") -> at.add(Calendar.DAY_OF_YEAR, 1)
            weekday >= 0 -> {
                // Calendar counts Sunday as 1, and so does this list.
                var delta = (weekday + 1 - at.get(Calendar.DAY_OF_WEEK) + 7) % 7
                // "Friday at 1pm" said on Friday afternoon means next Friday.
                if (delta == 0 && at.timeInMillis <= now) delta = 7
                at.add(Calendar.DAY_OF_YEAR, delta)
            }
            at.timeInMillis <= now -> at.add(Calendar.DAY_OF_YEAR, 1)
        }
        return at.timeInMillis
    }

    fun clockLabel(hour: Int, minute: Int): String {
        val suffix = if (hour < 12) "am" else "pm"
        val display = when {
            hour == 0 -> 12
            hour > 12 -> hour - 12
            else -> hour
        }
        return if (minute == 0) "$display$suffix"
        else "$display:${minute.toString().padStart(2, '0')}$suffix"
    }

    fun humanDuration(seconds: Long): String {
        val parts = buildList {
            val hours = seconds / 3600
            val minutes = (seconds % 3600) / 60
            val secs = seconds % 60
            if (hours > 0) add("$hours hour${plural(hours)}")
            if (minutes > 0) add("$minutes minute${plural(minutes)}")
            if (secs > 0) add("$secs second${plural(secs)}")
        }
        return parts.joinToString(" ")
    }

    /**
     * The hour in text like "tomorrow at 4" — ambiguous, since there's no
     * am/pm. Null when there is nothing ambiguous to ask about.
     *
     * Guessing here is how an assistant books a 4am dentist appointment, so the
     * callers ask instead.
     */
    fun bareHour(raw: String): Int? {
        val text = raw.lowercase(Locale.US)
        if (text.contains("am") || text.contains("pm")) return null
        if (text.contains("noon") || text.contains("midnight")) return null
        if (text.contains(':')) return null
        return BARE_HOUR.find(text)?.groupValues?.get(1)?.toIntOrNull()
    }

    private fun plural(count: Long): String = if (count == 1L) "" else "s"

    private fun to24(hour: Int, ampm: String): Int? {
        if (ampm.isEmpty()) return hour.takeIf { it in 0..23 }
        if (hour !in 1..12) return null
        return when (ampm) {
            "am" -> if (hour == 12) 0 else hour
            else -> if (hour == 12) 12 else hour + 12
        }
    }

    /** Sunday first, to match java.util.Calendar's DAY_OF_WEEK. */
    private val WEEKDAYS = listOf(
        "sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
    )

    private val BARE_HOUR = Regex("""\b(1[0-2]|[1-9])\b""")

    private val CLOCK = Regex("""(\d{1,2})[:.](\d{2})\s*(am|pm)?""")
    private val HOUR = Regex("""(\d{1,2})\s*(am|pm)""")
    private val DURATION = Regex("""(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b""")
}

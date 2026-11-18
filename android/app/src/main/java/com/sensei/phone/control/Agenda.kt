package com.sensei.phone.control

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.provider.CalendarContract
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter

/**
 * What is actually on the calendar.
 *
 * The phone could put an event *in* the calendar from the start but could not
 * say what was already there, which is the half of a calendar a personal
 * assistant is asked about most. Reading uses [CalendarContract.Instances]
 * rather than the events table: instances are the expanded occurrences, so a
 * weekly stand-up shows up on the right day instead of once at its start.
 *
 * READ_CALENDAR is asked for at launch (a prompt at question time would arrive
 * after the answer), and a refusal is reported as a refusal — never as an empty
 * day. "Nothing on today" and "I can't see your calendar" are very different
 * sentences to hear before you skip a meeting.
 */
class Agenda(private val context: Context) {

    private val whenFormat = DateTimeFormatter.ofPattern("h:mm a")
    private val dateFormat = DateTimeFormatter.ofPattern("EEE d MMM")

    fun whatsOn(range: String): String {
        if (!hasCalendarAccess()) {
            return "I can't see your calendar — allow Calendar for SENSEI in the app " +
                "settings, then ask me again."
        }

        val zone = ZoneId.systemDefault()
        val today = LocalDate.now()
        val wanted = range.trim().lowercase()
        val weekdays = listOf(
            "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
        )
        val weekday = weekdays.indexOfFirst { wanted.contains(it) }
        val (from, to, label) = when {
            wanted.isEmpty() || wanted.contains("today") || wanted == "now" || wanted == "tonight" ->
                Triple(today, today, "today")
            wanted.contains("tomorrow") -> {
                val day = today.plusDays(1)
                Triple(day, day, "tomorrow")
            }
            wanted.contains("week") || wanted.contains("7 days") ->
                Triple(today, today.plusDays(6), "the week ahead")
            // "what's on Monday" means the coming Monday, not last week's.
            weekday >= 0 -> {
                val target = java.time.DayOfWeek.of(weekday + 1)
                val delta = ((target.value - today.dayOfWeek.value) + 7) % 7
                val day = today.plusDays(delta.toLong())
                Triple(day, day, day.format(dateFormat))
            }
            else -> Triple(today, today, "today")
        }

        val begin = from.atStartOfDay(zone).toInstant().toEpochMilli()
        val end = to.plusDays(1).atStartOfDay(zone).toInstant().toEpochMilli()
        val events = query(begin, end)
            ?: return "Your calendar app didn't answer — try again in a moment."

        if (events.isEmpty()) return "Nothing on your calendar $label, boss."

        val lines = events.take(MAX_EVENTS).map { event ->
            val whenText = if (event.allDay) {
                "All day"
            } else {
                LocalDateTime.ofInstant(java.time.Instant.ofEpochMilli(event.begin), zone)
                    .format(whenFormat)
            }
            val day = if (from == to) "" else
                LocalDateTime.ofInstant(java.time.Instant.ofEpochMilli(event.begin), zone)
                    .format(dateFormat) + " "
            val where = if (event.location.isNullOrBlank()) "" else " at ${event.location}"
            "- $day$whenText: ${event.title}$where"
        }
        val more = if (events.size > MAX_EVENTS) "\n(and ${events.size - MAX_EVENTS} more)" else ""
        return "On your calendar $label:\n" + lines.joinToString("\n") + more
    }

    /**
     * The meeting that just ended, if one ended within [windowMinutes].
     *
     * Used by the unlock question: asking "how did the stand-up go?" ten
     * minutes after it finished is worth more than asking about a fact from
     * last week. All-day entries are ignored — a birthday hasn't "ended", and
     * a question about it at 9 am reads like a robot. Silent (null) when the
     * calendar hasn't been granted, because the trigger must never turn a
     * missing permission into a notification that says nothing.
     */
    fun justEnded(
        now: Long = System.currentTimeMillis(),
        windowMinutes: Long = JUST_ENDED_WINDOW_MIN,
    ): String? {
        if (!hasCalendarAccess()) return null
        val window = windowMinutes.coerceIn(1L, 180L) * 60_000L
        val from = now - window
        val events = query(from, now) ?: return null
        return events
            .filter { !it.allDay && it.end in from..now && it.title.isNotBlank() }
            .maxByOrNull { it.end }
            ?.title
    }

    /** Events between [begin] and [end] in millis, or null if the query failed. */
    private fun query(begin: Long, end: Long): List<Event>? {
        val uri = CalendarContract.Instances.CONTENT_URI.buildUpon()
            .appendPath(begin.toString())
            .appendPath(end.toString())
            .build()
        val projection = arrayOf(
            CalendarContract.Instances.TITLE,
            CalendarContract.Instances.BEGIN,
            CalendarContract.Instances.END,
            CalendarContract.Instances.ALL_DAY,
            CalendarContract.Instances.EVENT_LOCATION,
        )
        return try {
            val out = mutableListOf<Event>()
            context.contentResolver.query(
                uri,
                projection,
                null,
                null,
                "${CalendarContract.Instances.BEGIN} ASC",
            )?.use { cursor ->
                while (cursor.moveToNext()) {
                    val title = cursor.getString(0)?.trim().orEmpty()
                    if (title.isEmpty()) continue
                    out += Event(
                        title = title,
                        begin = cursor.getLong(1),
                        end = cursor.getLong(2),
                        allDay = cursor.getInt(3) != 0,
                        location = cursor.getString(4),
                    )
                }
            }
            out
        } catch (e: SecurityException) {
            null
        } catch (e: Exception) {
            null
        }
    }

    private fun hasCalendarAccess(): Boolean = try {
        context.checkSelfPermission(Manifest.permission.READ_CALENDAR) ==
            PackageManager.PERMISSION_GRANTED
    } catch (e: Exception) {
        false
    }

    private data class Event(
        val title: String,
        val begin: Long,
        val end: Long,
        val allDay: Boolean,
        val location: String?,
    )

    private companion object {
        /** Long lists are unreadable aloud; the rest is summarised as a count. */
        const val MAX_EVENTS = 8

        /** An event that ended longer ago than this is history, not a question. */
        const val JUST_ENDED_WINDOW_MIN = 45L
    }
}

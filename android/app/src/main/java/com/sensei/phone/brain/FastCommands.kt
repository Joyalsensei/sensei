package com.sensei.phone.brain

import com.sensei.phone.control.TimeWords
import java.util.Locale

/**
 * The spoken requests that are a switch, not a question.
 *
 * Each of these used to cost a model round trip — and often a second one to
 * have the model repeat the tool's own line — just to be recognised as a tool
 * call. That is why a one-minute timer could take half a minute to start.
 *
 * Matching is deliberately narrow: the whole phrase has to be present, the
 * numbers have to parse, and a reminder's time has to be entirely a time.
 * Anything that needs judgement — "turn it up a bit", "remind me at the
 * office", a bare "alarm for 7" — still goes to the brain, because a wrong
 * local answer is worse than a slow right one.
 */
sealed interface FastCommand {
    data class Call(val who: String) : FastCommand
    data class Timer(val duration: String) : FastCommand
    data class Alarm(val time: String) : FastCommand
    data class Reminder(val what: String, val whenText: String) : FastCommand
    data class OpenApp(val name: String) : FastCommand
    data class Volume(val level: String) : FastCommand
    data class Torch(val state: String) : FastCommand
    data class Media(val action: String) : FastCommand

    /** The phone already knows these; no model or network is involved. */
    object TimeNow : FastCommand
    data class Device(val topic: String) : FastCommand
    data class Calendar(val range: String) : FastCommand
    object Reminders : FastCommand
}

object FastCommands {

    fun parse(raw: String): FastCommand? {
        val said = normalise(raw)
        if (said.isEmpty() || said.split(' ').size > MAX_WORDS) return null
        return localInfo(said)
            ?: call(said)
            ?: reminder(said)
            ?: timer(said)
            ?: alarm(said)
            ?: openApp(said)
            ?: volume(said)
            ?: torch(said)
            ?: media(said)
    }

    /** Trailing punctuation and spacing, without touching the words themselves. */
    fun normalise(raw: String): String = raw.trim()
        .trimEnd('.', '!', '?', ',')
        .replace(WHITESPACE, " ")
        .trim()

    /**
     * Time, battery, storage, network, today's calendar and waiting reminders.
     *
     * Each of these used to be two model requests: one to choose the tool, and
     * one to turn the tool's output into a sentence. They are all local reads,
     * and the phrasings here are the ones people actually use. Anything looser
     * still goes to the model, where a wrong guess cannot happen.
     */
    private fun localInfo(said: String): FastCommand? {
        val text = said.lowercase(Locale.US)
        if (TIME_NOW.matches(text)) return FastCommand.TimeNow
        if (REMINDERS_Q.matches(text)) return FastCommand.Reminders
        if (BATTERY_Q.matches(text)) return FastCommand.Device("battery")
        if (STORAGE_Q.matches(text)) return FastCommand.Device("storage")
        if (NETWORK_Q.matches(text)) return FastCommand.Device("network")
        CALENDAR_Q.find(text)?.let { match ->
            val range = match.groupValues.drop(1).firstOrNull { it.isNotEmpty() } ?: "today"
            return FastCommand.Calendar(range)
        }
        return null
    }

    /**
     * Who to call. Whether that person exists is [QuickActions]' guard: a name
     * that isn't in contacts falls through to the model, so "call it a day"
     * still gets understood rather than dialled.
     */
    private fun call(said: String): FastCommand.Call? {
        val who = CALL.find(said)?.groupValues?.get(1)?.trim().orEmpty()
        if (who.isEmpty() || who.split(' ').size > MAX_CONTACT_WORDS) return null
        return FastCommand.Call(who)
    }

    /**
     * "remind me to call mum in 20 minutes" and its reversed form.
     *
     * The time is only accepted when the whole phrase is a time: a duration,
     * or a clock time with am/pm or minutes. That keeps "remind me to call mum
     * at the office" out of here, where a loose parse would have quietly set a
     * reminder for the wrong thing.
     */
    private fun reminder(said: String): FastCommand.Reminder? {
        val body = REMINDER_PREFIX.replaceFirst(said, "").trim()
        if (body.isEmpty() || body == said) return null

        // Time first: "in 20 minutes to call mum".
        TO_SEPARATOR.find(body)?.let { separator ->
            val whenText = body.substring(0, separator.range.first).trim()
            val what = body.substring(separator.range.last + 1).trim()
            if (strictTime(whenText)) reminderResult(what, whenText)?.let { return it }
        }

        // What first: "call mum in 20 minutes". The earliest time phrase that
        // validates wins, so "call mum at the office in 20 minutes" keeps the
        // office as part of the reminder text.
        for (token in TIME_TOKEN.findAll(body)) {
            if (token.range.first == 0) continue
            val what = body.substring(0, token.range.first).trim()
            val whenText = body.substring(token.range.first).trim()
            if (strictTime(whenText)) reminderResult(what, whenText)?.let { return it }
        }
        return null
    }

    private fun reminderResult(what: String, whenText: String): FastCommand.Reminder? {
        if (what.isEmpty() || what.split(' ').size > MAX_REMINDER_WORDS) return null
        TimeWords.resolve(whenText) ?: return null
        return FastCommand.Reminder(what, whenText)
    }

    /** True only when the entire phrase is a duration or a clear clock time. */
    private fun strictTime(text: String): Boolean {
        val clean = text.trim().lowercase(Locale.US)
        val duration = clean.removePrefix("in ").trim()
        if (DURATION_ONLY.matches(duration) && TimeWords.parseDuration(duration) != null) {
            return true
        }
        return CLOCK_ONLY.matches(clean) && TimeWords.resolve(clean) != null
    }

    private fun timer(said: String): FastCommand.Timer? {
        if (!TIMER_WORD.containsMatchIn(said) || ASKING.containsMatchIn(said)) return null
        val body = stripped(said, TIMER_WORD, TIMER_FILLER)
        if (body.isEmpty() || body.none { it.isDigit() }) return null
        // Let the shared duration rules decide, so "10 minutes" and "90s" mean
        // the same thing here as they do in the set_timer tool.
        TimeWords.parseDuration(body) ?: return null
        return FastCommand.Timer(body)
    }

    private fun alarm(said: String): FastCommand.Alarm? {
        if (!ALARM_WORD.containsMatchIn(said) || ASKING.containsMatchIn(said)) return null
        val body = stripped(said, ALARM_WORD, ALARM_FILLER)
        if (body.isEmpty()) return null
        // Only an unambiguous clock time. "Alarm for 7" needs a follow-up
        // question, and answering that locally would leave the brain without
        // the context to understand the reply.
        return if (TimeWords.parseClock(body) != null) FastCommand.Alarm(body) else null
    }

    private fun openApp(said: String): FastCommand.OpenApp? {
        val name = OPEN_APP.find(said)?.groupValues?.get(1)?.trim().orEmpty()
        if (name.isEmpty() || name.split(' ').size > MAX_APP_WORDS) return null
        // "start a timer" is a timer without a duration, not an app called
        // "a timer": let the brain ask how long.
        if (NOT_AN_APP.containsMatchIn(name)) return null
        return FastCommand.OpenApp(name)
    }

    private fun volume(said: String): FastCommand.Volume? {
        val text = said.lowercase(Locale.US)
        if (QUESTION.containsMatchIn(text) || ASKING.containsMatchIn(text)) return null
        DIRECT_VOLUME[text]?.let { return FastCommand.Volume(it) }
        val level = VOLUME_LEVEL.find(text)?.groupValues?.get(1) ?: return null
        return level.toIntOrNull()?.takeIf { it in 0..100 }?.let { FastCommand.Volume(level) }
    }

    private fun torch(said: String): FastCommand.Torch? {
        val text = said.lowercase(Locale.US)
        if (QUESTION.containsMatchIn(text) || ASKING.containsMatchIn(text)) return null
        // A long sentence that happens to mention the torch is a question about
        // it far more often than a request to switch it.
        if (text.split(' ').size > MAX_TORCH_WORDS) return null
        if (!TORCH_WORD.containsMatchIn(text)) return null
        val on = ON_WORD.containsMatchIn(text)
        val off = OFF_WORD.containsMatchIn(text)
        return when {
            on && !off -> FastCommand.Torch("on")
            off && !on -> FastCommand.Torch("off")
            !on && !off -> FastCommand.Torch("toggle")
            else -> null
        }
    }

    private fun media(said: String): FastCommand.Media? {
        val text = said.lowercase(Locale.US)
        for ((pattern, action) in MEDIA_PHRASES) {
            if (pattern.matches(text)) return FastCommand.Media(action)
        }
        return null
    }

    /** Remove the command's own keyword and the words around it, keep the rest. */
    private fun stripped(said: String, keyword: Regex, filler: Regex): String =
        said.replace(keyword, " ")
            .replace(filler, " ")
            .replace(WHITESPACE, " ")
            .trim()

    private const val MAX_WORDS = 26
    private const val MAX_CONTACT_WORDS = 4
    private const val MAX_TORCH_WORDS = 6
    private const val MAX_REMINDER_WORDS = 20
    private const val MAX_APP_WORDS = 3

    /** "is my flashlight on" is a question, not a command. */
    private val QUESTION = Regex("^(?:is|are|was|were|what|what's|how|why|does|did|can't)\\b")

    /** A question that *contains* the words of a command: "when does my 5 minute timer end". */
    private val ASKING = Regex(
        "\\b(?:when|what\\s+time|how\\s+long|tell\\s+me|if|whether|status|left|remaining)\\b",
        RegexOption.IGNORE_CASE,
    )

    private val WHITESPACE = Regex("\\s+")

    private val TIME_NOW = Regex(
        "^(?:what(?:'s| is) the time(?: now)?|what time is it|tell me the time|current time|time now)\\??$",
    )
    private val REMINDERS_Q = Regex(
        "^(?:what did i ask you to remind me about|what are my reminders|list my reminders|" +
            "what(?:'s| is) coming up|any reminders|my reminders|what reminders do i have)\\??$",
    )
    private val BATTERY_Q = Regex(
        "^(?:what(?:'s| is) (?:my |the )?battery(?: level| status)?|" +
            "how much battery (?:do i have|is left)|battery (?:level|status)|" +
            "check (?:my |the )?battery)\\??$",
    )
    private val STORAGE_Q = Regex(
        "^(?:what(?:'s| is) (?:my |the )?storage(?: space| status)?|" +
            "how much storage (?:do i have|is left)|storage (?:space|status)|" +
            "check (?:my |the )?storage)\\??$",
    )
    private val NETWORK_Q = Regex(
        "^(?:what(?:'s| is) (?:my |the )?network(?: status)?|am i online|network status|" +
            "check (?:my |the )?network)\\??$",
    )
    /**
     * "Today" and "tomorrow" are the high-frequency cases. A weekday is left to
     * the model, which already has read_calendar and can resolve "the coming
     * Monday" without a second parser that might disagree with it.
     */
    private val CALENDAR_Q = Regex(
        "^(?:what(?:'s| is) (?:on|in) (?:my |the )?(?:calendar|schedule|agenda)" +
            "(?: (today|tomorrow))?|" +
            "what(?:'s| is) my (?:day|schedule|agenda)(?: (today|tomorrow))?|" +
            "what am i doing (today|tomorrow)|anything (today|tomorrow)|" +
            "what(?:'s| is) on (today|tomorrow))\\??$",
    )

    private val CALL = Regex("^(?:call|dial|phone|ring)\\s+(?:up\\s+)?(.+)$", RegexOption.IGNORE_CASE)

    private val TIMER_WORD = Regex("\\btimers?\\b", RegexOption.IGNORE_CASE)
    private val TIMER_FILLER = Regex(
        "\\b(?:set|start|begin|create|put|a|an|the|for|of|on|to|with|please|now|countdown|" +
            "can|could|would|will|you)\\b",
        RegexOption.IGNORE_CASE,
    )

    private val ALARM_WORD = Regex(
        "\\b(?:alarms?|wake\\s+me(?:\\s+up)?|wake-up)\\b",
        RegexOption.IGNORE_CASE,
    )
    private val ALARM_FILLER = Regex(
        "\\b(?:set|start|create|put|a|an|the|for|on|at|please|to|wake|me|up|" +
            "can|could|would|will|you)\\b",
        RegexOption.IGNORE_CASE,
    )

    private val REMINDER_PREFIX = Regex(
        "^(?:please\\s+)?(?:set\\s+(?:a|an|the)\\s+)?(?:remind\\s+me|reminder)\\b" +
            "\\s*:?\\s*(?:to\\s+)?",
        RegexOption.IGNORE_CASE,
    )
    private val TO_SEPARATOR = Regex("\\s+to\\s+", RegexOption.IGNORE_CASE)
    private val TIME_TOKEN = Regex(
        "\\b(?:in|at|tomorrow|today|tonight)\\b",
        RegexOption.IGNORE_CASE,
    )

    private val UNIT = "(?:hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)"
    private val AMOUNT = "(?:\\d+(?:\\.\\d+)?|an?)"
    private val DURATION_ONLY = Regex(
        "^" + AMOUNT + "\\s*" + UNIT +
            "(?:\\s*(?:,|and)?\\s*" + AMOUNT + "\\s*" + UNIT + ")*$",
        RegexOption.IGNORE_CASE,
    )
    private val CLOCK_ONLY = Regex(
        "^(?:(?:tomorrow|today|tonight)\\s+)?(?:at\\s+)?" +
            "(?:(?:0?[1-9]|1[0-2])(?::[0-5]\\d)?\\s*(?:am|pm)|" +
            "(?:[01]?\\d|2[0-3]):[0-5]\\d|noon|midnight)$",
        RegexOption.IGNORE_CASE,
    )

    private val OPEN_APP = Regex(
        "^(?:open|launch|start|run)\\s+(?:the\\s+|my\\s+)?(.+)$",
        RegexOption.IGNORE_CASE,
    )
    /** A control phrase must not be mistaken for an installed app. */
    private val NOT_AN_APP = Regex(
        "\\b(?:timer|alarm|reminder|volume|flashlight|torch|music|song|playback)\\b",
        RegexOption.IGNORE_CASE,
    )

    private val VOLUME_LEVEL = Regex(
        "^(?:set\\s+)?(?:the\\s+)?volume(?:\\s+(?:to|at))?\\s+(\\d{1,3})\\s*(?:percent|%)?$",
    )

    private val DIRECT_VOLUME = mapOf(
        "up" to "up",
        "turn it up" to "up",
        "turn up" to "up",
        "turn the volume up" to "up",
        "volume up" to "up",
        "louder" to "up",
        "increase volume" to "up",
        "increase the volume" to "up",
        "down" to "down",
        "turn it down" to "down",
        "turn down" to "down",
        "turn the volume down" to "down",
        "volume down" to "down",
        "quieter" to "down",
        "lower" to "down",
        "decrease volume" to "down",
        "decrease the volume" to "down",
        "mute" to "mute",
        "mute it" to "mute",
        "silence" to "mute",
        "silent" to "mute",
        "max" to "max",
        "max volume" to "max",
        "maximum volume" to "max",
        "full volume" to "max",
        "loudest" to "max",
    )

    private val TORCH_WORD = Regex("\\b(?:flashlight|torch)\\b", RegexOption.IGNORE_CASE)
    private val ON_WORD = Regex("\\bon\\b", RegexOption.IGNORE_CASE)
    private val OFF_WORD = Regex("\\boff\\b", RegexOption.IGNORE_CASE)

    /** Only clear playback phrases: a bare "pause" could mean anything. */
    private val MEDIA_PHRASES = listOf(
        Regex("^(?:pause|hold) (?:the )?(?:music|song|playback|audio|video)$") to "pause",
        Regex("^(?:resume|unpause|continue) (?:the )?(?:music|song|playback|audio|video)$") to "play",
        Regex("^(?:next|skip) (?:the )?(?:track|song)$") to "next",
        Regex("^(?:previous|prev|last) (?:the )?(?:track|song)$") to "previous",
        Regex("^stop (?:the )?(?:music|song|playback|audio|video)$") to "stop",
    )
}

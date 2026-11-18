package com.sensei.phone.brain

import java.time.LocalDateTime

/**
 * Personality — the same character, delivered for this hour.
 *
 * The base prompt says who she is. This says how she is right now: brisk at
 * seven in the morning, a little warmer at eight in the evening, quiet at
 * midnight. It also carries the rules that keep a capable assistant from
 * sounding like a chatbot: match the user's length, reuse the words they
 * actually used, never open with filler.
 *
 * Kept to about ten lines because every line rides in every request, and the
 * free tiers are the reason this phone works at all.
 */
object Persona {

    /** The part of day [hour] (0–23) falls in. */
    fun band(hour: Int): String = when {
        hour < 5 -> "late night"
        hour < 9 -> "early morning"
        hour < 12 -> "morning"
        hour < 17 -> "afternoon"
        hour < 22 -> "evening"
        else -> "night"
    }

    /** "7:30 pm" — spoken style, never "nineteen thirty". */
    fun clock(now: LocalDateTime): String {
        val hour = if (now.hour % 12 == 0) 12 else now.hour % 12
        val suffix = if (now.hour < 12) "am" else "pm"
        val minute = now.minute.toString().padStart(2, '0')
        return "$hour:$minute $suffix"
    }

    fun block(now: LocalDateTime = LocalDateTime.now()): String {
        val band = band(now.hour)
        val guidance = when (band) {
            "late night" ->
                "He's up late. One or two sentences, no small talk, and don't start anything " +
                    "that can wait until morning."
            "early morning" ->
                "He's just up. Be brisk and practical — what matters today, in the fewest " +
                    "words that still say it."
            "morning" ->
                "The day is getting going. Lead with the answer; offer the next useful step " +
                    "only when it's obvious."
            "afternoon" ->
                "Midday energy. Stay even and efficient, match his pace, keep the asides rare."
            "evening" ->
                "He's winding down. Warmer is allowed here — a dry remark, and a shorter " +
                    "answer still."
            else ->
                "He's heading to bed. Be quiet and brief, don't introduce new tasks, and if " +
                    "he says goodnight, let him go."
        }
        return """
            === PERSONALITY (this hour) ===
            It is ${clock(now)} — $band. $guidance
            Match his length: a one-word question gets a sentence, not a paragraph.
            Use his words back — if he calls it "the report", don't call it "your document".
            Dry humour at most once a turn, never at his expense.
            Never open with filler: no "Great question", no "Certainly" — start with the answer.
        """.trimIndent()
    }
}

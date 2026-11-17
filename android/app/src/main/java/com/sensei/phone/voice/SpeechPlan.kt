package com.sensei.phone.voice

/**
 * Turns a reply into something worth listening to.
 *
 * A model writes for the eye: markdown, bullets, long clauses. Handed to a TTS
 * engine as one block that comes out as a read-out — which is most of what
 * "robotic" actually is. This splits the reply into spoken sentences and gives
 * each one silence and a pace, so the phone's own voice breathes too.
 */
object SpeechPlan {

    data class Line(
        val text: String,
        /** Silence before this line, in milliseconds. */
        val pauseBeforeMs: Int,
        val rate: Float,
        val pitch: Float,
    )

    /** Lines for the on-device engine: separate utterances with real silence. */
    fun lines(reply: String): List<Line> {
        val sentences = sentences(clean(reply))
        val out = mutableListOf<Line>()
        var previous = ""
        for ((index, sentence) in sentences.withIndex()) {
            out += Line(
                text = sentence,
                pauseBeforeMs = if (index == 0) 0 else pauseAfter(previous),
                rate = rateFor(sentence, index),
                pitch = pitchFor(sentence),
            )
            previous = sentence
        }
        return out
    }

    /**
     * One request for the cloud voice. Gemini 3.8 reads text verbatim, but it
     * understands the pause tag, so the same sentence breaks survive — the
     * model does the acting, the tags keep the beats.
     */
    fun script(reply: String): String =
        sentences(clean(reply)).joinToString(" <short pause> ")

    /**
     * The reply cut in two: the opening sentence, then everything after it.
     *
     * Two cloud requests instead of one, so the first word arrives after a
     * sentence has been synthesised rather than after the whole reply has — and
     * the second half is ready before the first has finished playing.
     */
    fun split(reply: String): List<String> {
        val text = clean(reply)
        val sentences = sentences(text)
        if (sentences.size <= 1) return listOf(text).filter { it.isNotBlank() }
        return listOf(sentences.first(), sentences.drop(1).joinToString(" "))
    }

    /** Markdown and list scaffolding, which should never be pronounced. */
    fun clean(reply: String): String {
        var text = reply
            .replace(Regex("```[\\s\\S]*?```"), " ")
            .replace(Regex("`([^`]*)`"), "$1")
            .replace(Regex("\\*\\*([^*]*)\\*\\*"), "$1")
            .replace(Regex("(?m)^\\s{0,3}#{1,6}\\s*"), "")
            .replace(Regex("(?m)^\\s*[-*•]\\s+"), "")
            .replace(Regex("(?m)^\\s*\\d+[.)]\\s+"), "")
        // A list is a run-on when the line breaks are simply dropped, so each
        // line ends up as its own sentence instead.
        text = text.replace(Regex("\\r\\n"), "\n").replace(Regex("\\n+"), ". ")
        text = text
            .replace(Regex("[\\u2014\\u2013]"), ", ")
            .replace(Regex("([:;,])\\."), "$1")
            .replace(Regex("\\.\\s*\\.+"), ".")
            .replace(Regex("\\s+"), " ")
            .replace(Regex("\\s+([,.;:!?])"), "$1")
            .trim()
        if (text.isEmpty()) return ""
        return if (text.last() in ".!?") text else "$text."
    }

    private fun sentences(text: String): List<String> {
        if (text.isBlank()) return emptyList()
        val parts = SENTENCE_END.split(text).map { it.trim() }.filter { it.isNotEmpty() }
        // "Ok." on its own is a beat; gluing it to the next long sentence loses
        // the pause that made it sound like a person thinking.
        return parts.fold(mutableListOf<String>()) { acc, part ->
            val last = acc.lastOrNull()
            if (last != null && part.split(' ').size <= 2 && last.split(' ').size <= 12) {
                acc[acc.lastIndex] = "$last $part"
            } else {
                acc += part
            }
            acc
        }
    }

    private fun pauseAfter(previous: String): Int = when {
        previous.endsWith("?") -> 420
        previous.endsWith(":") -> 360
        previous.endsWith("!") -> 300
        previous.contains(',') -> 320
        else -> 240
    }

    private fun rateFor(sentence: String, index: Int): Float = when {
        sentence.endsWith("?") -> 0.98f
        sentence.endsWith("!") -> 1.02f
        // A slower first line reads as attention rather than announcement.
        index == 0 -> 0.96f
        sentence.split(' ').size <= 4 -> 0.97f
        else -> 1.0f
    }

    private fun pitchFor(sentence: String): Float = when {
        sentence.endsWith("?") -> 1.04f
        sentence.endsWith("!") -> 1.03f
        else -> 1.0f
    }

    private val SENTENCE_END = Regex("(?<=[.!?])\\s+")
}

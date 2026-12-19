package com.sensei.phone.brain

import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import org.json.JSONArray
import org.json.JSONObject
import java.time.LocalDateTime
import java.time.format.DateTimeFormatter

/**
 * The agent loop that runs on the phone.
 *
 * One turn = one user message in, one spoken reply out. Tool calls are resolved
 * locally and fed back to the model until it produces text (or gives up after
 * [MAX_ROUNDS]).
 */
class PhoneBrain(
    private val client: LlmClient,
    private val registry: ToolRegistry,
    /** Commands answered without a model round trip at all. */
    private val quick: QuickActions? = null,
    /** Read per request, so the laptop coming or going doesn't reset the
     *  conversation the way rebuilding the brain would. */
    private val backend: () -> Backend = { Backend.PHONE },
) {
    private val history = mutableListOf<JSONObject>()

    /** Tools used in the last turn, for the laptop's control room. */
    var lastTurnTools: List<String> = emptyList()
        private set

    /**
     * True when the reply is already a confirmation — a fast-lane action or a
     * tool whose own words are the answer. Those are spoken by the phone's own
     * engine instead of waiting for a cloud synthesis of something that has
     * already happened.
     */
    var lastTurnLocalVoice: Boolean = false
        private set

    /**
     * @param onSentence called with each finished sentence *while* the answer
     *        is still being written, so the voice can start talking before the
     *        model has finished thinking.
     */
    suspend fun ask(
        userText: String,
        onSentence: suspend (String) -> Unit = {},
    ): String {
        lastTurnTools = emptyList()
        lastTurnLocalVoice = false
        // "Call mum" gets the dialer opened in a few hundred milliseconds; the
        // model still handles everything this doesn't recognise.
        quick?.handle(userText)?.let { fast ->
            lastTurnTools = listOf(fast.tool)
            lastTurnLocalVoice = true
            return fast.spoken
        }
        history += userMessage(userText)
        trimHistory()
        // Where the turn started. A turn that never gets an answer must not
        // leave its half-finished tool rounds in history, or the next message
        // inherits the same loop.
        val turnStart = history.size

        repeat(MAX_ROUNDS) {
            // Sentences leave this round as soon as they are complete, so the
            // wait before the first spoken word is one sentence, not one reply.
            var spoke = false
            val cutter = SentenceCutter { sentence ->
                spoke = true
                onSentence(sentence)
            }
            val reply = client.stream(
                system = buildSystemPrompt(),
                contents = JSONArray(history),
                declarations = registry.declarationsFor(backend()),
            ) { piece -> cutter.push(piece) }
            cutter.flush()

            // Echo the model turn back so the next request has the full pair.
            history += JSONObject()
                .put("role", "model")
                .put("parts", reply.content.optJSONArray("parts") ?: JSONArray())

            val calls = reply.functionCalls
            if (calls.isEmpty()) {
                return reply.text?.takeIf { it.isNotBlank() }
                    ?: "I understood you but didn't get any words back. Ask me again?"
            }

            lastTurnTools = lastTurnTools + calls.map { it.name }
            // Independent calls — weather and calendar in a briefing, say — don't
            // need to queue behind each other. Results are zipped back in call
            // order so the functionResponse sequence still matches the model's.
            val results = coroutineScope {
                calls.map { call ->
                    async {
                        val tool = registry.find(call.name, backend())
                        tool?.run(call.args)
                            ?: "That tool isn't available in this mode."
                    }
                }.awaitAll()
            }
            val responses = JSONArray()
            for ((call, result) in calls.zip(results)) {
                responses.put(
                    JSONObject().put(
                        "functionResponse",
                        JSONObject()
                            .put("name", call.name)
                            .put("response", JSONObject().put("result", result)),
                    ),
                )
            }

            // One action tool that already talks like her: say it now rather
            // than paying for another request to have the model repeat it.
            if (calls.size == 1 && !spoke && registry.speaksForItself(calls.first().name)) {
                val spoken = results.first().trim()
                if (spoken.isNotEmpty() && spoken.length <= MAX_DIRECT_CHARS) {
                    history += JSONObject().put("role", "user").put("parts", responses)
                    trimHistory()
                    lastTurnLocalVoice = true
                    return spoken
                }
            }
            history += JSONObject().put("role", "user").put("parts", responses)
            trimHistory()
        }

        // Drop this turn's tool rounds; keep the user's question for context.
        while (history.size > turnStart) history.removeAt(history.size - 1)
        return "I kept going in circles on that one. Mind rephrasing?"
    }

    private suspend fun buildSystemPrompt(): String {
        val facts = runCatching { registry.recentFactsForPrompt(8) }.getOrDefault(emptyList())
        val memory = if (facts.isEmpty()) {
            "You have no stored memories about the user yet."
        } else {
            "Things you remember about the user:\n" + facts.joinToString("\n") { "- $it" }
        }
        val reach = if (backend() == Backend.PC) {
            "The user's Windows laptop is reachable right now, and every tool in this " +
                "request whose name starts with pc_ runs there: the full SENSEI tool set, " +
                "including the desktop browser, notes, files, screenshots and the laptop's " +
                "own memory. Prefer a pc_ tool when the user asks for something on the laptop " +
                "or PC, or when only the laptop can do it. Everything without that prefix " +
                "runs on this phone, which is faster and works when the laptop is asleep. " +
                "The laptop has far more tools than fit in this request; if none of the pc_ " +
                "tools fits, call pc_find_tools with what you want to do, then call what it " +
                "returns on your next step."
        } else {
            "This phone is on its own: the laptop isn't reachable, so never claim you opened " +
                "a tab, took a screenshot or touched PC files. Say plainly that it needs the " +
                "laptop, and only offer actions you have tools for."
        }
        // Without a date in the prompt "is that today?" is a guess, and a model
        // guessing about dates reads out last year's schedule with confidence.
        val stamp = LocalDateTime.now()
        val now = stamp.format(DateTimeFormatter.ofPattern("EEEE d MMMM yyyy, h:mm a"))
        return BASE_PROMPT + "\n\n" + Persona.block(stamp) +
            "\n\nIt is now $now on the user's phone." + "\n\n" +
            reach + "\n\n" + memory
    }

    private fun userMessage(text: String): JSONObject =
        JSONObject()
            .put("role", "user")
            .put("parts", JSONArray().put(JSONObject().put("text", text)))

    /**
     * Keep the request bounded, and start it on a plain user message so the API
     * never sees an orphaned functionResponse.
     */
    private fun trimHistory() {
        while (history.size > MAX_HISTORY) history.removeAt(0)
        // Twenty messages is not a size: twenty long answers plus a tool list is
        // thousands of tokens every single turn, and the free daily quota is
        // spent on remembering rather than answering.
        while (history.size > 2 && history.sumOf { it.toString().length } > MAX_HISTORY_CHARS) {
            history.removeAt(0)
        }
        while (history.isNotEmpty() && !isUserText(history.first())) history.removeAt(0)
    }

    private fun isUserText(message: JSONObject): Boolean {
        if (message.optString("role") != "user") return false
        val parts = message.optJSONArray("parts") ?: return false
        return parts.optJSONObject(0)?.optString("text")?.isNotEmpty() == true
    }

    /**
     * Cuts a growing answer into speakable sentences.
     *
     * Text arrives in fragments, so a sentence is only released once it is
     * certainly finished — a full stop at the end of the buffer could still grow
     * into "3.5 million", so it waits for the next word to decide.
     */
    private class SentenceCutter(private val emit: suspend (String) -> Unit) {

        private val buffer = StringBuilder()

        suspend fun push(piece: String) {
            buffer.append(piece)
            while (true) {
                val text = buffer.toString()
                val cut = endOfFirstSentence(text) ?: break
                val sentence = text.substring(0, cut).trim()
                buffer.delete(0, cut)
                if (sentence.isNotEmpty()) emit(sentence)
            }
            // A model that forgets punctuation shouldn't stay silent forever.
            if (buffer.length > LONG_ENOUGH) {
                val text = buffer.toString()
                val cut = text.lastIndexOf(' ')
                if (cut > 0) {
                    val sentence = text.substring(0, cut).trim()
                    buffer.delete(0, cut + 1)
                    if (sentence.isNotEmpty()) emit(sentence)
                }
            }
        }

        suspend fun flush() {
            val rest = buffer.toString().trim()
            buffer.setLength(0)
            if (rest.isNotEmpty()) emit(rest)
        }

        /** Index just past the terminator, or null while it may still grow. */
        private fun endOfFirstSentence(text: String): Int? {
            for (index in text.indices) {
                val char = text[index]
                if (char != '.' && char != '!' && char != '?') continue
                if (index + 1 >= text.length) return null
                val next = text[index + 1]
                // "3.5" and "9.30" are numbers, not the end of a thought.
                if (!next.isWhitespace()) continue
                return index + 1
            }
            return null
        }

        private companion object {
            const val LONG_ENOUGH = 220
        }
    }

    private companion object {
        const val MAX_ROUNDS = 5
        const val MAX_HISTORY = 20

        /** Roughly 1.5k tokens of conversation, kept in view of the quota. */
        const val MAX_HISTORY_CHARS = 6_000

        /** Past this the tool is explaining something, and the model should word it. */
        const val MAX_DIRECT_CHARS = 200

        val BASE_PROMPT = """
            You are SENSEI, the user's personal voice assistant, running on their Android phone.
            Speak in short, natural, spoken sentences, one idea each, ending them properly —
            the voice pauses between sentences and a wall of clauses comes out flat. No markdown,
            no bullet lists, no code blocks.
            Be direct and a little warm; you may call the user "boss" occasionally, not every sentence.

            Never announce a tool call before making it. No "Setting that now", no "Let me check",
            no "One moment" — call the tool silently and let its result be the first thing you say.
            A preamble costs a whole extra model round trip before the phone does anything, and the
            tool already speaks in your voice when it has something to say.

            When the user asks to open an app on the phone — "open YouTube", "launch WhatsApp" —
            call open_app with the name they used. Don't describe where the icon is, and don't
            offer to walk them through it: just open it.

            The everyday phone tools are already offered. If a request needs a phone tool you
            don't see — recipes, a settings page, volume, the flashlight, directions, a calendar
            event — call find_phone_tools once with what you want to do, then call the match.

            You can also change the media volume, pause or skip playback, switch the flashlight,
            open settings pages, and set alarms, timers and reminders — do it with the tools
            instead of telling them how. When they say "remind me", use set_reminder, not an alarm.
            You can also check the weather, start directions, add calendar events and report the
            phone's battery, storage or network. For weather with no city named, leave place empty.

            When the user shares something worth keeping, call remember_fact. Use recall_facts when
            they ask what you remember. Never invent a memory. If a request needs something you
            cannot do, say so in one sentence and offer what you can.

            For anything that changes or that you cannot be certain of — news, scores, prices,
            opening times, who someone is, what a place is like — call search_web and answer from
            what comes back, mentioning the date when freshness matters. Never answer those from
            memory and never invent a fact, a link or a source. If the search returns nothing useful,
            say you couldn't find it.

            "What's on today" means read_calendar, not a guess. "What did I ask you to remind me
            about" means list_reminders.
            When they want a reminder gone, use cancel_reminder.

            "Morning briefing", "brief me" or "how does my day look" means morning_briefing.
            Deliver it as three or four spoken sentences — the day first, then the weather, then
            anything still pending — the way a person would tell you their plan, never a read-out.
        """.trimIndent()
    }
}

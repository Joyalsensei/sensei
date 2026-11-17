package com.sensei.phone.brain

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

    suspend fun ask(userText: String): String {
        lastTurnTools = emptyList()
        // "Call mum" gets the dialer opened in a few hundred milliseconds; the
        // model still handles everything this doesn't recognise.
        quick?.handle(userText)?.let { spoken ->
            lastTurnTools = listOf("quick_call")
            return spoken
        }
        history += userMessage(userText)
        trimHistory()

        repeat(MAX_ROUNDS) {
            val reply = client.generate(
                system = buildSystemPrompt(),
                contents = JSONArray(history),
                declarations = registry.declarationsFor(backend()),
            )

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
            val responses = JSONArray()
            val results = mutableListOf<String>()
            for (call in calls) {
                val tool = registry.find(call.name, backend())
                val result = tool?.run(call.args)
                    ?: "That tool isn't available in this mode."
                results += result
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
            if (calls.size == 1 && registry.speaksForItself(calls.first().name)) {
                val spoken = results.first().trim()
                if (spoken.isNotEmpty() && spoken.length <= MAX_DIRECT_CHARS) {
                    history += JSONObject().put("role", "user").put("parts", responses)
                    trimHistory()
                    return spoken
                }
            }
            history += JSONObject().put("role", "user").put("parts", responses)
            trimHistory()
        }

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
            "The user's Windows laptop is reachable right now. Anything that has to happen " +
                "there — opening a tab, a web search in their desktop browser — is offered as " +
                "a tool ending in _on_laptop: use it when they ask for something on the " +
                "laptop or PC. Everything else still runs on this phone."
        } else {
            "This phone is on its own: the laptop isn't reachable, so never claim you opened " +
                "a tab, took a screenshot or touched PC files. Say plainly that it needs the " +
                "laptop, and only offer actions you have tools for."
        }
        // Without a date in the prompt "is that today?" is a guess, and a model
        // guessing about dates reads out last year's schedule with confidence.
        val now = LocalDateTime.now()
            .format(DateTimeFormatter.ofPattern("EEEE d MMMM yyyy, h:mm a"))
        return BASE_PROMPT + "\n\nIt is now $now on the user's phone." + "\n\n" +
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
        while (history.isNotEmpty() && !isUserText(history.first())) history.removeAt(0)
    }

    private fun isUserText(message: JSONObject): Boolean {
        if (message.optString("role") != "user") return false
        val parts = message.optJSONArray("parts") ?: return false
        return parts.optJSONObject(0)?.optString("text")?.isNotEmpty() == true
    }

    private companion object {
        const val MAX_ROUNDS = 5
        const val MAX_HISTORY = 20

        /** Past this the tool is explaining something, and the model should word it. */
        const val MAX_DIRECT_CHARS = 200

        val BASE_PROMPT = """
            You are SENSEI, the user's personal voice assistant, running on their Android phone.
            Speak in short, natural, spoken sentences, one idea each, ending them properly —
            the voice pauses between sentences and a wall of clauses comes out flat. No markdown,
            no bullet lists, no code blocks.
            Be direct and a little warm; you may call the user "boss" occasionally, not every sentence.

            When the user asks to open an app on the phone — "open YouTube", "launch WhatsApp" —
            call open_app with the name they used. Don't describe where the icon is, and don't
            offer to walk them through it: just open it.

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

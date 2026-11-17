package com.sensei.phone.brain

import android.content.Context
import android.content.Intent
import com.sensei.phone.control.Agenda
import com.sensei.phone.control.Briefing
import com.sensei.phone.control.Info
import com.sensei.phone.control.PhoneControls
import com.sensei.phone.control.Scheduler
import com.sensei.phone.control.Search
import com.sensei.phone.control.SelfCheck
import com.sensei.phone.memory.MemoryStore
import com.sensei.phone.sync.RelayClient
import com.sensei.phone.sync.RelayException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.time.Instant
import java.time.LocalDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter

/**
 * Where a tool can run.
 *
 * The list offered to the model is filtered by the active backend *before* the
 * request is sent, so the model is never tempted to call something unreachable.
 * A capable model offered a dead tool will call it — this is the guard.
 */
enum class ToolScope { PC, PHONE, BOTH }

class Tool(
    val name: String,
    val description: String,
    val scope: ToolScope,
    val parameters: JSONObject,
    val run: suspend (JSONObject) -> String,
)

class ToolRegistry(
    private val context: Context,
    private val memory: MemoryStore,
    /** Null when the user hasn't set up a laptop yet — then there is nothing
     *  the PC can do and its tools simply don't exist. */
    private val relay: RelayClient? = null,
    private val controls: PhoneControls = PhoneControls(context),
    private val scheduler: Scheduler = Scheduler(context, memory),
    private val info: Info = Info(context),
    private val selfCheck: SelfCheck = SelfCheck(context),
    private val agenda: Agenda = Agenda(context),
    /** The key is read per search, so pasting one in works without a restart. */
    private val search: Search = Search { "" },
) {

    private val tools = listOf(
        Tool(
            name = "remember_fact",
            description = "Save a durable fact about the user: preferences, plans, names, " +
                "birthdays, where the car is parked. Use when they ask you to remember " +
                "something or share something worth keeping.",
            scope = ToolScope.BOTH,
            parameters = objectSchema("text" to "The fact to remember, as one short sentence."),
        ) { args ->
            val text = args.optString("text").trim()
            if (text.isEmpty()) {
                "Nothing to save."
            } else {
                withContext(Dispatchers.IO) { memory.remember(text) }
                "Saved: $text"
            }
        },
        Tool(
            name = "recall_facts",
            description = "Look up facts you saved about the user. Pass a keyword, or an " +
                "empty string for the most recent ones.",
            scope = ToolScope.BOTH,
            parameters = objectSchema("query" to "Keyword to search for; empty for recent facts."),
        ) { args ->
            val facts = withContext(Dispatchers.IO) { memory.recall(args.optString("query"), 8) }
            if (facts.isEmpty()) "No matching memories." else facts.joinToString("\n") { "- $it" }
        },
        Tool(
            name = "save_note",
            description = "Write down something the user wants kept: a shopping list, a plate " +
                "number, what someone told them, a thing to do later. For content they " +
                "dictate — a fact about them goes to remember_fact instead.",
            scope = ToolScope.BOTH,
            parameters = objectSchema("text" to "The note, in the user's words."),
        ) { args ->
            val text = args.optString("text").trim()
            if (text.isEmpty()) {
                "There was nothing to write down."
            } else {
                withContext(Dispatchers.IO) { memory.saveNote(text) }
                "Noted, boss."
            }
        },
        Tool(
            name = "search_notes",
            description = "Read back notes the user dictated. Pass a keyword to find one, " +
                "or an empty string for the newest notes. Use for \"what was on my list\", " +
                "\"read me my notes\".",
            scope = ToolScope.BOTH,
            parameters = objectSchema(
                "query" to "Keyword to look for; empty for the most recent notes.",
                optional = setOf("query"),
            ),
        ) { args ->
            val notes = withContext(Dispatchers.IO) {
                memory.searchNotes(args.optString("query"), 10)
            }
            when {
                notes.isEmpty() -> "No notes yet, boss."
                else -> notes.joinToString("\n") { note ->
                    "- ${note.text} (${noteWhen(note.createdAt)})"
                }
            }
        },
        Tool(
            name = "get_current_time",
            description = "Get the phone's current date, time and weekday.",
            scope = ToolScope.BOTH,
            parameters = objectSchema(),
        ) {
            LocalDateTime.now()
                .format(DateTimeFormatter.ofPattern("EEEE, d MMMM yyyy, h:mm a"))
        },
        Tool(
            name = "open_app",
            description = "Open an app installed on the user's phone: YouTube, WhatsApp, " +
                "Instagram, Camera, Settings, Chrome. Use whenever they ask to open, launch " +
                "or start something on the phone. This does not work for the laptop.",
            // Opening an app on the phone works whether or not the laptop is
            // reachable, so this is not tied to the active backend.
            scope = ToolScope.BOTH,
            parameters = objectSchema("app" to "The app name as the user said it, e.g. YouTube."),
        ) { args ->
            openApp(args.optString("app"))
        },
        Tool(
            name = "phone_check",
            description = "Check whether this phone will actually let you do things — " +
                "notifications, a clock app for alarms and timers, a calendar app, " +
                "installed apps, exact alarms. Use when the user says something you did " +
                "didn't happen, or asks what you're able to do.",
            scope = ToolScope.BOTH,
            parameters = objectSchema(),
        ) {
            selfCheck.report()
        },
        Tool(
            name = "set_volume",
            description = "Change the phone's media volume. Use for \"turn it up\", \"louder\", " +
                "\"volume 30\", \"mute\".",
            scope = ToolScope.BOTH,
            parameters = objectSchema(
                "level" to "A number from 0 to 100, or one of: up, down, mute, max.",
            ),
        ) { args ->
            withContext(Dispatchers.Main) { controls.setVolume(args.optString("level")) }
        },
        Tool(
            name = "media_control",
            description = "Control whatever is playing on the phone: play, pause, next track, " +
                "previous track, stop.",
            scope = ToolScope.BOTH,
            parameters = objectSchema(
                "action" to "One of: play_pause, play, pause, next, previous, stop.",
            ),
        ) { args ->
            withContext(Dispatchers.Main) { controls.media(args.optString("action")) }
        },
        Tool(
            name = "flashlight",
            description = "Turn the phone's flashlight (torch) on or off, or toggle it.",
            scope = ToolScope.BOTH,
            parameters = objectSchema("state" to "One of: on, off, toggle."),
        ) { args ->
            withContext(Dispatchers.Main) { controls.setTorch(args.optString("state")) }
        },
        Tool(
            name = "read_calendar",
            description = "Say what is already on the phone's calendar. Use for \"what's on " +
                "today\", \"anything tomorrow\", \"what am I doing on Monday\", \"what does " +
                "my week look like\". This reads the calendar; add_calendar_event writes to it.",
            scope = ToolScope.BOTH,
            parameters = objectSchema(
                "range" to "One of: today, tomorrow, week, or a weekday name like Monday.",
                optional = setOf("range"),
            ),
        ) { args ->
            agenda.whatsOn(args.optString("range"))
        },
        Tool(
            name = "call_contact",
            description = "Phone someone: \"call Jo\", \"call mum\", \"dial the shop\". Takes a " +
                "contact name or a number. Say plainly if a permission is missing rather " +
                "than claiming the call happened.",
            scope = ToolScope.BOTH,
            parameters = objectSchema("who" to "A contact name, or a phone number."),
        ) { args ->
            withContext(Dispatchers.Main) { controls.call(args.optString("who")) }
        },
        Tool(
            name = "open_settings",
            description = "Open a page of the phone's Settings: Wi-Fi, Bluetooth, display, sound, " +
                "battery, apps, location, mobile data, storage.",
            scope = ToolScope.BOTH,
            parameters = objectSchema("page" to "The settings page name, e.g. wifi or bluetooth."),
        ) { args ->
            withContext(Dispatchers.Main) { controls.openSettings(args.optString("page")) }
        },
        Tool(
            name = "set_alarm",
            description = "Set an alarm in the phone's clock app. Use for \"wake me at 7\", " +
                "\"alarm for 6:30 am\". Time is the clock time the user said.",
            scope = ToolScope.BOTH,
            parameters = objectSchema(
                "time" to "Clock time, e.g. 7:30 am, 6pm, 19:45.",
                "label" to "Optional short note, e.g. gym.",
                optional = setOf("label"),
            ),
        ) { args ->
            withContext(Dispatchers.Main) {
                scheduler.setAlarm(args.optString("time"), args.optString("label"))
            }
        },
        Tool(
            name = "set_timer",
            description = "Start a countdown timer in the phone's clock app. Use for \"timer for " +
                "10 minutes\", \"set a timer for 1 hour 30\".",
            scope = ToolScope.BOTH,
            parameters = objectSchema(
                "duration" to "How long, e.g. 10 minutes, 90 seconds, 1 hour 30 minutes.",
                "label" to "Optional short note, e.g. pasta.",
                optional = setOf("label"),
            ),
        ) { args ->
            withContext(Dispatchers.Main) {
                scheduler.setTimer(args.optString("duration"), args.optString("label"))
            }
        },
        Tool(
            name = "set_reminder",
            description = "Remind the user about something at a time, as a notification. Use for " +
                "\"remind me to call mum in 20 minutes\" or \"remind me at 5pm to leave\".",
            scope = ToolScope.BOTH,
            parameters = objectSchema(
                "when" to "When: \"in 20 minutes\", \"in 2 hours\" or a clock time like 5pm.",
                "text" to "What to remind them about, in their words.",
            ),
        ) { args ->
            withContext(Dispatchers.Main) {
                scheduler.setReminder(args.optString("when"), args.optString("text"))
            }
        },
        Tool(
            name = "list_reminders",
            description = "List the reminders still waiting, soonest first. Use for \"what did " +
                "I ask you to remind me about\", \"what's coming up\".",
            scope = ToolScope.BOTH,
            parameters = objectSchema(),
        ) {
            withContext(Dispatchers.IO) { scheduler.listReminders() }
        },
        Tool(
            name = "cancel_reminder",
            description = "Cancel a reminder. Pass what it was about, or all to clear every " +
                "one. Use for \"cancel the milk reminder\", \"forget my reminders\".",
            scope = ToolScope.BOTH,
            parameters = objectSchema(
                "text" to "Words from the reminder, or all.",
                optional = setOf("text"),
            ),
        ) { args ->
            withContext(Dispatchers.IO) { scheduler.cancelReminder(args.optString("text")) }
        },
        Tool(
            name = "add_calendar_event",
            description = "Put an event in the phone's calendar. Use for \"add lunch with Ali on " +
                "Friday at 1pm\" or \"put a dentist appointment tomorrow at 4pm\". Times need " +
                "am or pm.",
            scope = ToolScope.BOTH,
            parameters = objectSchema(
                "title" to "What the event is, in their words.",
                "when" to "When it starts, with am or pm: \"friday at 1pm\", \"tomorrow at 4pm\".",
                "duration" to "Optional length, e.g. 30 minutes. Defaults to an hour.",
                optional = setOf("duration"),
            ),
        ) { args ->
            withContext(Dispatchers.Main) {
                scheduler.addEvent(
                    args.optString("title"),
                    args.optString("when"),
                    args.optString("duration"),
                )
            }
        },
        Tool(
            name = "search_web",
            description = "Search the live web and get back pages with snippets and dates. Use " +
                "for anything that changes or that you cannot know for certain: news, scores, " +
                "prices, opening times, who someone is, what something is. Answer from what it " +
                "returns instead of guessing.",
            scope = ToolScope.BOTH,
            parameters = objectSchema(
                "query" to "What to look up, phrased as a search query.",
            ),
        ) { args ->
            withContext(Dispatchers.IO) { search.search(args.optString("query")) }
        },
        Tool(
            name = "stop_morning_briefing",
            description = "Switch off the automatic morning briefing.",
            scope = ToolScope.BOTH,
            parameters = objectSchema(),
        ) {
            withContext(Dispatchers.IO) { Briefing.cancel(context) }
        },
        Tool(
            name = "weather",
            description = "Current weather and today's forecast. Leave place empty to use where " +
                "the phone is; give a city for anywhere else.",
            scope = ToolScope.BOTH,
            parameters = objectSchema(
                "place" to "City name, or empty for here.",
                optional = setOf("place"),
            ),
        ) { args ->
            info.weather(args.optString("place"))
        },
        Tool(
            name = "morning_briefing",
            description = "One combined briefing for the start of the day: the weather here, " +
                "what's on the calendar today, and reminders still waiting. Use for \"morning " +
                "briefing\", \"brief me\", \"how does my day look\", \"catch me up\".",
            scope = ToolScope.BOTH,
            parameters = objectSchema(),
        ) {
            withContext(Dispatchers.IO) {
                // Each piece is allowed to fail on its own: no signal should not
                // cost the user the part of the briefing that works offline.
                "Facts for the briefing — say these the way a person would, not as a list:\n" +
                    Briefing(context, memory).facts()
            }
        },
        Tool(
            name = "set_morning_briefing",
            description = "Speak the morning briefing automatically at a time the user chooses, " +
                "every day. Pass a clock time like 7:30 am, or off to stop it. Use for \"brief me " +
                "every morning at seven\", \"stop the morning briefing\".",
            scope = ToolScope.BOTH,
            parameters = objectSchema(
                "time" to "Clock time, e.g. 7:30 am — or off to cancel it.",
            ),
        ) { args ->
            withContext(Dispatchers.IO) { Briefing.set(context, args.optString("time")) }
        },
        Tool(
            name = "get_directions",
            description = "Start navigation on the phone to a place. Use for \"take me home\", " +
                "\"directions to the airport\".",
            scope = ToolScope.BOTH,
            parameters = objectSchema(
                "destination" to "Where to go: an address, a place name, or home/work.",
            ),
        ) { args ->
            withContext(Dispatchers.Main) { controls.directions(args.optString("destination")) }
        },
        Tool(
            name = "device_status",
            description = "Check the phone's battery, free storage or network connection.",
            scope = ToolScope.BOTH,
            parameters = objectSchema(
                "topic" to "battery, storage, network, or empty for all three.",
                optional = setOf("topic"),
            ),
        ) { args ->
            info.deviceStatus(args.optString("topic"))
        },
    ) + laptopTools()

    fun toolsFor(backend: Backend): List<Tool> = tools.filter { tool ->
        when (tool.scope) {
            ToolScope.BOTH -> true
            ToolScope.PHONE -> backend == Backend.PHONE
            ToolScope.PC -> backend == Backend.PC
        }
    }

    fun find(name: String, backend: Backend): Tool? =
        toolsFor(backend).firstOrNull { it.name == name }

    /** The `functionDeclarations` array for the Gemini request. */
    fun declarationsFor(backend: Backend): JSONArray {
        val declarations = JSONArray()
        for (tool in toolsFor(backend)) {
            declarations.put(
                JSONObject()
                    .put("name", tool.name)
                    .put("description", tool.description)
                    .put("parameters", tool.parameters),
            )
        }
        return declarations
    }

    /** Recent facts to put straight into the system prompt. */
    suspend fun recentFactsForPrompt(limit: Int): List<String> =
        withContext(Dispatchers.IO) { memory.recall("", limit) }

    /**
     * Actions only the laptop can do.
     *
     * They are [ToolScope.PC], so the model doesn't see them unless the laptop
     * answered its health check — a capable model offered a dead tool will call
     * it, promise the user a tab, and only then discover there is nothing there.
     */
    private fun laptopTools(): List<Tool> {
        val relay = this.relay ?: return emptyList()
        return listOf(
            Tool(
                name = "open_url_on_laptop",
                description = "Open a link in the browser on the user's Windows laptop — not " +
                    "on this phone. Use when they ask for something on the laptop or PC.",
                scope = ToolScope.PC,
                parameters = objectSchema("url" to "The link to open, e.g. https://youtube.com."),
            ) { args ->
                laptop(relay, "open_url", JSONObject().put("url", args.optString("url")))
            },
            Tool(
                name = "search_web_on_laptop",
                description = "Run a Google search in the browser on the user's Windows laptop.",
                scope = ToolScope.PC,
                parameters = objectSchema("query" to "What to search for."),
            ) { args ->
                laptop(relay, "search_web", JSONObject().put("query", args.optString("query")))
            },
            Tool(
                name = "search_youtube_on_laptop",
                description = "Run a YouTube search in the browser on the user's Windows laptop.",
                scope = ToolScope.PC,
                parameters = objectSchema("query" to "What to search for on YouTube."),
            ) { args ->
                laptop(
                    relay,
                    "search_youtube",
                    JSONObject().put("query", args.optString("query")),
                )
            },
        )
    }

    /**
     * Launch an installed app by the name the user said.
     *
     * Matching is deliberately forgiving — "you tube" and "youtube" are the
     * same request — and it never guesses at something that isn't installed,
     * because "opened YouTube" when nothing happened is worse than a refusal.
     */
    private suspend fun openApp(raw: String): String = withContext(Dispatchers.IO) {
        val wanted = appKey(raw)
        if (wanted.isEmpty()) return@withContext "Which app do you want me to open?"

        val apps = installedApps()
        val match = apps.firstOrNull { appKey(it.first) == wanted }
            ?: apps.firstOrNull { appKey(it.first).startsWith(wanted) }
            ?: apps.firstOrNull { appKey(it.first).contains(wanted) }
            ?: apps.firstOrNull { appKey(it.second.substringAfterLast('.')) == wanted }

        // A launcher query can come back short (package visibility, work
        // profiles), so a known package name is the second way in — otherwise a
        // perfectly installed Spotify reads as "no such app".
        val pkg = match?.second
            ?: KNOWN_PACKAGES[appKey(raw)]?.takeIf { isInstalled(it) }
            ?: return@withContext "I couldn't find an app called '$raw' on this phone."

        val intent = context.packageManager.getLaunchIntentForPackage(pkg)
            ?: return@withContext "${match?.first ?: raw} can't be opened from here."
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        withContext(Dispatchers.Main) { context.startActivity(intent) }
        "Opened ${match?.first ?: raw}."
    }

    /** "today at 8:12 pm" — a note without a when is nearly useless. */
    private fun noteWhen(millis: Long): String = try {
        Instant.ofEpochMilli(millis)
            .atZone(ZoneId.systemDefault())
            .format(DateTimeFormatter.ofPattern("d MMM, h:mm a"))
    } catch (e: Exception) {
        "undated"
    }

    private fun isInstalled(pkg: String): Boolean = try {
        context.packageManager.getPackageInfo(pkg, 0)
        true
    } catch (e: Exception) {
        false
    }

    /** Everything the launcher would show; requires the launcher <queries> entry. */
    private fun installedApps(): List<Pair<String, String>> {
        val pm = context.packageManager
        val launcher = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        return pm.queryIntentActivities(launcher, 0)
            .mapNotNull { info ->
                val pkg = info.activityInfo?.packageName ?: return@mapNotNull null
                info.loadLabel(pm).toString().trim() to pkg
            }
            .filter { it.first.isNotEmpty() }
            .distinctBy { it.second }
    }

    /** "You Tube" and "YouTube" are the same app. */
    private fun appKey(name: String): String =
        name.lowercase().filter { it.isLetterOrDigit() }

    private companion object {
        /** Tools that already answer in the words she would say. */
        val SELF_SPEAKING = setOf(
            "call_contact",
            "open_app",
            "open_settings",
            "set_volume",
            "media_control",
            "flashlight",
            "set_alarm",
            "set_timer",
            "set_reminder",
            "cancel_reminder",
            "save_note",
            "remember_fact",
        )

        /** Apps people ask for by name whose package the launcher query may miss. */
        val KNOWN_PACKAGES = mapOf(
            "spotify" to "com.spotify.music",
            "instagram" to "com.instagram.android",
            "whatsapp" to "com.whatsapp",
            "youtube" to "com.google.android.youtube",
            "netflix" to "com.netflix.mediaclient",
            "gmail" to "com.google.android.gm",
            "maps" to "com.google.android.apps.maps",
            "telegram" to "org.telegram.messenger",
            "snapchat" to "com.snapchat.android",
            "facebook" to "com.facebook.katana",
            "chrome" to "com.android.chrome",
            "paytm" to "net.one97.paytm",
            "swiggy" to "in.swiggy.android",
            "zomato" to "com.application.zomato",
            "hotstar" to "in.startv.hotstar",
            "primevideo" to "com.amazon.avod.thirdpartyclient",
        )
    }

    /**
     * A failed relay is reported as text, not thrown: the model can then tell
     * the user the laptop didn't answer instead of the whole turn collapsing.
     */
    private suspend fun laptop(relay: RelayClient, tool: String, args: JSONObject): String =
        try {
            relay.call(tool, args)
        } catch (e: RelayException) {
            e.message ?: "The laptop didn't answer."
        } catch (e: Exception) {
            "The laptop isn't reachable right now."
        }

    /**
     * Tools whose return value is the reply itself, not a report about it.
     *
     * The brain speaks these straight back instead of spending a round trip
     * asking the model to paraphrase "Calling mum." into "Calling mum." — that
     * second request is most of what made an action feel slow.
     */
    fun speaksForItself(name: String): Boolean = name in SELF_SPEAKING

    private fun objectSchema(
        vararg properties: Pair<String, String>,
        /** Names that may be omitted; every other declared property is required. */
        optional: Set<String> = emptySet(),
    ): JSONObject {
        val props = JSONObject()
        val required = JSONArray()
        for ((name, description) in properties) {
            props.put(
                name,
                JSONObject()
                    .put("type", "STRING")
                    .put("description", description),
            )
            if (name !in optional) required.put(name)
        }
        return JSONObject()
            .put("type", "OBJECT")
            .put("properties", props)
            .put("required", required)
    }
}

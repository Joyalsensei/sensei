package com.sensei.phone.brain

import com.sensei.phone.memory.MemoryStore
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.time.LocalDateTime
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

class ToolRegistry(private val memory: MemoryStore) {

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
            name = "get_current_time",
            description = "Get the phone's current date, time and weekday.",
            scope = ToolScope.BOTH,
            parameters = objectSchema(),
        ) {
            LocalDateTime.now()
                .format(DateTimeFormatter.ofPattern("EEEE, d MMMM yyyy, h:mm a"))
        },
    )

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

    private fun objectSchema(vararg properties: Pair<String, String>): JSONObject {
        val props = JSONObject()
        val required = JSONArray()
        for ((name, description) in properties) {
            props.put(
                name,
                JSONObject()
                    .put("type", "STRING")
                    .put("description", description),
            )
            required.put(name)
        }
        return JSONObject()
            .put("type", "OBJECT")
            .put("properties", props)
            .put("required", required)
    }
}

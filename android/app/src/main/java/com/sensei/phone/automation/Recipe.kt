package com.sensei.phone.automation

import org.json.JSONObject

/**
 * One step of a recorded recipe.
 *
 * The step vocabulary is deliberately tiny and fixed. The model's only job is
 * choosing *which* recipe to run and filling its blanks — it never invents a
 * tap, a coordinate or a screen. A recipe that can't be expressed in these
 * steps doesn't get recorded.
 */
data class RecipeStep(
    val type: String,
    val text: String = "",
    val ms: Long = 0L,
)

/**
 * A named, replayable set of taps inside one app.
 *
 * `destructive` marks a recipe whose final action sends, pays or deletes.
 * Those need the user's spoken yes before they run — see [AutomationRunner].
 */
data class Recipe(
    val name: String,
    val title: String,
    val app: String,
    val destructive: Boolean,
    val steps: List<RecipeStep>,
) {
    /** Blanks like `{{message}}` that the caller has to fill in. */
    val placeholders: Set<String> = placeholdersIn(steps)

    /** Every placeholder that still has no value. */
    fun missing(values: Map<String, String>): Set<String> =
        placeholders.filter { values[it].isNullOrBlank() }.toSet()

    /** Copy of the steps with the blanks filled. */
    fun fill(values: Map<String, String>): List<RecipeStep> =
        steps.map { step ->
            var text = step.text
            for ((key, value) in values) {
                if (value.isNotBlank()) text = text.replace("{{$key}}", value)
            }
            step.copy(text = text)
        }

    companion object {
        /** Step types the runner knows how to perform; anything else is dropped. */
        val ALLOWED = setOf("wait", "tap", "type", "send", "back", "home", "scroll")

        /** A recipe longer than this is a mistake, not an automation. */
        const val MAX_STEPS = 24

        private val PLACEHOLDER = Regex("\\{\\{([a-zA-Z0-9_]+)}}")

        fun placeholdersIn(steps: List<RecipeStep>): Set<String> =
            steps.flatMap { step ->
                PLACEHOLDER.findAll(step.text).map { it.groupValues[1] }.toList()
            }.toSet()

        /** Parse one recipe, or null when it's malformed enough to be unsafe. */
        fun from(json: JSONObject): Recipe? {
            val name = json.optString("name").trim()
            val app = json.optString("app").trim()
            if (name.isEmpty() || app.isEmpty()) return null
            val raw = json.optJSONArray("steps") ?: return null

            val steps = mutableListOf<RecipeStep>()
            for (index in 0 until raw.length()) {
                val step = raw.optJSONObject(index) ?: continue
                val type = step.optString("type").trim().lowercase()
                if (type !in ALLOWED) continue
                steps += RecipeStep(
                    type = type,
                    text = step.optString("text"),
                    ms = step.optLong("ms", 0L),
                )
            }
            if (steps.isEmpty()) return null

            return Recipe(
                name = name,
                title = json.optString("title").ifBlank { name },
                app = app,
                destructive = json.optBoolean("destructive", false),
                steps = steps.take(MAX_STEPS),
            )
        }
    }
}

package com.sensei.phone.automation

import android.content.Context
import org.json.JSONObject

/**
 * The recipe shelf — read-only, from `assets/recipes.json`.
 *
 * Recipes ship inside the APK and are never written by the model. That is the
 * whole safety argument: the model can choose among recipes, but it cannot
 * author one, so there is no path from "a sentence the user said" to "a tap she
 * was never told to make".
 *
 * Parsed once and cached; a broken file yields an empty shelf rather than a
 * crash, and the tool then says plainly that there's nothing to run.
 */
object RecipeStore {

    private const val ASSET = "recipes.json"

    @Volatile
    private var cache: List<Recipe>? = null

    fun all(context: Context): List<Recipe> = cache ?: load(context).also { cache = it }

    /** Look up by exact name ("message_mum") or by the spoken title. */
    fun find(context: Context, name: String): Recipe? {
        val wanted = name.trim()
        if (wanted.isEmpty()) return null
        val key = wanted.lowercase().replace(' ', '_')
        return all(context).firstOrNull {
            it.name.lowercase() == key ||
                it.name.lowercase() == wanted.lowercase() ||
                it.title.lowercase() == wanted.lowercase()
        }
    }

    /** One sentence the user can hear: what's available, and what's missing. */
    fun describe(context: Context): String {
        val recipes = all(context)
        if (recipes.isEmpty()) {
            return "I don't have any automation recipes installed."
        }
        val menu = recipes.joinToString("; ") { recipe ->
            val blanks = if (recipe.placeholders.isEmpty()) "" else ", needs ${recipe.placeholders.joinToString(" and ")}"
            "${recipe.name} — ${recipe.title}$blanks"
        }
        val readiness = if (AutomationService.isReady()) {
            "Accessibility is on, so I can run them."
        } else {
            "Accessibility is off, so turn SENSEI on in Settings, Accessibility first."
        }
        return "$menu. $readiness"
    }

    private fun load(context: Context): List<Recipe> {
        return try {
            val raw = context.assets.open(ASSET).bufferedReader().use { it.readText() }
            val root = JSONObject(raw)
            val array = root.optJSONArray("recipes") ?: return emptyList()
            (0 until array.length()).mapNotNull { index ->
                array.optJSONObject(index)?.let { Recipe.from(it) }
            }
        } catch (e: Exception) {
            emptyList()
        }
    }
}

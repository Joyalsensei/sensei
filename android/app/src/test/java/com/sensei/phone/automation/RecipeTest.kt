package com.sensei.phone.automation

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The recipe parser is the gate between "a recipe someone wrote" and "a list of
 * taps she is allowed to make". Everything downstream trusts it, so these tests
 * are about what it refuses at least as much as what it accepts.
 */
class RecipeTest {

    private fun recipe(raw: String): Recipe? = Recipe.from(JSONObject(raw))

    private fun stepsJson(vararg types: String): JSONObject = JSONObject()
        .put("name", "test_recipe")
        .put("app", "com.example.app")
        .put(
            "steps",
            JSONArray().apply {
                for (type in types) put(JSONObject().put("type", type))
            },
        )

    // ── what it accepts ─────────────────────────────────────────────────────

    @Test
    fun parses_a_complete_recipe() {
        val parsed = recipe(
            """
            {
              "name": "youtube_search",
              "title": "Search YouTube",
              "app": "com.google.android.youtube",
              "destructive": false,
              "steps": [
                {"type": "wait", "ms": 1500},
                {"type": "tap", "text": "Search"},
                {"type": "type", "text": "{{query}}"}
              ]
            }
            """.trimIndent(),
        )

        assertNotNull(parsed)
        assertEquals("youtube_search", parsed!!.name)
        assertEquals("Search YouTube", parsed.title)
        assertEquals("com.google.android.youtube", parsed.app)
        assertEquals(3, parsed.steps.size)
        assertEquals(1500L, parsed.steps[0].ms)
        assertEquals("{{query}}", parsed.steps[2].text)
    }

    @Test
    fun a_missing_title_falls_back_to_the_name() {
        val parsed = recipe("""{"name":"n","app":"a","steps":[{"type":"back"}]}""")
        assertEquals("n", parsed!!.title)
    }

    @Test
    fun destructive_is_off_unless_declared() {
        assertEquals(false, recipe("""{"name":"n","app":"a","steps":[{"type":"back"}]}""")!!.destructive)
        assertEquals(
            true,
            recipe("""{"name":"n","app":"a","destructive":true,"steps":[{"type":"send","text":"Send"}]}""")!!.destructive,
        )
    }

    @Test
    fun step_types_are_lowercased() {
        // Hand-written JSON shouldn't silently drop "Tap".
        val parsed = recipe("""{"name":"n","app":"a","steps":[{"type":"Tap","text":"Search"}]}""")
        assertEquals("tap", parsed!!.steps.single().type)
    }

    // ── what it refuses ────────────────────────────────────────────────────

    @Test
    fun refuses_a_recipe_without_a_name() {
        assertNull(recipe("""{"app":"a","steps":[{"type":"back"}]}"""))
    }

    @Test
    fun refuses_a_recipe_without_an_app() {
        assertNull(recipe("""{"name":"n","steps":[{"type":"back"}]}"""))
    }

    @Test
    fun refuses_a_recipe_with_no_steps() {
        assertNull(recipe("""{"name":"n","app":"a","steps":[]}"""))
    }

    @Test
    fun refuses_a_recipe_whose_only_steps_are_unknown() {
        // Unknown types are dropped; if that empties the recipe, running it
        // would "succeed" without touching anything, which is a lie.
        assertNull(recipe("""{"name":"n","app":"a","steps":[{"type":"teleport"},{"type":"pay_all"}]}"""))
    }

    @Test
    fun drops_unknown_steps_and_keeps_the_rest() {
        val parsed = recipe(
            """{"name":"n","app":"a","steps":[{"type":"tap","text":"Search"},{"type":"teleport"},{"type":"back"}]}""",
        )
        assertEquals(listOf("tap", "back"), parsed!!.steps.map { it.type })
    }

    @Test
    fun caps_a_runaway_recipe() {
        val recipe = JSONObject().put("name", "n").put("app", "a")
        val steps = JSONArray()
        repeat(60) { steps.put(JSONObject().put("type", "wait").put("ms", 10)) }
        recipe.put("steps", steps)

        assertEquals(Recipe.MAX_STEPS, Recipe.from(recipe)!!.steps.size)
    }

    // ── blanks ─────────────────────────────────────────────────────────────

    @Test
    fun finds_every_placeholder() {
        val parsed = recipe(
            """{"name":"n","app":"a","steps":[
                 {"type":"type","text":"{{message}}"},
                 {"type":"type","text":"Hi {{name}}, about {{topic}}"}
               ]}""",
        )
        assertEquals(setOf("message", "name", "topic"), parsed!!.placeholders)
    }

    @Test
    fun reports_which_blanks_are_still_empty() {
        val parsed = recipe(
            """{"name":"n","app":"a","steps":[{"type":"type","text":"{{message}}"},{"type":"type","text":"{{query}}"}]}""",
        )!!
        assertEquals(setOf("message", "query"), parsed.missing(emptyMap()))
        assertEquals(setOf("query"), parsed.missing(mapOf("message" to "running late")))
        assertTrue(parsed.missing(mapOf("message" to "x", "query" to "y")).isEmpty())
    }

    @Test
    fun blank_values_do_not_count_as_filled() {
        val parsed = recipe("""{"name":"n","app":"a","steps":[{"type":"type","text":"{{message}}"}]}""")!!
        assertEquals(setOf("message"), parsed.missing(mapOf("message" to "   ")))
    }

    @Test
    fun fills_every_occurrence_across_steps() {
        val parsed = recipe(
            """{"name":"n","app":"a","steps":[
                 {"type":"type","text":"{{message}}"},
                 {"type":"send","text":"{{message}}"},
                 {"type":"tap","text":"Send"}
               ]}""",
        )!!
        val filled = parsed.fill(mapOf("message" to "running late"))
        assertEquals("running late", filled[0].text)
        assertEquals("running late", filled[1].text)
        assertEquals("Send", filled[2].text)
    }

    @Test
    fun fill_leaves_untouched_steps_alone() {
        val parsed = recipe(
            """{"name":"n","app":"a","steps":[{"type":"wait","ms":900},{"type":"back"}]}""",
        )!!
        val filled = parsed.fill(mapOf("message" to "ignored"))
        assertEquals(900L, filled[0].ms)
        assertEquals("back", filled[1].type)
        assertFalse(filled[0].text.contains("ignored"))
    }
}

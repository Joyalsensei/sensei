package com.sensei.phone.automation

import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The three gates between "she said she'd do it" and "the phone did it".
 *
 * These matter more than the parser: a wrong allow here means a message sends
 * without permission. So each refusal is tested by name, and the allow path is
 * tested too — a gate that refuses everything is also a bug.
 */
class AutomationGateTest {

    private fun recipe(
        destructive: Boolean = false,
        text: String = "{{message}}",
    ) = Recipe(
        name = "test",
        title = "Test recipe",
        app = "com.example.app",
        destructive = destructive,
        steps = listOf(
            RecipeStep(type = "type", text = text),
            RecipeStep(type = "send", text = "Send"),
        ),
    )

    @Test
    fun refuses_when_accessibility_is_off() {
        val refusal = AutomationGate.refusal(
            recipe = recipe(),
            values = mapOf("message" to "hi"),
            confirmed = true,
            accessibilityReady = false,
        )
        assertNotNull(refusal)
        assertTrue(refusal!!.contains("Accessibility is off"))
        assertTrue(refusal.contains("Settings"))
    }

    @Test
    fun accessibility_is_checked_before_confirmation() {
        // Both are wrong; the user should hear the fixable, fundamental one.
        val refusal = AutomationGate.refusal(
            recipe = recipe(destructive = true),
            values = emptyMap(),
            confirmed = false,
            accessibilityReady = false,
        )
        assertTrue(refusal!!.contains("Accessibility is off"))
    }

    @Test
    fun a_destructive_recipe_needs_an_explicit_yes() {
        val refusal = AutomationGate.refusal(
            recipe = recipe(destructive = true),
            values = mapOf("message" to "running late"),
            confirmed = false,
            accessibilityReady = true,
        )
        assertNotNull(refusal)
        assertTrue(refusal!!.contains("yes first"))
    }

    @Test
    fun a_destructive_recipe_runs_with_a_yes() {
        assertNull(
            AutomationGate.refusal(
                recipe = recipe(destructive = true),
                values = mapOf("message" to "running late"),
                confirmed = true,
                accessibilityReady = true,
            ),
        )
    }

    @Test
    fun a_safe_recipe_needs_no_confirmation() {
        assertNull(
            AutomationGate.refusal(
                recipe = recipe(destructive = false),
                values = mapOf("message" to "lofi"),
                confirmed = false,
                accessibilityReady = true,
            ),
        )
    }

    @Test
    fun a_missing_blank_is_named_before_the_run() {
        val refusal = AutomationGate.refusal(
            recipe = recipe(destructive = false),
            values = emptyMap(),
            confirmed = true,
            accessibilityReady = true,
        )
        assertNotNull(refusal)
        assertTrue(refusal!!.contains("message"))
    }

    @Test
    fun a_blank_string_is_not_a_filled_blank() {
        // "  " would otherwise type a single space and tap Send.
        val refusal = AutomationGate.refusal(
            recipe = recipe(destructive = true),
            values = mapOf("message" to "   "),
            confirmed = true,
            accessibilityReady = true,
        )
        assertNotNull(refusal)
        assertTrue(refusal!!.contains("message"))
    }

    @Test
    fun the_confirmation_before_the_blank_check_matters() {
        // Missing text is easier to fix, but asking for a yes first prevents a
        // model from treating "what should it say?" as permission to send.
        val refusal = AutomationGate.refusal(
            recipe = recipe(destructive = true),
            values = emptyMap(),
            confirmed = false,
            accessibilityReady = true,
        )
        assertTrue(refusal!!.contains("yes first"))
    }
}

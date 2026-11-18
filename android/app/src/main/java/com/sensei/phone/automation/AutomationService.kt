package com.sensei.phone.automation

import android.accessibilityservice.AccessibilityService
import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext

/**
 * The deterministic half of in-app automation.
 *
 * She can open an app, tap a label, type into a field, scroll, and go back —
 * nothing more. There are no coordinates, no screenshots and no vision: every
 * action is a named accessibility action against a node that says the right
 * words. That is why this can be trusted with a message and vision-driven
 * tapping cannot.
 *
 * The trade-off is honest: a changed screen or a renamed button breaks a
 * recipe, so a recipe reports exactly which step it couldn't find instead of
 * tapping nearby and hoping.
 */
class AutomationService : AccessibilityService() {

    override fun onServiceConnected() {
        super.onServiceConnected()
        instance = this
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        // Recipes are pull-based; nothing to do on events.
    }

    override fun onInterrupt() {}

    override fun onUnbind(intent: Intent?): Boolean {
        if (instance === this) instance = null
        return super.onUnbind(intent)
    }

    override fun onDestroy() {
        if (instance === this) instance = null
        super.onDestroy()
    }

    /** Replay [steps] in order; returns a sentence for the user either way. */
    suspend fun perform(recipe: Recipe, steps: List<RecipeStep>): String {
        var done = 0
        for (step in steps) {
            val ok = when (step.type) {
                "wait" -> {
                    delay(step.ms.coerceIn(0L, 10_000L))
                    true
                }
                "tap", "send" -> tap(step.text)
                "type" -> type(step.text)
                "back" -> performGlobalAction(GLOBAL_ACTION_BACK)
                "home" -> performGlobalAction(GLOBAL_ACTION_HOME)
                "scroll" -> scroll()
                else -> false
            }
            if (!ok) {
                return "I got ${done} of ${steps.size} steps into ${recipe.title} and couldn't " +
                    "find \"${step.text.ifBlank { step.type }}\". Nothing else was touched."
            }
            done++
            delay(STEP_PAUSE_MS)
        }
        return "Done — ${recipe.title}."
    }

    private fun tap(label: String): Boolean {
        val node = findNode(label) ?: return false
        return node.performAction(AccessibilityNodeInfo.ACTION_CLICK)
    }

    private fun type(text: String): Boolean {
        val field = editable(rootInActiveWindow) ?: return false
        field.performAction(AccessibilityNodeInfo.ACTION_FOCUS)
        val args = Bundle().apply {
            putCharSequence(
                AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE,
                text,
            )
        }
        return field.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)
    }

    private fun scroll(): Boolean {
        val root = rootInActiveWindow ?: return false
        return root.performAction(AccessibilityNodeInfo.ACTION_SCROLL_FORWARD)
    }

    /**
     * The node that says [label], preferring an exact match, then walking up to
     * the nearest clickable ancestor (labels are usually children of the button).
     */
    private fun findNode(label: String): AccessibilityNodeInfo? {
        val wanted = label.trim()
        if (wanted.isEmpty()) return null
        val root = rootInActiveWindow ?: return null
        val matches = try {
            root.findAccessibilityNodeInfosByText(wanted)
        } catch (e: Exception) {
            null
        } ?: return null

        val exact = matches.firstOrNull {
            it.text?.toString()?.trim().equals(wanted, ignoreCase = true)
        }
        return clickable(exact ?: matches.firstOrNull() ?: return null)
    }

    private fun clickable(start: AccessibilityNodeInfo): AccessibilityNodeInfo {
        var node: AccessibilityNodeInfo? = start
        var depth = 0
        while (node != null && depth < 6) {
            if (node.isClickable) return node
            node = node.parent
            depth++
        }
        return start
    }

    /** The first editable field anywhere under [node]. */
    private fun editable(node: AccessibilityNodeInfo?): AccessibilityNodeInfo? {
        node ?: return null
        if (node.isEditable || node.className?.contains("EditText") == true) return node
        for (index in 0 until node.childCount) {
            editable(node.getChild(index))?.let { return it }
        }
        return null
    }

    companion object {
        /** Fan-out: the tool layer needs the live service to act at all. */
        @Volatile
        internal var instance: AutomationService? = null
            private set

        fun isReady(): Boolean = instance != null

        private const val STEP_PAUSE_MS = 250L
    }
}

/**
 * The only way a recipe gets run.
 *
 * Three gates, in order: accessibility is on, the blanks are filled, and — for
 * anything that sends, pays or deletes — the user has already said yes. A
 * recipe opened without that last yes stops before the send step and asks.
 */
object AutomationRunner {

    suspend fun run(
        context: Context,
        recipe: Recipe,
        values: Map<String, String>,
        confirmed: Boolean,
    ): String = withContext(Dispatchers.Default) {
        AutomationGate.refusal(
            recipe = recipe,
            values = values,
            confirmed = confirmed,
            accessibilityReady = AutomationService.isReady(),
        )?.let { return@withContext it }

        // The gate just checked this; null means the service stopped between
        // the check and here, which must refuse rather than pretend.
        val service = AutomationService.instance
            ?: return@withContext "The accessibility service went away. Ask me again."

        val launch = context.packageManager.getLaunchIntentForPackage(recipe.app)
            ?: return@withContext "I couldn't find that app on this phone."

        launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        try {
            context.startActivity(launch)
        } catch (e: Exception) {
            return@withContext "Android wouldn't open that app for me."
        }

        // Give the app a moment to draw before the first tap.
        delay(STARTUP_PAUSE_MS)
        service.perform(recipe, recipe.fill(values))
    }

    private const val STARTUP_PAUSE_MS = 1_200L
}

/**
 * The three things that have to be true before a recipe may touch the phone,
 * with no Android in the way so they can be tested on a plain JVM.
 *
 * Returns the sentence to speak when the run is refused, or `null` to allow it.
 * Order matters: the accessibility grant is about what's possible, the
 * confirmation is about what's permitted, and the blanks are about what's
 * missing — a user should hear the most fundamental reason first.
 */
object AutomationGate {

    fun refusal(
        recipe: Recipe,
        values: Map<String, String>,
        confirmed: Boolean,
        accessibilityReady: Boolean,
    ): String? {
        if (!accessibilityReady) {
            return "Accessibility is off, so I can't tap through that app. " +
                "Turn SENSEI on in Settings, Accessibility, and ask me again."
        }
        if (recipe.destructive && !confirmed) {
            return "That one can send something, so I need a yes first. " +
                "Say \"yes, run it\" and I will."
        }
        val missing = recipe.missing(values)
        if (missing.isNotEmpty()) {
            return "I need the ${missing.joinToString(" and ")} for that one."
        }
        return null
    }
}

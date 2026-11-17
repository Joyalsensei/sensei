package com.sensei.phone.brain

import com.sensei.phone.control.PhoneControls
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/**
 * The handful of commands that shouldn't wait for a model.
 *
 * "Call mum" is an instruction, not a question: two network round trips before
 * the dialer opens makes the phone slower than doing it with a thumb, which is
 * the whole thing a hands-free assistant is supposed to fix.
 *
 * Matching is deliberately strict — it only fires on a short phrase that starts
 * with a calling verb *and* names a real contact (or is a number), so "call it a
 * day" or "phone etiquette" still goes to the brain.
 */
class QuickActions(private val controls: PhoneControls) {

    suspend fun handle(text: String): String? {
        val said = text.trim().trimEnd('.', '!', '?', ',')
        val who = CALL.find(said)?.groupValues?.get(1)?.trim().orEmpty()
        // A long tail is a sentence about calling, not a call.
        if (who.isEmpty() || who.split(' ').size > 4) return null

        val dialable = who.count { it.isDigit() } >= 3 && who.count { it.isLetter() } == 0
        if (!dialable) {
            // The contact lookup is the guard: no such person means let the model
            // work out what they actually meant.
            val known = withContext(Dispatchers.IO) { controls.numberFor(who) != null }
            if (!known) return null
        }
        return withContext(Dispatchers.Main) { controls.call(who) }
    }

    private companion object {
        val CALL = Regex("^(?:call|dial|phone|ring)\\s+(?:up\\s+)?(.+)$", RegexOption.IGNORE_CASE)
    }
}

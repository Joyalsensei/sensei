package com.sensei.phone.control

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch

/**
 * The unlock trigger.
 *
 * `USER_PRESENT` is the one broadcast that means "the phone is open and the
 * user is looking at it" — it fires after the lock screen, not when the screen
 * merely wakes. All the judgement (quiet hours, four-hour gap, two a day, is
 * there a fact worth asking about) lives in [TriggeredQuestions]; this only
 * hands it the moment.
 */
class UnlockReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_USER_PRESENT) return
        val pending = goAsync()
        CoroutineScope(Dispatchers.IO).launch {
            try {
                TriggeredQuestions.maybeAsk(context, "unlock")
            } catch (e: Exception) {
                // A missed question is not a reason to crash the receiver.
            } finally {
                pending.finish()
            }
        }
    }
}

package com.sensei.phone.brain

import org.json.JSONArray
import java.io.IOException
import java.net.ConnectException
import java.net.SocketTimeoutException
import java.net.UnknownHostException

/**
 * One provider that can play a turn of the agent loop.
 *
 * The brain keeps its conversation in Gemini's shape (`parts` of `text`,
 * `functionCall`, `functionResponse`), so every provider is adapted to that
 * shape rather than the brain being rewritten per vendor.
 */
interface LlmClient {
    /** Provider name for messages, e.g. "Groq". */
    val name: String

    suspend fun generate(
        system: String,
        contents: JSONArray,
        declarations: JSONArray,
    ): ModelReply

    /**
     * The same turn, but the answer's words are handed over as they arrive.
     *
     * Waiting for a whole reply before speaking is what made a turn feel long:
     * the user sat in silence through every sentence the model had not finished
     * yet. A provider that can't stream falls back to one shot, so callers can
     * always use this.
     */
    suspend fun stream(
        system: String,
        contents: JSONArray,
        declarations: JSONArray,
        onText: suspend (String) -> Unit,
    ): ModelReply {
        val reply = generate(system, contents, declarations)
        reply.text?.takeIf { it.isNotBlank() }?.let { onText(it) }
        return reply
    }
}

/**
 * Name a transport failure in words the user can act on.
 *
 * A phone with no data, a captive portal and a dead DNS server all look the
 * same from inside OkHttp, and its raw message ("Unable to resolve host ...")
 * reads to the user as a vague connection error they can't do anything about.
 */
fun networkText(e: IOException): String = when (e) {
    is UnknownHostException -> "This phone has no internet — check Wi-Fi or mobile data."
    is SocketTimeoutException -> "The network is too slow to answer right now."
    is ConnectException -> "Couldn't reach the AI service — is the phone online?"
    else -> "Network problem: ${e.message ?: "the request didn't go through"}."
}

/**
 * Try providers in order, starting with whichever answered last time.
 *
 * A provider that throws [BrainException] has already exhausted its own model
 * chain, so the next provider's free quota is the right next step rather than
 * failing a turn the user has to retype.
 */
class LlmChain(providers: List<LlmClient>) : LlmClient {

    private val clients: List<LlmClient> = providers.toList()

    /** Index of the provider that answered last — tried first next turn. */
    private var preferred = 0

    /**
     * Providers that just said their quota is gone, and when to try again.
     *
     * Without this, an exhausted key is asked first on every single turn: the
     * user pays a failed request, waits for it, and burns more of the *other*
     * provider's quota in the meantime. The cooldown is shorter than a daily
     * reset because per-minute limits clear on their own and a turn shouldn't
     * be blocked on one.
     */
    private val coolingUntil = HashMap<Int, Long>()

    /**
     * EWMA of the time to the first spoken word, per provider. A provider that
     * answers in 400 ms should not sit behind one that takes 1.5 s just because
     * it happened to win the previous turn.
     */
    private val latencyMs = java.util.concurrent.ConcurrentHashMap<Int, Long>()

    override val name: String
        get() = clients.getOrNull(preferred)?.name ?: "no provider"

    /**
     * Healthy providers first, fastest first; spent ones only as a last resort.
     *
     * The previous winner breaks ties, which keeps a stable provider ahead until
     * there is real evidence that another one starts speaking sooner.
     */
    private fun order(): List<Int> {
        val healthy = clients.indices
            .filterNot { cooling(it) }
            .sortedWith(
                compareBy<Int> { latencyMs[it] ?: Long.MAX_VALUE }
                    .thenBy { if (it == preferred) 0 else 1 },
            )
        return healthy + clients.indices.filter { cooling(it) }
    }

    private fun noteLatency(index: Int, ms: Long) {
        val current = latencyMs[index]
        latencyMs[index] = if (current == null) ms else (current * 3 + ms) / 4
    }

    private fun cooling(index: Int): Boolean =
        (coolingUntil[index] ?: 0L) > System.currentTimeMillis()

    /** "This key is spent" rather than "this request failed". */
    private fun spent(message: String?): Boolean {
        val text = message?.lowercase() ?: return false
        return SPENT_WORDS.any { text.contains(it) }
    }

    private fun failed(index: Int, e: BrainException) {
        val text = e.message ?: return
        when {
            spent(text) -> coolingUntil[index] = System.currentTimeMillis() + COOLDOWN_MS
            // A stall is different from a spent key: it clears on its own, and
            // the provider shouldn't be asked first again for a few turns.
            stalled(text) -> coolingUntil[index] = System.currentTimeMillis() + STALL_COOLDOWN_MS
        }
    }

    private fun stalled(message: String): Boolean {
        val text = message.lowercase()
        return STALL_WORDS.any { text.contains(it) }
    }

    private companion object {
        const val COOLDOWN_MS = 3 * 60_000L
        const val STALL_COOLDOWN_MS = 45_000L

        /** A spoken turn should hand over to the next provider by now. */
        const val TURN_BUDGET_MS = 10_000L

        /** Briefings are written, not conversational; they can take a little longer. */
        const val GENERATE_BUDGET_MS = 15_000L

        val SPENT_WORDS = listOf(
            "quota",
            "rate limit",
            "too many requests",
            "out of free",
            "limit reached",
            "refused",
            "billing",
        )

        val STALL_WORDS = listOf(
            "too slow",
            "timed out",
            "timeout",
            "no internet",
            "couldn't reach",
            "network problem",
        )
    }

    override suspend fun generate(
        system: String,
        contents: JSONArray,
        declarations: JSONArray,
    ): ModelReply {
        if (clients.isEmpty()) {
            throw BrainException("No AI provider is set up — tap Key and add one.")
        }

        var lastProblem: BrainException? = null
        val deadline = System.currentTimeMillis() + GENERATE_BUDGET_MS
        for (index in order()) {
            if (System.currentTimeMillis() >= deadline) break
            val client = clients[index]
            try {
                val reply = client.generate(system, contents, declarations)
                preferred = index
                coolingUntil.remove(index)
                return reply
            } catch (e: BrainException) {
                failed(index, e)
                lastProblem = e
            } catch (e: IOException) {
                // A provider that can't be reached shouldn't end the turn: the
                // other one may still answer over a working route.
                lastProblem = BrainException(networkText(e))
            }
        }

        throw lastProblem ?: BrainException("No AI provider answered.")
    }

    override suspend fun stream(
        system: String,
        contents: JSONArray,
        declarations: JSONArray,
        onText: suspend (String) -> Unit,
    ): ModelReply {
        if (clients.isEmpty()) {
            throw BrainException("No AI provider is set up — tap Key and add one.")
        }

        // Once a word has been spoken out loud, changing provider mid-turn
        // would restart the answer from the top with a different voice
        // halfway through, so the failure is passed on instead.
        var spoke = false
        var lastProblem: BrainException? = null
        val deadline = System.currentTimeMillis() + TURN_BUDGET_MS
        for (index in order()) {
            if (System.currentTimeMillis() >= deadline) break
            val client = clients[index]
            val startedAt = System.nanoTime()
            var firstWordAt = 0L
            val relay: suspend (String) -> Unit = { piece ->
                if (piece.isNotEmpty()) {
                    if (firstWordAt == 0L) {
                        firstWordAt = System.nanoTime()
                        noteLatency(index, (firstWordAt - startedAt) / 1_000_000)
                    }
                    spoke = true
                    onText(piece)
                }
            }
            try {
                val reply = client.stream(system, contents, declarations, relay)
                preferred = index
                coolingUntil.remove(index)
                return reply
            } catch (e: BrainException) {
                failed(index, e)
                if (spoke) throw e
                lastProblem = e
            } catch (e: IOException) {
                if (spoke) throw BrainException(networkText(e))
                lastProblem = BrainException(networkText(e))
            }
        }

        throw lastProblem ?: BrainException("No AI provider answered.")
    }
}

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

    override val name: String
        get() = clients.getOrNull(preferred)?.name ?: "no provider"

    override suspend fun generate(
        system: String,
        contents: JSONArray,
        declarations: JSONArray,
    ): ModelReply {
        if (clients.isEmpty()) {
            throw BrainException("No AI provider is set up — tap Key and add one.")
        }

        // Preferred first, then the rest in their configured order.
        val order = buildList {
            if (preferred in clients.indices) add(preferred)
            for (index in clients.indices) if (index != preferred) add(index)
        }

        var lastProblem: BrainException? = null
        for (index in order) {
            val client = clients[index]
            try {
                val reply = client.generate(system, contents, declarations)
                preferred = index
                return reply
            } catch (e: BrainException) {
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

        val order = buildList {
            if (preferred in clients.indices) add(preferred)
            for (index in clients.indices) if (index != preferred) add(index)
        }

        // Once a word has been spoken out loud, changing provider mid-turn
        // would restart the answer from the top with a different voice
        // halfway through, so the failure is passed on instead.
        var spoke = false
        val relayText: suspend (String) -> Unit = { piece ->
            if (piece.isNotEmpty()) {
                spoke = true
                onText(piece)
            }
        }

        var lastProblem: BrainException? = null
        for (index in order) {
            val client = clients[index]
            try {
                val reply = client.stream(system, contents, declarations, relayText)
                preferred = index
                return reply
            } catch (e: BrainException) {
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

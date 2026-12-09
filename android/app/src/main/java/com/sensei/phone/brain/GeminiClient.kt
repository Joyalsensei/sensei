package com.sensei.phone.brain

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.TimeUnit

class FunctionCall(val name: String, val args: JSONObject)

class ModelReply(
    val content: JSONObject,
    val text: String?,
    val functionCalls: List<FunctionCall>,
)

class BrainException(message: String) : Exception(message)

/**
 * Thin REST client for Gemini's generateContent with function calling.
 *
 * No SDK dependency: the request is small and stable, and this keeps the APK
 * (and the CI build) free of version-alignment surprises.
 *
 * Models are tried in order, but the chain is a *fallback*, not the normal
 * path: the model that answered last time is tried first, a model that 404s is
 * dropped for the session, and a call that never answers is cut off by its own
 * timeout so one silent model can't stall the whole turn.
 */
class GeminiClient(private val apiKey: String) : LlmClient {

    override val name: String = "Gemini"

    /** The model that most recently answered — tried first next turn. */
    private var preferred: String? = null

    /** Models that answered 404 for this key: gone for the rest of the session. */
    private val dead = mutableSetOf<String>()

    private val http = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(READ_TIMEOUT_S, TimeUnit.SECONDS)
        // A model that accepts the request and then says nothing used to sit on
        // the 60s read timeout — two of those in a row is why a turn looked
        // hung. callTimeout caps the whole attempt, including a stalled body.
        .callTimeout(CALL_TIMEOUT_S, TimeUnit.SECONDS)
        .build()

    /** Streaming: readTimeout is the gap between chunks, not the whole answer. */
    private val streamHttp = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(STREAM_READ_TIMEOUT_S, TimeUnit.SECONDS)
        .callTimeout(STREAM_CALL_TIMEOUT_S, TimeUnit.SECONDS)
        .build()

    override suspend fun generate(
        system: String,
        contents: JSONArray,
        declarations: JSONArray,
    ): ModelReply = try {
        generateOnce(system, contents, declarations)
    } catch (e: BrainException) {
        if (!wantsSignature(e)) throw e
        generateOnce(system, accepted(contents), declarations)
    }

    private suspend fun generateOnce(
        system: String,
        contents: JSONArray,
        declarations: JSONArray,
    ): ModelReply = withContext(Dispatchers.IO) {
        val startedAt = System.nanoTime()
        val order = (listOfNotNull(preferred) + MODELS).distinct().filterNot { it in dead }
        var sawQuota = false
        var lastProblem = ""

        for (model in order) {
            if (elapsedMs(startedAt) > TURN_BUDGET_MS) break
            when (val attempt = callModel(model, system, contents, declarations)) {
                is Attempt.Ok -> {
                    preferred = model
                    return@withContext attempt.reply
                }
                is Attempt.Gone -> {
                    // 404: removed/renamed server-side. Retrying it next turn
                    // just burns a round trip and is what surfaced Google's
                    // "update your code" text to the user.
                    dead += model
                    lastProblem = attempt.message
                }
                is Attempt.Stalled -> throw BrainException(attempt.message)
                is Attempt.Busy -> {
                    sawQuota = true
                    lastProblem = attempt.message
                    // A per-minute 429 clears on its own, and the provider says
                    // when. Waiting once beats failing a turn the user has to
                    // retype.
                    if (attempt.waitMs in 1..MAX_INLINE_WAIT_MS &&
                        elapsedMs(startedAt) + attempt.waitMs < TURN_BUDGET_MS
                    ) {
                        delay(attempt.waitMs)
                        val retry = callModel(model, system, contents, declarations)
                        if (retry is Attempt.Ok) {
                            preferred = model
                            return@withContext retry.reply
                        }
                    }
                }
                is Attempt.Fatal -> throw BrainException(attempt.message)
            }
        }

        throw BrainException(
            when {
                sawQuota -> QUOTA_MESSAGE
                lastProblem.isNotBlank() -> lastProblem
                else -> "Gemini isn't answering right now — try me again in a moment."
            },
        )
    }

    private fun callModel(
        model: String,
        system: String,
        contents: JSONArray,
        declarations: JSONArray,
    ): Attempt {
        val body = JSONObject()
            .put(
                "systemInstruction",
                JSONObject().put(
                    "parts",
                    JSONArray().put(JSONObject().put("text", system)),
                ),
            )
            .put("contents", contents)
            .put(
                "tools",
                JSONArray().put(JSONObject().put("functionDeclarations", declarations)),
            )
            .put(
                "generationConfig",
                JSONObject()
                    .put("temperature", 0.7)
                    .put("maxOutputTokens", MAX_ANSWER_TOKENS)
                    // Thinking models otherwise spend 10s+ reasoning about
                    // "what time is it" before saying a word. "low" keeps a
                    // spoken turn feeling like a conversation.
                    .put("thinkingConfig", JSONObject().put("thinkingLevel", "low")),
            )

        val request = Request.Builder()
            .url("https://generativelanguage.googleapis.com/v1beta/models/$model:generateContent")
            .header("x-goog-api-key", apiKey)
            .post(body.toString().toRequestBody(JSON))
            .build()

        return try {
            http.newCall(request).execute().use { response ->
                val raw = response.body?.string().orEmpty()
                when {
                    response.isSuccessful -> Attempt.Ok(parse(raw))
                    response.code == 404 -> Attempt.Gone(errorText(raw))
                    response.code == 429 || response.code in SERVER_BUSY ->
                        Attempt.Busy(errorText(raw), retryWaitMs(response, raw))
                    else -> Attempt.Fatal(fatalText(response.code, errorText(raw)))
                }
            }
        } catch (e: IOException) {
            // Timeout or no network: the route, not this model's quota. Another
            // model on the same route only doubles the wait.
            Attempt.Stalled(networkText(e))
        }
    }

    // ── Streaming ───────────────────────────────────────────────────────────

    /**
     * Same models, same tools, but the words arrive as they are written.
     *
     * The short read timeout matters more than the streaming itself: a model
     * that accepts a request and then says nothing is what made a turn take 20
     * seconds, and silence that long is a dead model, not a slow one.
     */
    override suspend fun stream(
        system: String,
        contents: JSONArray,
        declarations: JSONArray,
        onText: suspend (String) -> Unit,
    ): ModelReply = try {
        streamOnce(system, contents, declarations, onText)
    } catch (e: BrainException) {
        // Nothing has been spoken yet if the request was refused outright, so
        // one retry without the offending turns is silent to the user.
        if (!wantsSignature(e)) throw e
        streamOnce(system, accepted(contents), declarations, onText)
    }

    private suspend fun streamOnce(
        system: String,
        contents: JSONArray,
        declarations: JSONArray,
        onText: suspend (String) -> Unit,
    ): ModelReply = withContext(Dispatchers.IO) {
        val startedAt = System.nanoTime()
        val order = (listOfNotNull(preferred) + MODELS).distinct().filterNot { it in dead }
        var lastProblem = ""

        for (model in order) {
            if (elapsedMs(startedAt) > TURN_BUDGET_MS) break
            when (val attempt = streamModel(model, system, contents, declarations, onText)) {
                is Attempt.Ok -> {
                    preferred = model
                    return@withContext attempt.reply
                }
                is Attempt.Gone -> {
                    dead += model
                    lastProblem = attempt.message
                }
                is Attempt.Stalled -> throw BrainException(attempt.message)
                is Attempt.Busy -> lastProblem = attempt.message
                is Attempt.Fatal -> throw BrainException(attempt.message)
            }
        }

        throw BrainException(
            lastProblem.takeIf { it.isNotBlank() }
                ?: "Gemini isn't answering right now — try me again in a moment.",
        )
    }

    private suspend fun streamModel(
        model: String,
        system: String,
        contents: JSONArray,
        declarations: JSONArray,
        onText: suspend (String) -> Unit,
    ): Attempt = withContext(Dispatchers.IO) {
        val body = JSONObject()
            .put(
                "systemInstruction",
                JSONObject().put(
                    "parts",
                    JSONArray().put(JSONObject().put("text", system)),
                ),
            )
            .put("contents", contents)
            .put(
                "tools",
                JSONArray().put(JSONObject().put("functionDeclarations", declarations)),
            )
            .put(
                "generationConfig",
                JSONObject()
                    .put("temperature", 0.7)
                    .put("maxOutputTokens", MAX_ANSWER_TOKENS)
                    .put("thinkingConfig", JSONObject().put("thinkingLevel", "low")),
            )

        val request = Request.Builder()
            .url(
                "https://generativelanguage.googleapis.com/v1beta/models/" +
                    "$model:streamGenerateContent?alt=sse",
            )
            .header("x-goog-api-key", apiKey)
            .post(body.toString().toRequestBody(JSON))
            .build()

        val words = StringBuilder()
        val calls = mutableListOf<FunctionCall>()
        val parts = JSONArray()
        var emitted = false
        /** The most recent signature seen, for a call that arrives without its own. */
        var lastSignature: String? = null

        fun putTogether(): ModelReply {
            val all = JSONArray()
            if (words.isNotBlank()) all.put(JSONObject().put("text", words.toString()))
            for (i in 0 until parts.length()) {
                parts.optJSONObject(i)?.let { all.put(it) }
            }
            return ModelReply(
                content = JSONObject().put("role", "model").put("parts", all),
                text = words.toString().trim().ifEmpty { null },
                functionCalls = calls.toList(),
            )
        }

        try {
            streamHttp.newCall(request).execute().use { response ->
                if (!response.isSuccessful) {
                    val raw = response.body?.string().orEmpty()
                    return@withContext when {
                        response.code == 404 -> Attempt.Gone(errorText(raw))
                        response.code == 429 || response.code in SERVER_BUSY ->
                            Attempt.Busy(errorText(raw), 0L)
                        else -> Attempt.Fatal(fatalText(response.code, errorText(raw)))
                    }
                }
                val source = response.body?.source()
                    ?: return@withContext Attempt.Busy("Gemini sent an empty stream.", 0L)

                while (true) {
                    val line = source.readUtf8Line() ?: break
                    if (!line.startsWith("data:")) continue
                    val payload = line.substring(5).trim()
                    if (payload.isEmpty()) continue
                    val root = try {
                        JSONObject(payload)
                    } catch (e: Exception) {
                        continue
                    }

                    root.optJSONObject("error")?.let { error ->
                        return@withContext if (emitted) {
                            Attempt.Ok(putTogether())
                        } else {
                            Attempt.Busy(error.optString("message").take(200), 0L)
                        }
                    }

                    val chunk = root.optJSONArray("candidates")
                        ?.optJSONObject(0)
                        ?.optJSONObject("content")
                        ?.optJSONArray("parts")
                        ?: continue

                    for (i in 0 until chunk.length()) {
                        val part = chunk.optJSONObject(i) ?: continue
                        // The signature can ride on the thought part that comes
                        // just before the call, so it is read before anything
                        // that skips the part.
                        part.optString("thoughtSignature").takeIf { it.isNotEmpty() }?.let {
                            lastSignature = it
                        }
                        // Reasoning never gets read out loud.
                        if (part.optBoolean("thought")) continue
                        val piece = part.optString("text")
                        if (piece.isNotEmpty()) {
                            words.append(piece)
                            emitted = true
                            onText(piece)
                        }
                        part.optJSONObject("functionCall")?.let { call ->
                            val args = call.optJSONObject("args") ?: JSONObject()
                            calls += FunctionCall(call.optString("name"), args)
                            val echo = JSONObject().put(
                                "functionCall",
                                JSONObject()
                                    .put("name", call.optString("name"))
                                    .put("args", args),
                            )
                            // Gemini 3 signs every function call and rejects the
                            // next request outright if the signature isn't handed
                            // back with it — "function call is missing a
                            // thought_signature in functionCall parts" was this
                            // exact line dropping it.
                            (signatureOf(part, call) ?: lastSignature)?.let {
                                echo.put("thoughtSignature", it)
                            }
                            parts.put(echo)
                        }
                    }
                }
                return@withContext Attempt.Ok(putTogether())
            }
        } catch (e: IOException) {
            // Keep what was already said; a stall before the first word is the
            // route, so hand the turn to the next provider instead of walking
            // the rest of this provider's models over the same broken route.
            if (emitted) Attempt.Ok(putTogether()) else Attempt.Stalled(networkText(e))
        }
    }

    /** Google's error bodies carry a human sentence in error.message; the rest is noise. */
    private fun errorText(raw: String): String {
        val message = try {
            JSONObject(raw).optJSONObject("error")?.optString("message").orEmpty()
        } catch (e: Exception) {
            ""
        }
        return (message.takeIf { it.isNotBlank() } ?: raw).take(200)
    }

    /** How long the provider wants us to wait, from Retry-After or retryDelay. */
    private fun retryWaitMs(response: Response, raw: String): Long {
        response.header("Retry-After")?.trim()?.toDoubleOrNull()?.let {
            return (it * 1000).toLong()
        }
        val match = RETRY_DELAY.find(raw) ?: RETRY_IN_TEXT.find(raw)
        return match?.groupValues?.get(1)?.toDoubleOrNull()?.let { (it * 1000).toLong() } ?: 0L
    }

    /** Never show the user a raw HTTP wall; say what they can do about it. */
    private fun fatalText(code: Int, detail: String): String = when (code) {
        401, 403 -> "That Gemini key was refused — tap Key and check it."
        400 -> "Gemini refused the request ($detail)."
        else -> "Gemini said: $detail"
    }

    private fun parse(raw: String): ModelReply {
        val root = try {
            JSONObject(raw)
        } catch (e: Exception) {
            throw BrainException("Gemini sent something that wasn't JSON.")
        }

        val content = root.optJSONArray("candidates")
            ?.optJSONObject(0)
            ?.optJSONObject("content")
            ?: throw BrainException(
                root.optJSONObject("error")?.optString("message")
                    ?.takeIf { it.isNotBlank() }
                    ?: "Gemini returned no answer.",
            )

        val parts = content.optJSONArray("parts") ?: JSONArray()
        val text = StringBuilder()
        val calls = mutableListOf<FunctionCall>()
        for (i in 0 until parts.length()) {
            val part = parts.optJSONObject(i) ?: continue
            // Reasoning parts are not answer text; never read them aloud.
            if (part.optBoolean("thought")) continue
            part.optString("text").takeIf { it.isNotEmpty() }?.let { text.append(it) }
            part.optJSONObject("functionCall")?.let { call ->
                calls += FunctionCall(
                    name = call.optString("name"),
                    args = call.optJSONObject("args") ?: JSONObject(),
                )
            }
        }

        return ModelReply(
            content = content,
            text = text.toString().trim().ifEmpty { null },
            functionCalls = calls,
        )
    }

    /**
     * The signature Gemini puts on a function call, wherever it put it.
     *
     * The documented place is the part; some responses carry it inside the call.
     * Missing it is not a cosmetic problem: the next request is refused, so both
     * are checked.
     */
    private fun signatureOf(part: JSONObject, call: JSONObject): String? =
        part.optString("thoughtSignature")
            .ifEmpty { call.optString("thoughtSignature") }
            .takeIf { it.isNotEmpty() }

    private fun wantsSignature(e: BrainException): Boolean {
        val text = e.message?.lowercase() ?: return false
        return text.contains("thought_signature") || text.contains("thoughtsignature")
    }

    /**
     * Drop the history that would make the request fail before it starts.
     *
     * A model turn whose function call has no signature is rejected by Gemini 3.
     * That happens when the call came from another provider (Groq and OpenRouter
     * sign nothing) or from a turn answered by this one before the signature was
     * being echoed. The call and the results answering it are removed together —
     * a functionResponse with no call before it is just as invalid.
     */
    private fun accepted(contents: JSONArray): JSONArray {
        val out = JSONArray()
        var droppedCall = false
        for (index in 0 until contents.length()) {
            val message = contents.optJSONObject(index) ?: continue
            val parts = message.optJSONArray("parts") ?: JSONArray()
            if (message.optString("role") == "model" && hasUnsignedCall(parts)) {
                droppedCall = true
                continue
            }
            if (droppedCall && onlyResults(parts)) {
                droppedCall = false
                continue
            }
            droppedCall = false
            out.put(message)
        }
        return out
    }

    private fun hasUnsignedCall(parts: JSONArray): Boolean {
        for (i in 0 until parts.length()) {
            val part = parts.optJSONObject(i) ?: continue
            val call = part.optJSONObject("functionCall") ?: continue
            if (signatureOf(part, call) == null) return true
        }
        return false
    }

    private fun onlyResults(parts: JSONArray): Boolean {
        if (parts.length() == 0) return false
        for (i in 0 until parts.length()) {
            val part = parts.optJSONObject(i) ?: return false
            if (part.optJSONObject("functionResponse") == null) return false
        }
        return true
    }

    private fun elapsedMs(startedAt: Long): Long = (System.nanoTime() - startedAt) / 1_000_000

    private sealed interface Attempt {
        data class Ok(val reply: ModelReply) : Attempt

        /** The model no longer exists for this key (404) — drop it. */
        data class Gone(val message: String) : Attempt

        /** Quota/busy/network: a working model that can't answer right now. */
        data class Busy(val message: String, val waitMs: Long) : Attempt

        /** The route itself stalled; another model on it won't help. */
        data class Stalled(val message: String) : Attempt

        /** The request or key itself is wrong; no other model will help. */
        data class Fatal(val message: String) : Attempt
    }

    private companion object {
        private val JSON = "application/json; charset=utf-8".toMediaType()

        // Order is by what actually answers, measured against this key:
        //   3.6-flash / 3.5-flash  -> 200 (rotate when the free daily cap hits)
        //   3.1-flash-lite         -> 200, and it is the last one standing when
        //                             the bigger models are out of quota
        // Removed on purpose:
        //   2.5-flash       -> 404 "no longer available to new users" (the
        //                      "update your code" text the user was seeing)
        //   flash-latest,
        //   3.8-flash       -> accept the call, then never answer (30s+ timeout)
        // Directly adding new models here is fine; keep only ones proven to
        // reply, because an unresponsive model ahead of a working one makes the
        // app look frozen.
        /**
         * Spoken replies only: output is what a free tier counts most, and half
         * of 1,024 tokens is still several minutes of talking.
         */
        private const val MAX_ANSWER_TOKENS = 512

        private val MODELS = listOf(
            "gemini-3.6-flash",
            "gemini-3.1-flash-lite",
            "gemini-3.5-flash",
            "gemini-3.5-flash-lite",
        )

        private val SERVER_BUSY = setOf(500, 502, 503, 504)

        private val RETRY_DELAY = Regex("\"retryDelay\"\\s*:\\s*\"(\\d+(?:\\.\\d+)?)s\"")
        private val RETRY_IN_TEXT = Regex("retry in (\\d+(?:\\.\\d+)?)s", RegexOption.IGNORE_CASE)

        private const val CONNECT_TIMEOUT_S = 10L
        private const val READ_TIMEOUT_S = 20L
        private const val CALL_TIMEOUT_S = 22L

        /** Stop walking the chain once a turn has already taken this long. */
        private const val TURN_BUDGET_MS = 10_000L

        private const val STREAM_READ_TIMEOUT_S = 6L
        private const val STREAM_CALL_TIMEOUT_S = 60L

        /** Longest single rate-limit wait worth sitting through mid-turn. */
        private const val MAX_INLINE_WAIT_MS = 2_500L

        // Reached only when every provider has failed, so it must not blame
        // one of them.
        private const val QUOTA_MESSAGE =
            "I'm out of free AI quota on every model right now — it resets within a " +
                "minute, so ask me again shortly."
    }
}

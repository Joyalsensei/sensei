package com.sensei.phone.brain

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.TimeUnit

/**
 * Any provider that speaks OpenAI's chat-completions API, with function calling.
 *
 * Groq, OpenRouter and most other inference hosts share this shape, so the
 * transport, the streaming parse and the Gemini↔OpenAI translation live once
 * here and each provider is a handful of lines: base URL, model list, key.
 * Gemini is the exception (its own request and response shape) and keeps its
 * own client; only the *provider* rotation is shared, in [LlmChain].
 *
 * Each model is a separate quota bucket on most free plans, so this walks the
 * list rather than giving up on the first 429, and drops a model that answers
 * 404 instead of retrying a name the provider has retired.
 */
open class OpenAiCompatClient(
    providerName: String,
    protected val apiKey: String,
    private val completionsUrl: String,
    /** Used when the provider has no discovered model list. */
    private val fallbackModels: List<String>,
) : LlmClient {

    override val name: String = providerName

    /** The model that most recently answered — tried first next turn. */
    private var preferred: String? = null

    /** Models that answered 404 for this key: gone for the rest of the session. */
    private val dead = mutableSetOf<String>()

    /**
     * Which models to try, in order.
     *
     * Providers with a stable catalogue inherit this; a provider whose free
     * list changes weekly (OpenRouter) discovers it instead, so a retired model
     * id can't quietly empty the provider.
     */
    protected open suspend fun models(): List<String> = fallbackModels

    private val http = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(READ_TIMEOUT_S, TimeUnit.SECONDS)
        .callTimeout(CALL_TIMEOUT_S, TimeUnit.SECONDS)
        .build()

    /**
     * Used for streaming only, where readTimeout means "silence between
     * tokens" rather than "the whole answer". A dead model is dropped after
     * [STREAM_READ_TIMEOUT_S] of nothing instead of holding the turn.
     */
    private val streamHttp = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(STREAM_READ_TIMEOUT_S, TimeUnit.SECONDS)
        .callTimeout(STREAM_CALL_TIMEOUT_S, TimeUnit.SECONDS)
        .build()

    override suspend fun generate(
        system: String,
        contents: JSONArray,
        declarations: JSONArray,
    ): ModelReply = withContext(Dispatchers.IO) {
        val startedAt = System.nanoTime()
        val order = (listOfNotNull(preferred) + models()).distinct().filterNot { it in dead }
        var lastProblem = ""

        for (model in order) {
            if (elapsedMs(startedAt) > TURN_BUDGET_MS) break
            when (val attempt = callModel(model, system, contents, declarations)) {
                is Attempt.Ok -> {
                    preferred = model
                    return@withContext attempt.reply
                }
                is Attempt.Gone -> {
                    // Removed or renamed upstream: retrying it every turn just
                    // burns a round trip.
                    dead += model
                    lastProblem = attempt.message
                }
                is Attempt.Stalled -> throw BrainException(attempt.message)
                is Attempt.Busy -> {
                    // Each Groq model has its own rate-limit bucket, so the
                    // right move is the next model, not sleeping mid-turn.
                    lastProblem = attempt.message
                }
                is Attempt.Fatal -> throw BrainException(attempt.message)
            }
        }

        throw BrainException(
            lastProblem.takeIf { it.isNotBlank() }
                ?: "$name isn't answering right now — try me again in a moment.",
        )
    }

    private fun callModel(
        model: String,
        system: String,
        contents: JSONArray,
        declarations: JSONArray,
    ): Attempt {
        // Only the fields verified against the live API are sent: extra ones
        // (temperature, reasoning effort) are per-model on Groq and a rejection
        // here reads to the user as "SENSEI is broken".
        val body = JSONObject()
            .put("model", model)
            .put("messages", messages(system, contents))
            .put("max_tokens", MAX_ANSWER_TOKENS)

        val tools = tools(declarations)
        if (tools.length() > 0) {
            body.put("tools", tools)
            body.put("tool_choice", "auto")
        }

        val request = Request.Builder()
            .url(completionsUrl)
            .header("Authorization", "Bearer $apiKey")
            .header("Content-Type", "application/json")
            .post(body.toString().toRequestBody(JSON))
            .build()

        return try {
            http.newCall(request).execute().use { response ->
                val raw = response.body?.string().orEmpty()
                when {
                    response.isSuccessful -> Attempt.Ok(parse(raw))
                    response.code == 404 -> Attempt.Gone(errorText(raw))
                    response.code == 429 || response.code in SERVER_BUSY ->
                        Attempt.Busy(errorText(raw))
                    else -> Attempt.Fatal(fatalText(response.code, errorText(raw)))
                }
            }
        } catch (e: IOException) {
            // Timeout or no network: the route, not this model's quota.
            Attempt.Stalled(networkText(e))
        }
    }

    // ── Streaming ───────────────────────────────────────────────────────────

    /**
     * Same loop as [generate], but the words come back as they are produced.
     *
     * The read timeout here is deliberately short: a model that accepts the
     * request and then goes quiet used to hold the turn for the full 20s
     * timeout, which is where a "25 second" first answer came from. Twelve
     * seconds of silence from a model mid-sentence is never a slow answer, it is
     * a dead one, so the next model takes over instead.
     */
    override suspend fun stream(
        system: String,
        contents: JSONArray,
        declarations: JSONArray,
        onText: suspend (String) -> Unit,
    ): ModelReply = withContext(Dispatchers.IO) {
        val startedAt = System.nanoTime()
        val order = (listOfNotNull(preferred) + models()).distinct().filterNot { it in dead }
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
                ?: "$name isn't answering right now — try me again in a moment.",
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
            .put("model", model)
            .put("messages", messages(system, contents))
            .put("max_tokens", MAX_ANSWER_TOKENS)
            .put("stream", true)

        val tools = tools(declarations)
        if (tools.length() > 0) {
            body.put("tools", tools)
            body.put("tool_choice", "auto")
        }

        val request = Request.Builder()
            .url(completionsUrl)
            .header("Authorization", "Bearer $apiKey")
            .header("Content-Type", "application/json")
            .header("Accept", "text/event-stream")
            .post(body.toString().toRequestBody(JSON))
            .build()

        val words = StringBuilder()
        val calls = sortedMapOf<Int, PartialCall>()
        var emitted = false

        fun putTogether(): ModelReply {
            val parts = JSONArray()
            if (words.isNotBlank()) parts.put(JSONObject().put("text", words.toString()))
            val out = mutableListOf<FunctionCall>()
            for (call in calls.values) {
                if (call.name.isBlank()) continue
                val args = try {
                    JSONObject(call.args.toString().ifBlank { "{}" })
                } catch (e: Exception) {
                    JSONObject()
                }
                out += FunctionCall(call.name, args)
                parts.put(
                    JSONObject().put(
                        "functionCall",
                        JSONObject().put("name", call.name).put("args", args),
                    ),
                )
            }
            return ModelReply(
                content = JSONObject().put("role", "model").put("parts", parts),
                text = words.toString().trim().ifEmpty { null },
                functionCalls = out,
            )
        }

        try {
            streamHttp.newCall(request).execute().use { response ->
                if (!response.isSuccessful) {
                    return@withContext classify(response.code, response.body?.string().orEmpty())
                }
                val source = response.body?.source()
                    ?: return@withContext Attempt.Busy("$name sent an empty stream.")

                while (true) {
                    val line = source.readUtf8Line() ?: break
                    if (!line.startsWith("data:")) continue
                    val payload = line.substring(5).trim()
                    if (payload.isEmpty()) continue
                    if (payload == "[DONE]") break
                    val root = try {
                        JSONObject(payload)
                    } catch (e: Exception) {
                        continue
                    }

                    root.optJSONObject("error")?.let { error ->
                        // Words already spoken can't be unsaid: keep what came
                        // back rather than throwing the turn away.
                        return@withContext if (emitted) {
                            Attempt.Ok(putTogether())
                        } else {
                            Attempt.Busy(error.optString("message").take(200))
                        }
                    }

                    val delta = root.optJSONArray("choices")
                        ?.optJSONObject(0)
                        ?.optJSONObject("delta")
                        ?: continue

                    val piece = delta.optString("content")
                    if (piece.isNotEmpty()) {
                        words.append(piece)
                        emitted = true
                        onText(piece)
                    }

                    val deltas = delta.optJSONArray("tool_calls") ?: continue
                    for (i in 0 until deltas.length()) {
                        val part = deltas.optJSONObject(i) ?: continue
                        val call = calls.getOrPut(part.optInt("index", i)) { PartialCall() }
                        val function = part.optJSONObject("function") ?: continue
                        function.optString("name").takeIf { it.isNotBlank() }
                            ?.let { call.name = it }
                        function.optString("arguments").takeIf { it.isNotEmpty() }
                            ?.let { call.args.append(it) }
                    }
                }
                return@withContext Attempt.Ok(putTogether())
            }
        } catch (e: IOException) {
            // A stall after the first sentence is the end of the answer, not a
            // reason to start over with another model and repeat what she said.
            // Before the first word it is the route, so the next provider is
            // the right next step rather than the next model on this one.
            if (emitted) Attempt.Ok(putTogether()) else Attempt.Stalled(networkText(e))
        }
    }

    private fun classify(code: Int, raw: String): Attempt = when {
        code == 404 -> Attempt.Gone(errorText(raw))
        code == 429 || code in SERVER_BUSY -> Attempt.Busy(errorText(raw))
        else -> Attempt.Fatal(fatalText(code, errorText(raw)))
    }

    /** One tool call being assembled from a stream of JSON fragments. */
    private class PartialCall {
        var name: String = ""
        val args = StringBuilder()
    }

    // ── Gemini shape → OpenAI shape ─────────────────────────────────────────

    /**
     * Convert the brain's Gemini-shaped turns into OpenAI `messages`.
     *
     * Gemini links a `functionCall` to its `functionResponse` by name and
     * order; OpenAI links them by `tool_call_id`. The ids are therefore
     * synthesised deterministically here (`call_<turn>_<part>`), which keeps the
     * assistant message and its results consistent inside every request without
     * the brain having to carry ids it has no use for.
     */
    private fun messages(system: String, contents: JSONArray): JSONArray {
        val out = JSONArray()
        out.put(JSONObject().put("role", "system").put("content", system))

        var pendingIds = mutableListOf<String>()

        for (turnIndex in 0 until contents.length()) {
            val turn = contents.optJSONObject(turnIndex) ?: continue
            val parts = turn.optJSONArray("parts") ?: continue
            val isModelTurn = turn.optString("role") == "model"

            val text = StringBuilder()
            val calls = mutableListOf<JSONObject>()
            val results = mutableListOf<JSONObject>()
            for (i in 0 until parts.length()) {
                val part = parts.optJSONObject(i) ?: continue
                if (part.optBoolean("thought")) continue
                part.optString("text").takeIf { it.isNotBlank() }?.let {
                    if (text.isNotEmpty()) text.append('\n')
                    text.append(it)
                }
                part.optJSONObject("functionCall")?.let { calls += it }
                part.optJSONObject("functionResponse")?.let { results += it }
            }

            if (isModelTurn) {
                if (calls.isEmpty()) {
                    // A model turn with no words and no calls would be an empty
                    // assistant message, which the API rejects.
                    if (text.isBlank()) continue
                    out.put(
                        JSONObject()
                            .put("role", "assistant")
                            .put("content", text.toString()),
                    )
                    pendingIds = mutableListOf()
                    continue
                }

                val toolCalls = JSONArray()
                val ids = mutableListOf<String>()
                for ((partIndex, call) in calls.withIndex()) {
                    val id = "call_${turnIndex}_$partIndex"
                    ids += id
                    toolCalls.put(
                        JSONObject()
                            .put("id", id)
                            .put("type", "function")
                            .put(
                                "function",
                                JSONObject()
                                    .put("name", call.optString("name"))
                                    .put(
                                        "arguments",
                                        (call.optJSONObject("args") ?: JSONObject()).toString(),
                                    ),
                            ),
                    )
                }
                out.put(
                    JSONObject()
                        .put("role", "assistant")
                        .put("content", text.toString())
                        .put("tool_calls", toolCalls),
                )
                pendingIds = ids
                continue
            }

            if (text.isNotBlank()) {
                out.put(JSONObject().put("role", "user").put("content", text.toString()))
            }
            for (result in results) {
                val payload = result.optJSONObject("response")?.let { response ->
                    response.optString("result").takeIf { it.isNotEmpty() } ?: response.toString()
                } ?: ""
                val id = if (pendingIds.isEmpty()) null else pendingIds.removeAt(0)
                if (id == null) {
                    // A result whose call was trimmed out of the history: as a
                    // plain user turn it still reads correctly, while a `tool`
                    // message with no matching call is rejected outright.
                    out.put(
                        JSONObject()
                            .put("role", "user")
                            .put("content", "${result.optString("name")} returned: $payload"),
                    )
                } else {
                    out.put(
                        JSONObject()
                            .put("role", "tool")
                            .put("tool_call_id", id)
                            .put("content", payload),
                    )
                }
            }
        }

        return out
    }

    /** The registry's Gemini declarations as OpenAI `tools`. */
    private fun tools(declarations: JSONArray): JSONArray {
        val out = JSONArray()
        for (i in 0 until declarations.length()) {
            val declaration = declarations.optJSONObject(i) ?: continue
            val name = declaration.optString("name").takeIf { it.isNotBlank() } ?: continue
            out.put(
                JSONObject()
                    .put("type", "function")
                    .put(
                        "function",
                        JSONObject()
                            .put("name", name)
                            .put("description", declaration.optString("description"))
                            .put(
                                "parameters",
                                schema(declaration.optJSONObject("parameters") ?: JSONObject()),
                            ),
                    ),
            )
        }
        return out
    }

    /**
     * Gemini spells JSON-schema types in caps ("STRING", "OBJECT"); OpenAI —
     * and therefore Groq — needs lowercase. Anything else is copied as-is so a
     * future schema keyword isn't silently dropped.
     */
    private fun schema(node: JSONObject): JSONObject {
        val out = JSONObject()
        for (key in node.keys()) {
            when (key) {
                "type" -> out.put("type", node.optString("type").lowercase())
                "properties" -> {
                    val props = JSONObject()
                    val inner = node.optJSONObject("properties") ?: JSONObject()
                    for (name in inner.keys()) {
                        inner.optJSONObject(name)?.let { props.put(name, schema(it)) }
                    }
                    out.put("properties", props)
                }
                "items" -> out.put(
                    "items",
                    node.optJSONObject("items")?.let { schema(it) }
                        ?: JSONObject().put("type", "string"),
                )
                "required" -> out.put("required", node.optJSONArray("required") ?: JSONArray())
                else -> out.put(key, node.opt(key))
            }
        }
        return out
    }

    // ── OpenAI shape → Gemini shape ─────────────────────────────────────────

    private fun parse(raw: String): ModelReply {
        val root = try {
            JSONObject(raw)
        } catch (e: Exception) {
            throw BrainException("$name sent something that wasn't JSON.")
        }

        val message = root.optJSONArray("choices")
            ?.optJSONObject(0)
            ?.optJSONObject("message")
            ?: throw BrainException(
                root.optJSONObject("error")?.optString("message")
                    ?.takeIf { it.isNotBlank() }
                    ?: "$name returned no answer.",
            )

        val parts = JSONArray()
        val text = message.optString("content").takeIf { it.isNotBlank() }
        if (text != null) parts.put(JSONObject().put("text", text))

        val calls = mutableListOf<FunctionCall>()
        val toolCalls = message.optJSONArray("tool_calls") ?: JSONArray()
        for (i in 0 until toolCalls.length()) {
            val function = toolCalls.optJSONObject(i)?.optJSONObject("function") ?: continue
            val name = function.optString("name").takeIf { it.isNotBlank() } ?: continue
            // Arguments arrive as a JSON *string*; a malformed one is still
            // worth reporting back to the model as an empty call, not a crash.
            val args = try {
                JSONObject(function.optString("arguments").ifBlank { "{}" })
            } catch (e: Exception) {
                JSONObject()
            }
            calls += FunctionCall(name = name, args = args)
            parts.put(
                JSONObject().put(
                    "functionCall",
                    JSONObject().put("name", name).put("args", args),
                ),
            )
        }

        return ModelReply(
            content = JSONObject().put("role", "model").put("parts", parts),
            text = text?.trim(),
            functionCalls = calls,
        )
    }

    /** OpenAI-style error bodies carry error.message; the rest is noise. */
    private fun errorText(raw: String): String {
        val message = try {
            JSONObject(raw).optJSONObject("error")?.optString("message").orEmpty()
        } catch (e: Exception) {
            ""
        }
        return (message.takeIf { it.isNotBlank() } ?: raw).take(200)
    }

    private fun fatalText(code: Int, detail: String): String = when (code) {
        401, 403 -> "That $name key was refused — tap Key and check it."
        400 -> "$name refused the request ($detail)."
        else -> "$name said: $detail"
    }

    private fun elapsedMs(startedAt: Long): Long = (System.nanoTime() - startedAt) / 1_000_000

    private sealed interface Attempt {
        data class Ok(val reply: ModelReply) : Attempt

        /** The model no longer exists for this key (404) — drop it. */
        data class Gone(val message: String) : Attempt

        /** Rate limit, overload or network: a working model that can't answer now. */
        data class Busy(val message: String) : Attempt

        /** The route itself stalled; another model on it won't help. */
        data class Stalled(val message: String) : Attempt

        /** The request or key itself is wrong; no other model will help. */
        data class Fatal(val message: String) : Attempt
    }

    private companion object {
        private val JSON = "application/json; charset=utf-8".toMediaType()

        // Only models measured to answer *and* tool-call with this project's
        // key (2026-11-15). Groq retires models without notice, which is why a
        // 404 drops the model instead of failing the turn:
        //   llama-3.1-8b-instant, llama-3.3-70b-versatile -> 404 model_not_found
        /**
         * What one answer may cost. Replies are spoken, and output tokens are the
         * part of a free tier that runs out first — 1,024 was twice the longest
         * answer anyone wants to hear.
         */
        private const val MAX_ANSWER_TOKENS = 512

        private val SERVER_BUSY = setOf(500, 502, 503, 504)

        private const val READ_TIMEOUT_S = 20L
        private const val CALL_TIMEOUT_S = 22L

        /** Stop walking the chain once a turn has already taken this long. */
        private const val TURN_BUDGET_MS = 10_000L

        private const val STREAM_READ_TIMEOUT_S = 6L
        private const val STREAM_CALL_TIMEOUT_S = 60L
    }
}

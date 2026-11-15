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

    override suspend fun generate(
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
                    .put("maxOutputTokens", 1024)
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
            // Timeout or no network: this model isn't answering. Move on, and
            // keep a sentence the user can act on for if every model fails.
            Attempt.Busy(networkText(e), 0L)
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

    private fun elapsedMs(startedAt: Long): Long = (System.nanoTime() - startedAt) / 1_000_000

    private sealed interface Attempt {
        data class Ok(val reply: ModelReply) : Attempt

        /** The model no longer exists for this key (404) — drop it. */
        data class Gone(val message: String) : Attempt

        /** Quota/busy/network: a working model that can't answer right now. */
        data class Busy(val message: String, val waitMs: Long) : Attempt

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
        private const val TURN_BUDGET_MS = 25_000L

        /** Longest single rate-limit wait worth sitting through mid-turn. */
        private const val MAX_INLINE_WAIT_MS = 8_000L

        // Reached only when every provider has failed, so it must not blame
        // one of them.
        private const val QUOTA_MESSAGE =
            "I'm out of free AI quota on every model right now — it resets within a " +
                "minute, so ask me again shortly."
    }
}

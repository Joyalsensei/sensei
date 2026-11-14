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
 * Models are tried in order. 404/429/5xx moves on to the next one — those are
 * "this model is unavailable or out of quota", not "the whole request is bad".
 */
class GeminiClient(private val apiKey: String) {

    private val http = OkHttpClient.Builder()
        .connectTimeout(20, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .build()

    suspend fun generate(
        system: String,
        contents: JSONArray,
        declarations: JSONArray,
    ): ModelReply = withContext(Dispatchers.IO) {
        var lastError = "no model responded"
        for (model in MODELS) {
            when (val attempt = callModel(model, system, contents, declarations)) {
                is Attempt.Ok -> return@withContext attempt.reply
                is Attempt.Retryable -> lastError = "$model: ${attempt.message}"
                is Attempt.Fatal -> throw BrainException(attempt.message)
            }
        }
        throw BrainException(lastError)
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
                if (!response.isSuccessful) {
                    val message = "HTTP ${response.code}: ${errorText(raw)}"
                    if (response.code in RETRYABLE) Attempt.Retryable(message)
                    else Attempt.Fatal(message)
                } else {
                    Attempt.Ok(parse(raw))
                }
            }
        } catch (e: IOException) {
            Attempt.Retryable("network: ${e.message}")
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

    private sealed interface Attempt {
        data class Ok(val reply: ModelReply) : Attempt
        data class Retryable(val message: String) : Attempt
        data class Fatal(val message: String) : Attempt
    }

    private companion object {
        private val JSON = "application/json; charset=utf-8".toMediaType()

        // First that works wins, and order is by measured latency, not by how
        // new the name is: 3.6-flash answers a tool round-trip in ~2s, while the
        // -latest alias returned 503 and 3.8-flash never answered at all. A slow
        // model ahead of a working one makes the app look frozen, so the ones
        // that have actually answered go first.
        private val MODELS = listOf(
            "gemini-3.6-flash",
            "gemini-3.5-flash",
            "gemini-flash-latest",
            "gemini-2.5-flash",
        )

        private val RETRYABLE = setOf(404, 429, 500, 502, 503, 504)
    }
}

package com.sensei.phone.brain

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/**
 * OpenRouter — the extra tank, and the one that can't rot.
 *
 * Every other provider here has a model list I had to write down and keep
 * correct. OpenRouter's free line-up changes weekly, so this client asks the
 * catalogue what is free *right now* and uses that: a model that requires
 * payment is never tried, and a model that has been retired never appears in a
 * list I forgot to update. Only models that advertise tool support are kept —
 * a free model without function calling can't drive SENSEI at all.
 *
 * One key also unlocks the paid models later, so topping up doesn't mean a new
 * provider.
 */
class OpenRouterClient(apiKey: String) : OpenAiCompatClient(
    providerName = "OpenRouter",
    apiKey = apiKey,
    completionsUrl = "https://openrouter.ai/api/v1/chat/completions",
    fallbackModels = emptyList(),
) {

    @Volatile
    private var discovered: List<String> = emptyList()

    @Volatile
    private var discoveredAt: Long = 0L

    /** Cached for a while: the free list is stable within a conversation. */
    override suspend fun models(): List<String> {
        val fresh = System.currentTimeMillis() - discoveredAt < CATALOGUE_TTL_MS
        if (discovered.isNotEmpty() && fresh) return discovered

        val found = discover()
        if (found.isNotEmpty()) {
            discovered = found
            discoveredAt = System.currentTimeMillis()
        }
        // A failed refresh keeps the previous list rather than emptying the
        // provider because one request to the catalogue failed.
        return if (found.isNotEmpty()) found else discovered
    }

    private suspend fun discover(): List<String> = withContext(Dispatchers.IO) {
        try {
            val request = Request.Builder()
                .url(CATALOGUE_URL)
                .header("Authorization", "Bearer $apiKey")
                .build()
            http.newCall(request).execute().use { response ->
                if (!response.isSuccessful) return@withContext emptyList()
                val data = try {
                    JSONObject(response.body?.string().orEmpty()).optJSONArray("data")
                } catch (e: Exception) {
                    null
                } ?: return@withContext emptyList()
                freeToolModels(data)
            }
        } catch (e: Exception) {
            emptyList()
        }
    }

    private fun freeToolModels(data: JSONArray): List<String> {
        val found = mutableListOf<Triple<Int, Int, String>>()
        for (i in 0 until data.length()) {
            val model = data.optJSONObject(i) ?: continue
            val id = model.optString("id").takeIf { it.isNotBlank() } ?: continue

            val pricing = model.optJSONObject("pricing") ?: continue
            val prompt = pricing.optString("prompt").toDoubleOrNull() ?: continue
            val completion = pricing.optString("completion").toDoubleOrNull() ?: continue
            if (prompt > 0.0 || completion > 0.0) continue

            val parameters = model.optJSONArray("supported_parameters") ?: continue
            if (!parameters.has("tools")) continue

            // ":free" first: a zero-priced variant is the one with a free
            // bucket, and the same model without the suffix can be metered.
            val free = if (id.endsWith(":free")) 1 else 0
            found += Triple(free, model.optInt("context_length", 0), id)
        }
        return found
            .sortedWith(compareByDescending<Triple<Int, Int, String>> { it.first }.thenByDescending { it.second })
            .map { it.third }
            .take(MAX_MODELS)
    }

    private fun JSONArray.has(value: String): Boolean {
        for (i in 0 until length()) if (optString(i) == value) return true
        return false
    }

    private val http = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(10, TimeUnit.SECONDS)
        .callTimeout(15, TimeUnit.SECONDS)
        .build()

    private companion object {
        const val CATALOGUE_URL = "https://openrouter.ai/api/v1/models"
        const val CATALOGUE_TTL_MS = 10 * 60_000L

        /** Enough fallbacks to survive a few rate-limited models in a row. */
        const val MAX_MODELS = 5
    }
}

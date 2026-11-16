package com.sensei.phone.control

import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/**
 * Searching the live web, so she can answer instead of guessing.
 *
 * Until now "search the web" only opened a browser tab on the laptop, which is
 * not an answer — and the model, asked about anything that changes, will invent
 * one. This returns real pages with real snippets and dates for the model to
 * speak from.
 *
 * Exa rather than a classic SERP: it hands back extracted page text (highlights)
 * instead of ten blue links that would have to be scraped anyway, its free
 * monthly credit needs no card, and its index is live — a stale index is how an
 * assistant confidently reads out last week's score.
 *
 * The key is read on every call, so pasting one into the app takes effect
 * immediately rather than after a restart.
 */
class Search(private val apiKey: () -> String) {

    private val http = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(20, TimeUnit.SECONDS)
        .build()

    fun search(query: String): String {
        val q = query.trim()
        if (q.isEmpty()) return "What should I search for?"

        val key = apiKey().trim()
        if (key.isEmpty()) {
            return "I need a search key first — tap Key and paste an Exa API key, then ask again."
        }

        val body = JSONObject()
            .put("query", q)
            .put("numResults", 5)
            // Three sentences per page is about as much as can be spoken
            // usefully, and it keeps the reply short.
            .put(
                "contents",
                JSONObject().put("highlights", JSONObject().put("numSentences", 3)),
            )
            .toString()

        val request = Request.Builder()
            .url("https://api.exa.ai/search")
            .addHeader("x-api-key", key)
            .post(body.toRequestBody(JSON))
            .build()

        return try {
            http.newCall(request).execute().use { response ->
                val raw = response.body?.string().orEmpty()
                when {
                    response.code == 401 || response.code == 403 ->
                        "My search key was rejected — check the Exa key under Key."
                    response.code == 429 ->
                        "I'm over the free search limit for now — try again in a bit."
                    !response.isSuccessful ->
                        "Search is down right now (error ${response.code})."
                    else -> format(q, JSONObject(raw))
                }
            }
        } catch (e: Exception) {
            "I couldn't reach the web — check the connection."
        }
    }

    private fun format(query: String, json: JSONObject): String {
        val results = json.optJSONArray("results") ?: return "Nothing came back for \"$query\"."
        if (results.length() == 0) return "Nothing came back for \"$query\", boss."

        val lines = mutableListOf<String>()
        for (index in 0 until results.length()) {
            val result = results.optJSONObject(index) ?: continue
            val title = result.optString("title").trim()
            val snippet = result.optJSONObject("contents")
                ?.optJSONArray("highlights")
                ?.let { highlights ->
                    (0 until highlights.length())
                        .mapNotNull { highlights.optString(it).takeIf { text -> text.isNotBlank() } }
                        .joinToString(" ")
                }
                ?.trim()
                .orEmpty()
            if (title.isEmpty() && snippet.isEmpty()) continue

            // A date is what separates "the score is 2-1" from "the score was
            // 2-1 last Tuesday", and it costs one field.
            val date = result.optString("publishedDate").take(10)
            val stamp = if (date.length == 10) " [$date]" else ""
            val body = snippet.ifEmpty { "(no snippet)" }.take(400)
            lines += "- $title$stamp: $body"
        }
        if (lines.isEmpty()) return "Nothing useful came back for \"$query\", boss."
        return "Web results for \"$query\":\n" + lines.joinToString("\n")
    }

    private companion object {
        val JSON = "application/json; charset=utf-8".toMediaType()
    }
}

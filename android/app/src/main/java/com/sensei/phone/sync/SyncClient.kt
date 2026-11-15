package com.sensei.phone.sync

import com.sensei.phone.memory.PendingPush
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/** What the PC said after a sync. */
data class SyncResponse(
    /** Every fact the PC knows, canonical list — includes the ones just pushed. */
    val facts: List<String>,
    /** Pushes the PC could not merge; the caller keeps them queued. */
    val rejected: Set<String>,
)

/**
 * Talks to the PC dashboard's `/phone/sync` over the tailnet.
 *
 * Text only, no audio, and deliberately no retry loop: a sync is opportunistic.
 * The outbox means the next attempt loses nothing, so a failure here is just a
 * quiet "PC offline" rather than something the user has to fix right now.
 */
class SyncClient {

    private val http = OkHttpClient.Builder()
        .connectTimeout(CONNECT_TIMEOUT_S, TimeUnit.SECONDS)
        .readTimeout(READ_TIMEOUT_S, TimeUnit.SECONDS)
        .build()

    suspend fun sync(
        baseUrl: String,
        token: String,
        pushes: List<PendingPush>,
    ): SyncResponse = withContext(Dispatchers.IO) {
        val payload = JSONArray()
        for (push in pushes) {
            payload.put(
                JSONObject()
                    .put("text", push.text)
                    .put("created_at", push.createdAt)
                    // A laptop that predates this treats everything as a fact,
                    // which is why the field is additive rather than a new shape.
                    .put("kind", push.kind),
            )
        }
        val body = JSONObject().put("pushes", payload).toString()
            .toRequestBody(JSON)

        val request = Request.Builder()
            .url(endpoint(baseUrl))
            .header(TOKEN_HEADER, token.trim())
            .post(body)
            .build()

        http.newCall(request).execute().use { response ->
            val text = response.body?.string().orEmpty()
            if (!response.isSuccessful) {
                throw SyncException(errorText(response.code, text))
            }
            val json = try {
                JSONObject(text)
            } catch (e: Exception) {
                throw SyncException("PC sent something I couldn't read.")
            }
            val factsArray = json.optJSONArray("facts") ?: JSONArray()
            val facts = buildList {
                for (i in 0 until factsArray.length()) {
                    val fact = factsArray.optString(i).trim()
                    if (fact.isNotEmpty()) add(fact)
                }
            }
            val rejectedArray = json.optJSONArray("rejected") ?: JSONArray()
            val rejected = buildSet {
                for (i in 0 until rejectedArray.length()) {
                    add(rejectedArray.optString(i))
                }
            }
            SyncResponse(facts = facts, rejected = rejected)
        }
    }

    /** "100.x.y.z", "100.x.y.z:8090" and full URLs all work. */
    private fun endpoint(baseUrl: String): String {
        var base = baseUrl.trim().trimEnd('/')
        if (base.isEmpty()) throw SyncException("No laptop address set.")
        if (!base.startsWith("http://") && !base.startsWith("https://")) {
            base = "http://$base"
        }
        val authority = base.substringAfter("://")
        if (!authority.contains(':')) base = "$base:$DEFAULT_PORT"
        return "$base/phone/sync"
    }

    /** Short, human-readable failure — never a wall of JSON. */
    private fun errorText(code: Int, body: String): String {
        val detail = try {
            JSONObject(body).optString("detail")
        } catch (e: Exception) {
            ""
        }
        return when {
            // The detail carries the length the laptop expected, which is the
            // difference between "you pasted onto the old token" and "this is
            // a different token entirely".
            code == 401 && detail.isNotEmpty() -> "Laptop rejected the token — $detail"
            code == 401 -> "Laptop rejected the token."
            code == 503 -> "Sync is off on the laptop (no token set)."
            detail.isNotEmpty() -> "PC said: ${detail.take(120)}"
            else -> "PC returned HTTP $code."
        }
    }

    private companion object {
        const val DEFAULT_PORT = 8090
        const val TOKEN_HEADER = "X-Sensei-Token"
        const val CONNECT_TIMEOUT_S = 6L
        const val READ_TIMEOUT_S = 15L
        val JSON = "application/json; charset=utf-8".toMediaType()
    }
}

class SyncException(message: String) : Exception(message)

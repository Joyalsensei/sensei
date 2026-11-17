package com.sensei.phone.sync

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/** The laptop was asked to do something and didn't. */
class RelayException(message: String) : Exception(message)

/** One laptop tool, as the laptop itself described it. */
class RelayTool(
    val name: String,
    val description: String,
    val parameters: JSONObject,
)

/**
 * The phone's half of the relay: ask the laptop to run one whitelisted action.
 *
 * The laptop decides what may run — the phone only ever sends an action name
 * plus arguments (`/phone/tool`), so nothing here can ask for a shell command.
 * The address and token are the same pair memory sync already uses, and they
 * are mutable so changing them in the PC dialog doesn't need a new client.
 */
class RelayClient(
    @Volatile var baseUrl: String = "",
    @Volatile var token: String = "",
) {

    fun update(baseUrl: String, token: String) {
        this.baseUrl = baseUrl.trim()
        this.token = token.trim()
    }

    /**
     * Is the laptop there right now? Cheap and never throws — a false answer
     * just means the laptop-only tools are hidden, which is honest.
     */
    suspend fun reachable(): Boolean = withContext(Dispatchers.IO) {
        if (baseUrl.isEmpty() || token.isEmpty()) return@withContext false
        try {
            val request = Request.Builder()
                .url(endpoint("/phone/health"))
                .header(TOKEN_HEADER, token)
                .build()
            http.newCall(request).execute().use { response -> response.isSuccessful }
        } catch (e: Exception) {
            false
        }
    }

    /**
     * Everything the laptop can do, so the phone isn't a smaller SENSEI.
     *
     * The list comes from the laptop's own tool modules, which means the phone
     * can run the same tools the desktop voice agent does — nothing here is a
     * hand-written copy that can drift.
     */
    suspend fun tools(): List<RelayTool> = withContext(Dispatchers.IO) {
        if (baseUrl.isEmpty() || token.isEmpty()) return@withContext emptyList()
        val request = Request.Builder()
            .url(endpoint("/phone/tools"))
            .header(TOKEN_HEADER, token)
            .build()

        http.newCall(request).execute().use { response ->
            val text = response.body?.string().orEmpty()
            if (!response.isSuccessful) {
                val detail = try {
                    JSONObject(text).optString("detail")
                } catch (e: Exception) {
                    ""
                }
                throw RelayException(
                    detail.ifBlank { "The laptop wouldn't list its tools (HTTP ${response.code})." },
                )
            }
            val array = try {
                JSONObject(text).optJSONArray("tools")
            } catch (e: Exception) {
                null
            } ?: throw RelayException("The laptop sent a tool list I couldn't read.")

            val tools = mutableListOf<RelayTool>()
            for (i in 0 until array.length()) {
                val item = array.optJSONObject(i) ?: continue
                val name = item.optString("name").trim()
                if (name.isEmpty()) continue
                tools += RelayTool(
                    name = name,
                    description = item.optString("description").trim(),
                    parameters = item.optJSONObject("parameters") ?: JSONObject(),
                )
            }
            tools
        }
    }

    /**
     * Trade a six-digit code for the phone token.
     *
     * The code comes from `sensei-agent pair-code` on the laptop and lasts five
     * minutes, so nobody has to type a 32-character secret on a phone keyboard —
     * which is where the "bad token, the phone sent 35 characters" errors came
     * from (a paste that appended to the old value). The address must already be
     * set: there is nowhere to send the code otherwise.
     */
    suspend fun pair(code: String): String = withContext(Dispatchers.IO) {
        if (baseUrl.isEmpty()) {
            throw RelayException("Put the laptop's address in first, then pair.")
        }
        val request = Request.Builder()
            .url(endpoint("/phone/pair"))
            .post(JSONObject().put("code", code.trim()).toString().toRequestBody(JSON))
            .build()

        http.newCall(request).execute().use { response ->
            val text = response.body?.string().orEmpty()
            val json = try {
                JSONObject(text)
            } catch (e: Exception) {
                null
            }
            if (!response.isSuccessful) {
                val detail = json?.optString("detail").orEmpty()
                throw RelayException(
                    detail.ifBlank { "The laptop answered HTTP ${response.code}." }.take(180),
                )
            }
            json?.optString("token").orEmpty().trim().ifBlank {
                throw RelayException("The laptop didn't send a token.")
            }
        }
    }

    /** Run one action, returning the laptop's own description of what it did. */
    suspend fun call(tool: String, args: JSONObject): String = withContext(Dispatchers.IO) {
        if (baseUrl.isEmpty() || token.isEmpty()) {
            throw RelayException("No laptop is set up yet — hold Sync to add it.")
        }
        val body = JSONObject()
            .put("tool", tool)
            .put("args", args)
            .toString()
            .toRequestBody(JSON)

        val request = Request.Builder()
            .url(endpoint("/phone/tool"))
            .header(TOKEN_HEADER, token)
            .post(body)
            .build()

        http.newCall(request).execute().use { response ->
            val text = response.body?.string().orEmpty()
            val json = try {
                JSONObject(text)
            } catch (e: Exception) {
                null
            }
            if (!response.isSuccessful) {
                val detail = json?.optString("detail").orEmpty()
                throw RelayException(
                    when {
                        response.code == 401 -> "The laptop rejected the token."
                        detail.isNotEmpty() -> detail.take(160)
                        else -> "The laptop returned HTTP ${response.code}."
                    },
                )
            }
            json?.optString("result").orEmpty().ifBlank { "The laptop did it." }
        }
    }

    /**
     * Tell the laptop a turn happened, so the control room shows phone work.
     *
     * Best effort by design: the dashboard is a nicety, the spoken turn is not,
     * so this returns false instead of throwing when the laptop is asleep.
     */
    suspend fun report(turn: JSONObject): Boolean = withContext(Dispatchers.IO) {
        if (baseUrl.isEmpty() || token.isEmpty()) return@withContext false
        try {
            val request = Request.Builder()
                .url(endpoint("/phone/turn"))
                .header(TOKEN_HEADER, token)
                .post(turn.toString().toRequestBody(JSON))
                .build()
            http.newCall(request).execute().use { response -> response.isSuccessful }
        } catch (e: Exception) {
            false
        }
    }

    /** "100.x.y.z", "100.x.y.z:8090" and full URLs all work. */
    private fun endpoint(path: String): String {
        var base = baseUrl.trim().trimEnd('/')
        if (base.isEmpty()) throw RelayException("No laptop address set.")
        if (!base.startsWith("http://") && !base.startsWith("https://")) {
            base = "http://$base"
        }
        if (!base.substringAfter("://").contains(':')) base = "$base:$DEFAULT_PORT"
        return "$base$path"
    }

    private val http = OkHttpClient.Builder()
        // Shorter than sync's: this is in the middle of a spoken turn, so a
        // silent laptop should fail fast and let her say so.
        .connectTimeout(CONNECT_TIMEOUT_S, TimeUnit.SECONDS)
        .readTimeout(READ_TIMEOUT_S, TimeUnit.SECONDS)
        .build()

    private companion object {
        const val DEFAULT_PORT = 8090
        const val TOKEN_HEADER = "X-Sensei-Token"
        const val CONNECT_TIMEOUT_S = 4L
        const val READ_TIMEOUT_S = 12L
        val JSON = "application/json; charset=utf-8".toMediaType()
    }
}

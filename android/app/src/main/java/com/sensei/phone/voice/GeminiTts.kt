package com.sensei.phone.voice

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import android.util.Base64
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
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference

/**
 * Gemini TTS — the voice that acts instead of reading.
 *
 * The phone's own engine pronounces words; it has no idea whether a sentence is
 * a warning, an aside or good news. Gemini 3.8 TTS takes a style instruction
 * for the whole turn ("warm, unhurried, a little dry") and a verbatim
 * transcript, and returns a WAV. That is the difference between hearing a
 * sentence and hearing someone say it.
 *
 * Two details from the 3.8 contract matter here and are easy to get wrong:
 * the style goes in `speechMetadata.style`, never prepended to the text (the
 * transcript is read verbatim, so a leading "say this warmly" would be spoken
 * aloud), and unary calls return a complete RIFF WAV rather than raw PCM.
 */
class GeminiTts(private val apiKey: String) {

    /** Why the last attempt produced nothing, for the caller to report once. */
    var lastError: String = ""
        private set

    suspend fun synthesize(text: String, style: String, voice: String): ByteArray? =
        withContext(Dispatchers.IO) { request(text, style, voice) }

    private fun request(text: String, style: String, voice: String): ByteArray? {
        // Confirmations such as "Timer running" repeat word for word; the audio
        // for one is as valid the next time as it was the first.
        val cacheKey = voice + "\u0000" + style + "\u0000" + text
        synchronized(CACHE) { CACHE[cacheKey]?.let { return it } }

        val body = JSONObject()
            .put(
                "contents",
                JSONArray().put(
                    JSONObject()
                        .put("role", "user")
                        .put(
                            "parts",
                            JSONArray().put(
                                JSONObject()
                                    .put("text", text)
                                    .put(
                                        "speechMetadata",
                                        JSONObject().put("style", style),
                                    ),
                            ),
                        ),
                ),
            )
            .put(
                "generationConfig",
                JSONObject()
                    .put("responseModalities", JSONArray().put("AUDIO"))
                    .put(
                        "speechConfig",
                        JSONObject().put(
                            "voiceConfig",
                            JSONObject().put("voice", voice),
                        ),
                    ),
            )

        for (model in MODELS) {
            val request = Request.Builder()
                .url("https://generativelanguage.googleapis.com/v1beta/models/$model:generateContent")
                .header("x-goog-api-key", apiKey)
                .post(body.toString().toRequestBody(JSON))
                .build()
            try {
                http.newCall(request).execute().use { response ->
                    val raw = response.body?.string().orEmpty()
                    if (!response.isSuccessful) {
                        lastError = errorText(raw).ifBlank { "HTTP ${response.code}" }
                        return@use
                    }
                    val data = JSONObject(raw)
                        .optJSONArray("candidates")
                        ?.optJSONObject(0)
                        ?.optJSONObject("content")
                        ?.optJSONArray("parts")
                        ?.optJSONObject(0)
                        ?.optJSONObject("inlineData")
                        ?.optString("data")
                    if (!data.isNullOrBlank()) {
                        val audio = Base64.decode(data, Base64.DEFAULT)
                        synchronized(CACHE) { CACHE[cacheKey] = audio }
                        return audio
                    }
                    lastError = "that request came back without audio"
                }
            } catch (e: IOException) {
                // This is the route, not the model's quota: trying the smaller
                // model over the same broken route only doubles the wait before
                // the phone's own voice can take over.
                lastError = "no connection to the voice service"
                return null
            } catch (e: Exception) {
                lastError = e.message ?: "the voice service failed"
            }
        }
        return null
    }

    /**
     * Blocking playback, so the caller knows when she has finished speaking —
     * a briefing that is still talking when the process is torn down is worse
     * than one that never started.
     */
    fun play(audio: ByteArray, stopped: AtomicBoolean) {
        val (rate, pcm) = decode(audio)
        if (pcm.isEmpty()) {
            lastError = "the audio came back empty"
            return
        }
        val minBuffer = AudioTrack.getMinBufferSize(
            rate,
            AudioFormat.CHANNEL_OUT_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
        )
        val track = try {
            AudioTrack.Builder()
                .setAudioAttributes(
                    AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_MEDIA)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                        .build(),
                )
                .setAudioFormat(
                    AudioFormat.Builder()
                        .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                        .setSampleRate(rate)
                        .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                        .build(),
                )
                .setBufferSizeInBytes(maxOf(minBuffer, rate / 2))
                .setTransferMode(AudioTrack.MODE_STREAM)
                .build()
        } catch (e: Exception) {
            lastError = "this phone wouldn't open an audio output"
            return
        }

        current.set(track)
        try {
            track.play()
            var offset = 0
            while (offset < pcm.size && !stopped.get()) {
                val written = track.write(pcm, offset, minOf(CHUNK, pcm.size - offset))
                if (written <= 0) break
                offset += written
            }
            // Drains what is still buffered; without it the last word is cut.
            if (!stopped.get()) track.stop()
        } catch (e: Exception) {
            lastError = e.message ?: "playback failed"
        } finally {
            current.compareAndSet(track, null)
            try {
                track.release()
            } catch (e: Exception) {
                // Already released by stopPlayback().
            }
        }
    }

    /** Interrupt from another thread; safe when nothing is playing. */
    fun stopPlayback() {
        val track = current.getAndSet(null) ?: return
        try {
            track.pause()
            track.flush()
            track.release()
        } catch (e: Exception) {
            // A released or uninitialised track is not worth reporting.
        }
    }

    /** WAV in (RIFF), PCM and its sample rate out. Raw PCM passes through. */
    private fun decode(audio: ByteArray): Pair<Int, ByteArray> {
        if (audio.size < 12 || String(audio, 0, 4, Charsets.US_ASCII) != "RIFF") {
            return DEFAULT_RATE to audio
        }
        var rate = DEFAULT_RATE
        var offset = 12
        while (offset + 8 <= audio.size) {
            val id = String(audio, offset, 4, Charsets.US_ASCII)
            val size = intAt(audio, offset + 4)
            if (id == "fmt " && offset + 8 + 16 <= audio.size) {
                val declared = intAt(audio, offset + 12)
                if (declared in 8_000..48_000) rate = declared
            }
            if (id == "data") {
                val start = offset + 8
                val end = minOf(audio.size, start + size.coerceAtLeast(0))
                return rate to audio.copyOfRange(start, end)
            }
            if (size <= 0) break
            offset += 8 + size + (size % 2)
        }
        return rate to audio
    }

    private fun intAt(bytes: ByteArray, at: Int): Int =
        (bytes[at].toInt() and 0xFF) or
            ((bytes[at + 1].toInt() and 0xFF) shl 8) or
            ((bytes[at + 2].toInt() and 0xFF) shl 16) or
            ((bytes[at + 3].toInt() and 0xFF) shl 24)

    private fun errorText(raw: String): String = try {
        JSONObject(raw).optJSONObject("error")?.optString("message").orEmpty().take(160)
    } catch (e: Exception) {
        ""
    }

    /** Shared by every reply: one pool, one TLS session, one route. */
    private val http = HTTP

    private val current = AtomicReference<AudioTrack?>(null)

    companion object {
        /**
         * The 3.8 pair replaced the 2.5 previews on 17 Nov 2026. Flash-Lite is
         * the fallback for when the bigger model is out of quota for the day.
         */
        private val MODELS = listOf("gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts")

        private val JSON = "application/json; charset=utf-8".toMediaType()
        private const val CHUNK = 8_192
        private const val DEFAULT_RATE = 24_000

        /**
         * A voice answer that is slow is worse than a plain one: the phone has
         * its own engine ready. Twelve seconds is long enough for a normal
         * synthesis and short enough to fall back while the user is listening.
         */
        private val HTTP = OkHttpClient.Builder()
            .connectTimeout(5, TimeUnit.SECONDS)
            .readTimeout(12, TimeUnit.SECONDS)
            .callTimeout(15, TimeUnit.SECONDS)
            .build()

        /** Recent confirmations, oldest evicted first. */
        private val CACHE = object : LinkedHashMap<String, ByteArray>(16, 0.75f, true) {
            override fun removeEldestEntry(
                eldest: MutableMap.MutableEntry<String, ByteArray>?,
            ): Boolean = size > 24 || values.sumOf { it.size } > 12 * 1024 * 1024
        }

        /** Prebuilt voices worth shipping; Kore is the calm one she defaults to. */
        val VOICES = listOf(
            "Kore", "Aoede", "Leda", "Zephyr", "Puck", "Charon", "Fenrir", "Orus",
        )

        const val DEFAULT_VOICE = "Kore"

        /**
         * The performance, not the words. Gemini keeps this direction for the
         * whole turn, which is what gives her a consistent character instead of
         * sentence-by-sentence guesswork.
         */
        const val DEFAULT_STYLE =
            "A warm, unhurried personal assistant talking to someone she knows well. " +
                "Natural rhythm, small pauses at commas, a little dry understatement. " +
                "Never an announcer, a narrator or a customer-service voice. " +
                "Land the last sentence softly."
    }
}

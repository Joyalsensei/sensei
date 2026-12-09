package com.sensei.phone.voice

import android.content.Context
import android.content.Intent
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.Build
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.speech.tts.Voice
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import java.util.Locale
import java.util.concurrent.atomic.AtomicBoolean

/**
 * SENSEI's voice: Gemini TTS with the phone's own engine as the fallback.
 *
 * Speaking is deliberately not one `speak()` call any more. A reply is split
 * into sentences ([SpeechPlan]); the cloud voice performs the whole turn from a
 * style instruction, and when there is no key or no connection the phone's
 * engine still gets one utterance per sentence, with real silence between them
 * and a slightly different pace for questions and short lines. One block of
 * text into one utterance is exactly what sounded robotic before.
 *
 * The chosen voice lives in SharedPreferences rather than being passed in, so a
 * reminder or a morning briefing firing from a receiver — with no activity
 * anywhere — sounds like the same person.
 */
class PhoneVoice(private val context: Context) {

    var onResult: ((String) -> Unit)? = null
    var onPartial: ((String) -> Unit)? = null
    var onError: ((String) -> Unit)? = null
    var onListeningChanged: ((Boolean) -> Unit)? = null
    var onSpeakingChanged: ((Boolean) -> Unit)? = null

    var isListening = false
        private set

    private val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var ready = CompletableDeferred<Unit>()
    private val stopped = AtomicBoolean(false)

    private var tts: TextToSpeech? = null
    private var ttsReady = false
    private var recognizer: SpeechRecognizer? = null
    private var gemini: GeminiTts? = null
    private var geminiKey = ""

    /** Chosen engine voice, by name; null means "pick the best one". */
    private var preferredVoice: String? = prefs.getString(KEY_VOICE, null)

    private var speechJob: Job? = null
    private var speechDone: CompletableDeferred<Unit>? = null
    private var lastUtteranceId: String? = null

    /** Offline engines register here, so this can be an installed neural voice. */
    private var enginePackage: String? = prefs.getString(KEY_ENGINE_PACKAGE, null)

    init {
        createTts()
    }

    /** Rebuilt when the user switches speech engine in the picker. */
    private fun createTts() {
        runCatching { tts?.shutdown() }
        ttsReady = false
        ready = CompletableDeferred()
        val listener = TextToSpeech.OnInitListener { status -> onInit(status) }
        tts = if (enginePackage.isNullOrBlank()) {
            TextToSpeech(context.applicationContext, listener)
        } else {
            // A named engine is how an offline one (sherpa-onnx / Kokoro)
            // becomes her voice without shipping a model in this APK.
            TextToSpeech(context.applicationContext, listener, enginePackage)
        }
    }

    private fun onInit(status: Int) {
        ttsReady = status == TextToSpeech.SUCCESS
        if (!ttsReady) {
            ready.complete(Unit)
            return
        }
        // Setting the language resets the voice, so the chosen one is applied
        // after it.
        tts?.language = Locale.getDefault()
        applyVoice(preferredVoice)
        tts?.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
            override fun onStart(utteranceId: String?) {
                onSpeakingChanged?.invoke(true)
            }

            override fun onDone(utteranceId: String?) {
                // One notification per sentence; only the last one ends her
                // turn, or the status flickers back to "Ready" mid-answer.
                if (utteranceId != null && utteranceId == lastUtteranceId) {
                    onSpeakingChanged?.invoke(false)
                    speechDone?.complete(Unit)
                }
            }

            override fun onError(utteranceId: String?) {
                if (utteranceId != null && utteranceId == lastUtteranceId) {
                    onSpeakingChanged?.invoke(false)
                    speechDone?.complete(Unit)
                }
            }
        })
        ready.complete(Unit)
    }

    /** Every speech engine installed on the phone, system one included. */
    fun engines(): List<TextToSpeech.EngineInfo> =
        runCatching { tts?.engines.orEmpty() }.getOrDefault(emptyList())

    fun engineName(): String = enginePackage?.takeIf { it.isNotBlank() } ?: "system default"

    /** Switch engine; null goes back to whatever Android has as default. */
    fun setEngine(name: String?) {
        enginePackage = name?.takeIf { it.isNotBlank() }
        prefs.edit().putString(KEY_ENGINE_PACKAGE, enginePackage).apply()
        createTts()
    }

    fun startListening() {
        if (isListening) return
        if (!SpeechRecognizer.isRecognitionAvailable(context)) {
            onError?.invoke("Speech recognition isn't available on this device.")
            return
        }

        if (recognizer == null) {
            recognizer = createRecognizer().also {
                it.setRecognitionListener(listener)
            }
        }

        val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true)
            putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, Locale.getDefault().toLanguageTag())
            // The default waits a full second of silence after the last word,
            // and a second more before deciding that might be the end. For a
            // sentence-long command that is most of the wait before anything
            // even leaves the phone. These are hints: a recogniser that ignores
            // them still works, just at its own pace.
            putExtra(
                RecognizerIntent.EXTRA_SPEECH_INPUT_COMPLETE_SILENCE_LENGTH_MILLIS,
                COMPLETE_SILENCE_MS,
            )
            putExtra(
                RecognizerIntent.EXTRA_SPEECH_INPUT_POSSIBLY_COMPLETE_SILENCE_LENGTH_MILLIS,
                POSSIBLY_COMPLETE_SILENCE_MS,
            )
        }

        isListening = true
        onListeningChanged?.invoke(true)
        recognizer?.startListening(intent)
    }

    fun stopListening() {
        if (!isListening) return
        isListening = false
        recognizer?.stopListening()
        onListeningChanged?.invoke(false)
    }

    /**
     * On-device recognition removes the round trip to Google for the words
     * themselves. It is not on every phone, and its accuracy varies, so this
     * is a preference rather than a hard switch; [createRecognizer] quietly
     * falls back to the network recogniser when it isn't installed.
     */
    fun onDeviceAvailable(): Boolean =
        Build.VERSION.SDK_INT >= Build.VERSION_CODES.S &&
            runCatching { SpeechRecognizer.isOnDeviceRecognitionAvailable(context) }
                .getOrDefault(false)

    fun usesOnDevice(): Boolean =
        prefs.getBoolean(KEY_STT_LOCAL, true) && onDeviceAvailable()

    fun setSttLocal(local: Boolean) {
        prefs.edit().putBoolean(KEY_STT_LOCAL, local).apply()
        recognizer?.destroy()
        recognizer = null
    }

    private fun createRecognizer(): SpeechRecognizer {
        if (usesOnDevice()) {
            runCatching { SpeechRecognizer.createOnDeviceSpeechRecognizer(context) }
                .getOrNull()
                ?.let { return it }
        }
        return SpeechRecognizer.createSpeechRecognizer(context)
    }

    /**
     * The voices this phone can speak with, best first.
     *
     * The engine's default is often the compact voice, which is exactly why it
     * sounds robotic; the neural ones are usually already installed and never
     * used. Local voices are ranked above network ones at equal quality, since
     * the phone's own voice is the offline fallback and has to work offline.
     */
    fun voices(): List<Voice> {
        val engine = tts ?: return emptyList()
        if (!ttsReady) return emptyList()
        val wanted = Locale.getDefault()
        return runCatching { engine.voices?.toList().orEmpty() }
            .getOrDefault(emptyList())
            .filter { voice ->
                voice.locale.language == wanted.language &&
                    !voice.features.contains(TextToSpeech.Engine.KEY_FEATURE_NOT_INSTALLED)
            }
            .sortedByDescending { score(it, wanted) }
    }

    /** Name of the voice actually in use, for showing in the picker. */
    fun currentVoice(): String? = runCatching { tts?.voice?.name }.getOrNull()

    fun setPreferredVoice(name: String?) {
        preferredVoice = name
        applyVoice(name)
    }

    /** Re-read the choice after the picker changed a preference. */
    fun reload() {
        preferredVoice = prefs.getString(KEY_VOICE, null)
        applyVoice(preferredVoice)
    }

    private fun applyVoice(name: String?) {
        val engine = tts ?: return
        if (!ttsReady) return
        val chosen = if (name.isNullOrBlank()) {
            voices().firstOrNull()
        } else {
            voices().firstOrNull { it.name == name } ?: voices().firstOrNull()
        } ?: return
        runCatching { engine.voice = chosen }
    }

    private fun score(voice: Voice, wanted: Locale): Int {
        var score = 0
        if (voice.quality >= Voice.QUALITY_HIGH) score += 4
        if (!voice.isNetworkConnectionRequired) score += 2
        if (voice.locale.country == wanted.country) score += 1
        return score
    }

    /**
     * Fire and forget: used by a turn, where nothing waits on the audio.
     *
     * `local` is for answers the phone already knows — a timer starting, an app
     * opening, a tool's own one-liner. Synthesising those in the cloud adds a
     * network round trip to an action that has already happened, so the phone's
     * own engine says them immediately instead.
     */
    fun speak(text: String, local: Boolean = false) {
        start(text, local)
    }

    /**
     * A voice session fed sentence by sentence as the model writes them.
     *
     * Synthesis of the next sentence runs while the current one is playing, so
     * an answer arrives as one stretch of speech rather than stopping for a
     * round trip at every full stop.
     *
     * Null means the phone's own engine is the voice: it speaks locally with
     * nothing to wait for, so [speak] at the end of the turn is already fast.
     */
    fun stream(): SpeechStream? {
        val key = prefs.getString(KEY_API_KEY, "").orEmpty().trim()
        val mode = prefs.getString(KEY_ENGINE, ENGINE_AUTO).orEmpty()
        if (key.isEmpty() || mode == ENGINE_ANDROID || !online()) return null

        stop()
        stopped.set(false)
        onSpeakingChanged?.invoke(true)

        val client = geminiClient(key)
        val style = prefs.getString(KEY_STYLE, GeminiTts.DEFAULT_STYLE).orEmpty()
            .ifBlank { GeminiTts.DEFAULT_STYLE }
        val voice = prefs.getString(KEY_GEMINI_VOICE, GeminiTts.DEFAULT_VOICE).orEmpty()
            .ifBlank { GeminiTts.DEFAULT_VOICE }

        val sentences = Channel<String>(Channel.UNLIMITED)
        val audio = Channel<ByteArray>(2)

        val producer = scope.launch(Dispatchers.IO) {
            try {
                while (!stopped.get()) {
                    val first = sentences.receiveCatching().getOrNull() ?: break
                    val batch = StringBuilder(first)
                    // Whatever has already arrived comes with it: the same start
                    // time, but one request instead of three.
                    while (true) {
                        val more = sentences.tryReceive().getOrNull() ?: break
                        batch.append(' ').append(more)
                    }
                    val bytes = client.synthesize(
                        SpeechPlan.script(batch.toString()),
                        style,
                        voice,
                    ) ?: break
                    if (stopped.get()) break
                    audio.send(bytes)
                }
            } finally {
                audio.close()
            }
        }

        val player = scope.launch(Dispatchers.IO) {
            try {
                while (true) {
                    val bytes = audio.receiveCatching().getOrNull() ?: break
                    if (stopped.get()) break
                    client.play(bytes, stopped)
                }
            } finally {
                onSpeakingChanged?.invoke(false)
                producer.cancel()
            }
        }
        speechJob = player

        return SpeechStream(
            enqueue = { sentence -> sentences.trySend(sentence) },
            close = { sentences.close() },
        )
    }

    /** One turn's sentences, handed over while the reply is still being written. */
    class SpeechStream internal constructor(
        private val enqueue: (String) -> Unit,
        private val close: () -> Unit,
    ) {
        fun say(sentence: String) {
            if (sentence.isNotBlank()) enqueue(sentence)
        }

        /** No more sentences: the remaining audio still plays out. */
        fun finish() = close()
    }

    /** Used by reminders and the morning briefing, which outlive the caller. */
    suspend fun speakToEnd(text: String) {
        start(text)?.join()
    }

    /**
     * One client per key for the life of the voice.
     *
     * Each GeminiTts used to build its own OkHttpClient — and therefore its own
     * connection pool — for a single reply. Every turn paid a fresh TLS
     * handshake to the voice service before the first syllable.
     */
    private fun geminiClient(key: String): GeminiTts =
        gemini?.takeIf { geminiKey == key } ?: GeminiTts(key).also {
            gemini = it
            geminiKey = key
        }

    fun stop() {
        stopped.set(true)
        tts?.stop()
        gemini?.stopPlayback()
        speechJob?.cancel()
        speechJob = null
        speechDone?.complete(Unit)
        onSpeakingChanged?.invoke(false)
    }

    private fun start(text: String, local: Boolean = false): Job? {
        val clean = SpeechPlan.clean(text)
        if (clean.isEmpty()) return null
        stop()
        stopped.set(false)
        val done = CompletableDeferred<Unit>()
        speechDone = done
        val job = scope.launch {
            try {
                deliver(clean, done, local)
            } finally {
                if (!done.isCompleted) done.complete(Unit)
                onSpeakingChanged?.invoke(false)
            }
        }
        speechJob = job
        return job
    }

    private suspend fun deliver(
        text: String,
        done: CompletableDeferred<Unit>,
        local: Boolean,
    ) {
        onSpeakingChanged?.invoke(true)
        if (!local && speakWithGemini(text)) return
        speakWithAndroid(text, done)
    }

    /**
     * True when the cloud voice actually played something. Any failure — no
     * key, no signal, an empty quota, a model that didn't answer — returns
     * false so the phone's own voice takes over instead of going silent.
     */
    private suspend fun speakWithGemini(text: String): Boolean = coroutineScope {
        val key = prefs.getString(KEY_API_KEY, "").orEmpty().trim()
        val mode = prefs.getString(KEY_ENGINE, ENGINE_AUTO).orEmpty()
        if (key.isEmpty() || mode == ENGINE_ANDROID || !online()) return@coroutineScope false

        val client = geminiClient(key)
        val style = prefs.getString(KEY_STYLE, GeminiTts.DEFAULT_STYLE).orEmpty()
            .ifBlank { GeminiTts.DEFAULT_STYLE }
        val voice = prefs.getString(KEY_GEMINI_VOICE, GeminiTts.DEFAULT_VOICE).orEmpty()
            .ifBlank { GeminiTts.DEFAULT_VOICE }

        // Asking for the whole reply in one request means the first word waits
        // for the last sentence to be synthesised. The opening line goes alone,
        // so she starts talking in one sentence's worth of time, and the rest is
        // written to audio while that line is already playing.
        val pieces = SpeechPlan.split(text)
        val opener = client.synthesize(SpeechPlan.script(pieces.first()), style, voice)
            ?: return@coroutineScope false
        val rest = if (pieces.size > 1) {
            async(Dispatchers.IO) {
                client.synthesize(SpeechPlan.script(pieces[1]), style, voice)
            }
        } else {
            null
        }

        if (stopped.get()) return@coroutineScope true
        // Blocking playback: it belongs off the main thread, or a long reply
        // freezes the screen while she talks.
        withContext(Dispatchers.IO) { client.play(opener, stopped) }

        val remainder = rest?.await()
        if (!stopped.get() && remainder != null) {
            withContext(Dispatchers.IO) { client.play(remainder, stopped) }
        }
        true
    }

    private suspend fun speakWithAndroid(text: String, done: CompletableDeferred<Unit>) {
        if (!ttsReady) {
            // A receiver can create this a moment before the engine answers;
            // speaking into an uninitialised engine is silence with no error.
            withTimeoutOrNull(ENGINE_WAIT_MS) { ready.await() }
        }
        val engine = tts
        if (engine == null || !ttsReady) return

        val lines = SpeechPlan.lines(text)
        if (lines.isEmpty()) return
        for ((index, line) in lines.withIndex()) {
            if (stopped.get()) return
            if (index > 0 && line.pauseBeforeMs > 0) {
                val pauseId = "pause-$index-${System.nanoTime()}"
                val paused = CompletableDeferred<Unit>()
                speechDone = paused
                lastUtteranceId = pauseId
                engine.playSilentUtterance(
                    line.pauseBeforeMs.toLong(),
                    TextToSpeech.QUEUE_FLUSH,
                    pauseId,
                )
                withTimeoutOrNull(line.pauseBeforeMs + 1_500L) { paused.await() }
            }
            // Rate and pitch are engine state rather than per-utterance
            // parameters (Android has no KEY_PARAM_RATE), so each sentence is
            // spoken and waited for — otherwise the last value set applies to
            // every queued line and the pacing is flat again.
            engine.setSpeechRate(line.rate)
            engine.setPitch(line.pitch)
            val id = "sensei-$index-${System.nanoTime()}"
            val spoken = CompletableDeferred<Unit>()
            speechDone = spoken
            lastUtteranceId = id
            engine.speak(line.text, TextToSpeech.QUEUE_FLUSH, null, id)
            // A broken engine never calls onDone; don't hang the caller.
            withTimeoutOrNull(SPEECH_LINE_TIMEOUT_MS) { spoken.await() }
        }
        done.complete(Unit)
    }

    private fun online(): Boolean = try {
        val manager = context.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
        val caps = manager?.activeNetwork?.let { manager.getNetworkCapabilities(it) }
        caps?.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) == true
    } catch (e: Exception) {
        false
    }

    fun shutdown() {
        isListening = false
        recognizer?.destroy()
        recognizer = null
        stop()
        tts?.shutdown()
        tts = null
        ttsReady = false
    }

    private val listener = object : RecognitionListener {
        override fun onReadyForSpeech(params: android.os.Bundle?) = Unit

        override fun onBeginningOfSpeech() = Unit

        override fun onRmsChanged(rmsdB: Float) = Unit

        override fun onBufferReceived(buffer: ByteArray?) = Unit

        override fun onEndOfSpeech() = Unit

        override fun onError(error: Int) {
            isListening = false
            onListeningChanged?.invoke(false)
            onError?.invoke(describe(error))
        }

        override fun onResults(results: android.os.Bundle?) {
            isListening = false
            onListeningChanged?.invoke(false)
            val text = results
                ?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                ?.firstOrNull()
                .orEmpty()
                .trim()
            if (text.isEmpty()) onError?.invoke("I didn't catch that.") else onResult?.invoke(text)
        }

        override fun onPartialResults(partialResults: android.os.Bundle?) {
            val text = partialResults
                ?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                ?.firstOrNull()
                .orEmpty()
            if (text.isNotEmpty()) onPartial?.invoke(text)
        }

        override fun onEvent(eventType: Int, params: android.os.Bundle?) = Unit
    }

    private fun describe(error: Int): String = when (error) {
        SpeechRecognizer.ERROR_AUDIO -> "Audio recording error."
        SpeechRecognizer.ERROR_CLIENT -> "Speech recognizer error."
        SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS -> "Microphone permission is missing."
        SpeechRecognizer.ERROR_NETWORK,
        SpeechRecognizer.ERROR_NETWORK_TIMEOUT -> "Speech recognition needs a network connection."
        SpeechRecognizer.ERROR_NO_MATCH -> "I didn't catch that."
        SpeechRecognizer.ERROR_RECOGNIZER_BUSY -> "The speech recognizer is busy."
        SpeechRecognizer.ERROR_SERVER -> "The speech service had an error."
        SpeechRecognizer.ERROR_SPEECH_TIMEOUT -> "I didn't hear anything."
        else -> "Speech recognition failed ($error)."
    }

    companion object {
        const val PREFS = "sensei"
        const val KEY_API_KEY = "gemini_api_key"
        const val KEY_VOICE = "tts_voice"
        const val KEY_ENGINE = "tts_engine"
        const val KEY_GEMINI_VOICE = "tts_gemini_voice"
        const val KEY_STYLE = "tts_style"
        const val KEY_ENGINE_PACKAGE = "tts_engine_package"
        const val KEY_STT_LOCAL = "stt_on_device"

        const val ENGINE_AUTO = "auto"
        const val ENGINE_ANDROID = "android"

        private const val ENGINE_WAIT_MS = 6_000L
        private const val SPEECH_LINE_TIMEOUT_MS = 120_000L

        /** Silence after the last word that ends the utterance. */
        private const val COMPLETE_SILENCE_MS = 800L

        /** Silence that lets the recogniser guess the utterance is ending. */
        private const val POSSIBLY_COMPLETE_SILENCE_MS = 400L
    }
}

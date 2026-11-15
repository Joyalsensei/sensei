package com.sensei.phone.voice

import android.content.Context
import android.content.Intent
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.speech.tts.Voice
import java.util.Locale

/**
 * Android's own STT and TTS (Design B: speech never leaves the phone).
 *
 * Callbacks are invoked on the main thread; the owner updates the UI directly.
 */
class PhoneVoice(private val context: Context) {

    var onResult: ((String) -> Unit)? = null
    var onPartial: ((String) -> Unit)? = null
    var onError: ((String) -> Unit)? = null
    var onListeningChanged: ((Boolean) -> Unit)? = null
    var onSpeakingChanged: ((Boolean) -> Unit)? = null

    var isListening = false
        private set

    private var tts: TextToSpeech? = null
    private var ttsReady = false
    private var recognizer: SpeechRecognizer? = null

    /** Chosen engine voice, by name; null means "pick the best one". */
    private var preferredVoice: String? = null

    init {
        tts = TextToSpeech(context.applicationContext) { status ->
            ttsReady = status == TextToSpeech.SUCCESS
            if (ttsReady) {
                // Order matters: setting the language resets the voice, so the
                // chosen one is applied after it.
                tts?.language = Locale.getDefault()
                applyVoice(preferredVoice)
                tts?.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
                    override fun onStart(utteranceId: String?) {
                        onSpeakingChanged?.invoke(true)
                    }

                    override fun onDone(utteranceId: String?) {
                        onSpeakingChanged?.invoke(false)
                    }

                    // This is the abstract member; the two-arg overload added in
                    // API 21 delegates here by default.
                    override fun onError(utteranceId: String?) {
                        onSpeakingChanged?.invoke(false)
                    }
                })
            }
        }
    }

    fun startListening() {
        if (isListening) return
        if (!SpeechRecognizer.isRecognitionAvailable(context)) {
            onError?.invoke("Speech recognition isn't available on this device.")
            return
        }

        if (recognizer == null) {
            recognizer = SpeechRecognizer.createSpeechRecognizer(context).also {
                it.setRecognitionListener(listener)
            }
        }

        val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true)
            putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, Locale.getDefault().toLanguageTag())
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
     * Voices this phone can speak with, best first.
     *
     * The engine's default is often the compact voice, which is exactly why it
     * sounds robotic; the higher-quality ones are usually installed already and
     * never get used. Network voices are kept, since they are the best sounding
     * on most phones, but local ones are ranked above them at equal quality so
     * she still talks with no data.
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
        if (voice.locale.country == wanted.country) score += 2
        if (!voice.isNetworkConnectionRequired) score += 1
        return score
    }

    fun speak(text: String) {
        val engine = tts
        if (engine == null || !ttsReady) {
            onSpeakingChanged?.invoke(false)
            return
        }
        engine.speak(text, TextToSpeech.QUEUE_FLUSH, null, "sensei")
    }

    fun shutdown() {
        isListening = false
        recognizer?.destroy()
        recognizer = null
        tts?.stop()
        tts?.shutdown()
        tts = null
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
}

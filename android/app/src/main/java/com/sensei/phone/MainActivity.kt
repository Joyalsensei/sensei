package com.sensei.phone

import android.Manifest
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.os.Bundle
import android.text.method.ScrollingMovementMethod
import android.view.View
import android.view.inputmethod.EditorInfo
import android.widget.EditText
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import com.sensei.phone.brain.Backend
import com.sensei.phone.brain.GeminiClient
import com.sensei.phone.brain.PhoneBrain
import com.sensei.phone.brain.ToolRegistry
import com.sensei.phone.databinding.ActivityMainBinding
import com.sensei.phone.memory.MemoryStore
import com.sensei.phone.voice.PhoneVoice
import kotlinx.coroutines.launch

/**
 * Phase 2: one screen, one brain.
 *
 * The phone does STT and TTS, sends only text to Gemini, and runs tools
 * locally. The mode chip is always PHONE — the PC relay arrives in Phase 5.
 */
class MainActivity : AppCompatActivity() {

    private lateinit var binding: ActivityMainBinding
    private lateinit var prefs: SharedPreferences
    private lateinit var memory: MemoryStore
    private lateinit var registry: ToolRegistry
    private lateinit var voice: PhoneVoice

    private var brain: PhoneBrain? = null
    private var busy = false
    private val transcript = StringBuilder()

    private val micPermission =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
            if (granted) {
                voice.startListening()
            } else {
                toast("Microphone permission is needed.")
            }
        }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)

        prefs = getSharedPreferences(PREFS, MODE_PRIVATE)
        memory = MemoryStore(this)
        registry = ToolRegistry(memory)
        voice = PhoneVoice(this)

        binding.chip.text = Backend.PHONE.label
        binding.transcript.movementMethod = ScrollingMovementMethod()

        wireVoice()
        wireButtons()
        rebuildBrain()

        appendLine("SENSEI", "Ready. Tap Talk and speak, or type below.")
        setStatus("Ready")
    }

    private fun wireVoice() {
        voice.onPartial = { text -> setStatus("Hearing: $text") }
        voice.onResult = { text ->
            setStatus("Ready")
            send(text)
        }
        voice.onListeningChanged = { listening ->
            binding.mic.text = if (listening) "Stop" else "Talk"
            setStatus(if (listening) "Listening…" else "Ready")
        }
        voice.onError = { message ->
            setStatus("Ready")
            toast(message)
        }
        voice.onSpeakingChanged = { speaking ->
            if (speaking) setStatus("Speaking…") else if (!busy) setStatus("Ready")
        }
    }

    private fun wireButtons() {
        binding.mic.setOnClickListener {
            if (apiKey().isEmpty()) {
                appendLine("SENSEI", "I need a Gemini API key first — tap Key.")
                showKeyDialog()
                return@setOnClickListener
            }
            if (voice.isListening) voice.stopListening() else requestMic()
        }

        binding.send.setOnClickListener { submitTyped() }

        binding.input.setOnEditorActionListener { _, actionId, _ ->
            if (actionId == EditorInfo.IME_ACTION_SEND) {
                submitTyped()
                true
            } else {
                false
            }
        }

        binding.keyButton.setOnClickListener { showKeyDialog() }
    }

    private fun submitTyped() {
        val text = binding.input.text?.toString().orEmpty()
        binding.input.setText("")
        send(text)
    }

    private fun requestMic() {
        val granted = ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) ==
            PackageManager.PERMISSION_GRANTED
        if (granted) voice.startListening() else micPermission.launch(Manifest.permission.RECORD_AUDIO)
    }

    private fun send(raw: String) {
        // Dropping the message silently made a slow turn look like a dead app.
        if (busy) {
            setStatus("Still answering the last one…")
            return
        }
        val text = raw.trim()
        if (text.isEmpty()) return

        val key = apiKey()
        if (key.isEmpty()) {
            appendLine("SENSEI", "I need a Gemini API key first — tap Key.")
            showKeyDialog()
            return
        }

        val active = brain ?: PhoneBrain(GeminiClient(key), registry).also { brain = it }
        busy = true
        if (voice.isListening) voice.stopListening()
        appendLine("You", text)
        setStatus("Thinking…")

        lifecycleScope.launch {
            try {
                val reply = active.ask(text)
                appendLine("SENSEI", reply)
                setStatus("Speaking…")
                voice.speak(reply)
            } catch (e: Exception) {
                appendLine("SENSEI", "I couldn't think that through: ${e.message ?: "unknown error"}")
                setStatus("Ready")
            } finally {
                busy = false
            }
        }
    }

    private fun rebuildBrain() {
        val key = apiKey()
        brain = if (key.isEmpty()) null else PhoneBrain(GeminiClient(key), registry)
    }

    private fun showKeyDialog() {
        val input = EditText(this).apply {
            hint = "Paste your Gemini API key"
            setText(apiKey())
            setSingleLine()
        }

        AlertDialog.Builder(this)
            .setTitle("Gemini API key")
            .setMessage("Free-tier key from Google AI Studio. It stays on this phone.")
            .setView(input)
            .setPositiveButton("Save") { _, _ ->
                prefs.edit().putString(KEY_API_KEY, input.text.toString().trim()).apply()
                rebuildBrain()
                setStatus("Ready")
                toast("Key saved")
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun apiKey(): String = prefs.getString(KEY_API_KEY, "").orEmpty().trim()

    private fun appendLine(speaker: String, text: String) {
        if (transcript.isNotEmpty()) transcript.append('\n')
        transcript.append(speaker).append(": ").append(text)
        binding.transcript.text = transcript.toString()
        binding.scroll.post { binding.scroll.fullScroll(View.FOCUS_DOWN) }
    }

    private fun setStatus(text: String) {
        binding.status.text = text
    }

    private fun toast(message: String) {
        Toast.makeText(this, message, Toast.LENGTH_SHORT).show()
    }

    override fun onDestroy() {
        voice.shutdown()
        memory.close()
        super.onDestroy()
    }

    private companion object {
        const val PREFS = "sensei"
        const val KEY_API_KEY = "gemini_api_key"
    }
}

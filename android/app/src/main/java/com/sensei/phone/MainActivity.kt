package com.sensei.phone

import android.Manifest
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.animation.ObjectAnimator
import android.animation.PropertyValuesHolder
import android.animation.ValueAnimator
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.inputmethod.EditorInfo
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import com.sensei.phone.brain.Backend
import com.sensei.phone.brain.GeminiClient
import com.sensei.phone.brain.GroqClient
import com.sensei.phone.brain.LlmChain
import com.sensei.phone.brain.LlmClient
import com.sensei.phone.brain.OpenRouterClient
import com.sensei.phone.brain.PhoneBrain
import com.sensei.phone.brain.QuickActions
import com.sensei.phone.brain.ToolRegistry
import com.sensei.phone.databinding.ActivityMainBinding
import com.sensei.phone.memory.MemoryStore
import com.sensei.phone.control.Agenda
import com.sensei.phone.control.CheckIn
import com.sensei.phone.control.Info
import com.sensei.phone.control.PhoneControls
import com.sensei.phone.control.Scheduler
import com.sensei.phone.control.Search
import com.sensei.phone.sync.RelayClient
import com.sensei.phone.sync.SyncClient
import com.sensei.phone.sync.SyncException
import com.sensei.phone.voice.GeminiTts
import com.sensei.phone.voice.PhoneVoice
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

/**
 * Phase 2: one screen, one brain.
 *
 * The phone does STT and TTS, sends only text to the model, and runs tools
 * locally. The mode chip follows reachability: PC when the laptop answered a
 * sync, PHONE when it didn't, which is also what gates the laptop-only tools.
 *
 * Memory, though, is already shared: when the laptop is reachable (it gets a
 * tailnet address, so this works on mobile data too) the phone pushes what it
 * saved and pulls the laptop's facts, throttled and never blocking a turn.
 */
class MainActivity : AppCompatActivity() {

    private lateinit var binding: ActivityMainBinding
    private lateinit var prefs: SharedPreferences
    private lateinit var memory: MemoryStore
    private lateinit var registry: ToolRegistry
    private lateinit var voice: PhoneVoice

    /** Shared by the tools and the fast lane, so both dial the same way. */
    private val controls by lazy { PhoneControls(this) }

    /** Shared too: a fast-lane timer and the set_timer tool are one scheduler. */
    private val scheduler by lazy { Scheduler(this, memory) }
    private val info by lazy { Info(this) }
    private val agenda by lazy { Agenda(this) }
    private val syncClient = SyncClient()
    private val relay = RelayClient()

    private var backendMode = Backend.PHONE
    /** Duration of the last turn, so "slow" can be attributed instead of guessed. */
    private var lastTurnMs = 0L

    /** True while audio is actually coming out of the speaker. */
    private var speakingNow = false

    /** Set at the end of a turn: the mic reopens by itself for a follow-up. */
    private var armsFollowUp = false

    /** The breathing animation on the mic, only one runs at a time. */
    private var orbPulse: ObjectAnimator? = null
    private var orbState = Orb.IDLE

    /** How long the last turn took to say its first word. */
    private var lastFirstWordMs = 0L
    private var brain: PhoneBrain? = null
    private var busy = false
    private var syncing = false
    private var lastSyncAt = 0L
    private var lastSyncError = ""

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
        keepClearOfSystemBars()

        prefs = getSharedPreferences(PREFS, MODE_PRIVATE)
        memory = MemoryStore(this)
        relay.update(pcUrl(), pcToken())
        registry = ToolRegistry(
            this,
            memory,
            relay,
            controls = controls,
            scheduler = scheduler,
            info = info,
            agenda = agenda,
            search = Search { prefs.getString(KEY_SEARCH_KEY, "").orEmpty().trim() },
        )
        voice = PhoneVoice(this)
        voice.setPreferredVoice(prefs.getString(KEY_VOICE, null))

        binding.chip.text = backendMode.label

        wireVoice()
        wireButtons()
        setOrb(Orb.IDLE)
        rebuildBrain()
        askForPermissions()

        // The first line names the build: after an install it is the quickest
        // way to tell a new APK from the one that was already there.
        appendLine("SENSEI", "Ready (v${versionLabel()}). Tap Talk and speak, or type below.")
        showReady()
        updateSyncButton()
        syncNow(force = true)
    }

    /**
     * Keep the screen out from under the status bar and the keyboard.
     *
     * Android 15 draws every app edge to edge whether it asked to or not, so
     * the header was sitting behind the battery and clock — the Voice, Key and
     * Sync buttons were physically there and impossible to press. The keyboard
     * had the same problem from below: `adjustResize` does nothing once the app
     * is drawing edge to edge, so the input row stayed hidden behind the keys.
     * Padding the root by the real insets fixes both, and the IME inset is what
     * lifts the text field when the keyboard opens.
     */
    private fun keepClearOfSystemBars() {
        WindowCompat.setDecorFitsSystemWindows(window, false)
        WindowInsetsControllerCompat(window, binding.root).apply {
            isAppearanceLightStatusBars = false
            isAppearanceLightNavigationBars = false
        }
        val side = dp(18)
        val bottom = dp(14)
        ViewCompat.setOnApplyWindowInsetsListener(binding.root) { view, insets ->
            val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars())
            val ime = insets.getInsets(WindowInsetsCompat.Type.ime())
            view.setPadding(
                side + bars.left,
                dp(18) + bars.top,
                side + bars.right,
                bottom + maxOf(bars.bottom, ime.bottom),
            )
            // While the keyboard is up the orb is 88dp of screen nobody can use
            // and the status line is a second row of the same. Both go, so the
            // text field always ends up sitting directly on top of the keys —
            // on a short screen the padding alone left the field stranded under
            // the keyboard, and typing into an invisible box looks exactly like
            // typing doing nothing.
            val typing = ime.bottom > 0
            binding.mic.visibility = if (typing) View.GONE else View.VISIBLE
            binding.status.visibility = if (typing) View.GONE else View.VISIBLE
            if (typing) scrollToLatest()
            insets
        }
        // A listener installed after the first dispatch gets nothing until the
        // next inset change, and "nothing" here is a header under the status bar
        // and a text field under the keyboard.
        ViewCompat.requestApplyInsets(binding.root)
        // The transcript is a scroller, not a control: it must never be able to
        // take focus away from the text field.
        binding.scroll.isFocusable = false
        binding.scroll.isFocusableInTouchMode = false
        // Typing should keep the newest message in view, keyboard and all.
        binding.input.setOnFocusChangeListener { _, focused ->
            if (focused) scrollToLatest()
        }
    }

    /**
     * The permissions a spoken request would arrive too late for.
     *
     * Reminders are notifications (Android 13+ won't post one without the
     * grant), and "call Jo" needs contacts to turn a name into a number and
     * CALL_PHONE to dial it — a prompt shown at call time would come after the
     * answer she has already given. Denied, everything still works the honest
     * way: no notification is ever promised, and the dialer opens dialled
     * instead of calling.
     */
    private fun askForPermissions() {
        val wanted = mutableListOf<String>()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            wanted += Manifest.permission.POST_NOTIFICATIONS
        }
        for (permission in listOf(
            Manifest.permission.READ_CONTACTS,
            Manifest.permission.CALL_PHONE,
            Manifest.permission.READ_CALENDAR,
            // Without this she can read the calendar but not put anything in it,
            // and adding an event would quietly become "open the editor".
            Manifest.permission.WRITE_CALENDAR,
        )) {
            if (checkSelfPermission(permission) != PackageManager.PERMISSION_GRANTED) wanted += permission
        }
        if (wanted.isNotEmpty()) requestPermissions(wanted.toTypedArray(), PERMISSION_REQUEST)
        askForExactAlarms()
    }

    /**
     * Exact alarms are a separate switch on Android 12+.
     *
     * Without it `setAlarmClock` throws, which is exactly what "Android blocked
     * the reminder" was: no alarm, no notification, nothing to find. Android
     * only grants this through its own settings screen, so it is offered once
     * here and reminders still fire (a little late) if it's refused.
     */
    private fun askForExactAlarms() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.S) return
        val alarms = getSystemService(android.app.AlarmManager::class.java) ?: return
        if (alarms.canScheduleExactAlarms()) return
        if (prefs.getBoolean(KEY_ASKED_EXACT, false)) return
        prefs.edit().putBoolean(KEY_ASKED_EXACT, true).apply()
        AlertDialog.Builder(this)
            .setTitle("On-time reminders")
            .setMessage(
                "Android needs your permission to ring a reminder at the exact minute. " +
                    "Without it, reminders can arrive a few minutes late.",
            )
            .setPositiveButton("Allow") { _, _ ->
                try {
                    startActivity(
                        android.content.Intent(
                            android.provider.Settings.ACTION_REQUEST_SCHEDULE_EXACT_ALARM,
                            android.net.Uri.parse("package:$packageName"),
                        ),
                    )
                } catch (e: Exception) {
                    toast("Open Settings › Apps › SENSEI › Alarms & reminders.")
                }
            }
            .setNegativeButton("Later", null)
            .show()
    }

    override fun onResume() {
        super.onResume()
        // Returning to the app is the natural moment to catch up; the throttle
        // keeps a brief app-switch from hammering the laptop.
        syncNow(force = false)
    }

    /**
     * Pick which engine voice she speaks with.
     *
     * Whose voice sounds right is subjective, so this is a list rather than me
     * hardcoding my favourite: the names and quality flags are the phone's own,
     * and the chosen one is remembered across launches.
     */
    private fun showVoiceDialog() {
        // Gemini first: it is the one that acts rather than reads. The phone's
        // own voices stay listed below it so there is always an offline answer.
        val cloudVoices = GeminiTts.VOICES
        val localVoices = voice.voices()
        val engineItem = "Speech engine… (now: ${voice.engineName()})"
        val sttItem = "Recognition… (now: ${if (voice.usesOnDevice()) "on-device" else "network"})"
        val labels = cloudVoices.map { "$it · Gemini (needs data)" } +
            listOf(engineItem, sttItem) +
            localVoices.map { item ->
                val quality = if (item.quality >= android.speech.tts.Voice.QUALITY_HIGH) " · high" else ""
                val offline = if (item.isNetworkConnectionRequired) " · needs data" else ""
                "${item.name} · this phone$quality$offline"
            }

        AlertDialog.Builder(this)
            .setTitle("Voice · v${versionLabel()}")
            .setItems(labels.toTypedArray()) { _, index ->
                when {
                    index < cloudVoices.size -> {
                        prefs.edit()
                            .putString(PhoneVoice.KEY_ENGINE, PhoneVoice.ENGINE_AUTO)
                            .putString(PhoneVoice.KEY_GEMINI_VOICE, cloudVoices[index])
                            .apply()
                        appendLine(
                            "SENSEI",
                            if (apiKey().isEmpty()) {
                                "That's a Gemini voice — paste a Gemini key and I'll switch to it."
                            } else {
                                "Voice set to ${cloudVoices[index]} (Gemini)."
                            },
                        )
                    }
                    // An offline engine (say, one running Kokoro) shows up here
                    // once its app is installed; picking it keeps every reply on
                    // the phone, with no key and no network.
                    index == cloudVoices.size -> {
                        showEngineDialog()
                        return@setItems
                    }
                    index == cloudVoices.size + 1 -> {
                        showRecognitionDialog()
                        return@setItems
                    }
                    else -> {
                        val chosen = localVoices[index - cloudVoices.size - 2]
                        prefs.edit()
                            .putString(PhoneVoice.KEY_ENGINE, PhoneVoice.ENGINE_ANDROID)
                            .putString(PhoneVoice.KEY_VOICE, chosen.name)
                            .apply()
                        appendLine("SENSEI", "Voice set to the phone's ${chosen.name}.")
                    }
                }
                voice.reload()
                voice.speak("This is how I sound, boss.")
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    /**
     * Which installed engine she talks through.
     *
     * Installed TTS apps register themselves as engines, which is how a neural
     * voice (Kokoro/Piper via sherpa-onnx) becomes her voice without bundling a
     * 120 MB model in this APK.
     */
    private fun showEngineDialog() {
        val engines = voice.engines()
        if (engines.isEmpty()) {
            toast("The speech engine is still starting — try again in a second.")
            return
        }
        val labels = engines.map { "${it.label} · ${it.name}" }.toTypedArray()
        AlertDialog.Builder(this)
            .setTitle("Speech engine")
            .setItems(labels) { _, index ->
                val chosen = engines[index]
                voice.setEngine(chosen.name)
                appendLine(
                    "SENSEI",
                    "Engine set to ${chosen.label}. Tap Voice again to pick one of its voices.",
                )
            }
            .setNeutralButton("System default") { _, _ ->
                voice.setEngine(null)
                appendLine("SENSEI", "Back to the phone's default speech engine.")
            }
            .show()
    }

    /**
     * On-device recognition is faster, but it is not installed everywhere and
     * its accuracy varies. Keeping the network recogniser one tap away means a
     * bad on-device model is a setting, not a dead end.
     */
    private fun showRecognitionDialog() {
        val available = voice.onDeviceAvailable()
        val labels = arrayOf(
            if (available) "On-device (fastest)" else "On-device (not installed on this phone)",
            "Network (Google)",
        )
        AlertDialog.Builder(this)
            .setTitle("Speech recognition")
            .setItems(labels) { _, index ->
                if (index == 0 && !available) {
                    voice.setSttLocal(false)
                    appendLine(
                        "SENSEI",
                        "This phone has no on-device recogniser, so I'll use the network one.",
                    )
                    return@setItems
                }
                voice.setSttLocal(index == 0)
                appendLine(
                    "SENSEI",
                    if (index == 0) {
                        "I'll recognise your speech on the phone now."
                    } else {
                        "I'll use Google's speech recognition."
                    },
                )
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun wireVoice() {
        voice.onPartial = { text -> setStatus("Hearing: $text") }
        voice.onResult = { text ->
            setStatus("Ready")
            send(text)
        }
        voice.onListeningChanged = { listening ->
            setOrb(if (listening) Orb.LISTENING else Orb.IDLE)
            setStatus(if (listening) "Listening…" else "Ready")
        }
        voice.onError = { message ->
            setStatus("Ready")
            toast(message)
        }
        voice.onSpeakingChanged = { speaking ->
            speakingNow = speaking
            if (speaking) {
                setOrb(Orb.SPEAKING)
                setStatus("Speaking… · tap Stop to cut me off")
            } else {
                setOrb(Orb.IDLE)
                if (!busy) showReady()
                maybeFollowUp()
            }
        }
    }

    /** What the mic is doing, so the orb can say it without words. */
    private enum class Orb { IDLE, LISTENING, THINKING, SPEAKING }

    /**
     * Colour and movement for the mic: listening breathes outward, thinking
     * pulses in place, speaking holds steady in its own colour.
     *
     * The animation is the point. "Is she listening?" was only answerable by
     * reading a 12sp status line, and a still orb gives no clue that the phone
     * is waiting for you to stop talking.
     */
    private fun setOrb(state: Orb) {
        binding.mic.text = when (state) {
            Orb.IDLE -> "Talk"
            Orb.LISTENING -> "Stop"
            Orb.THINKING -> "…"
            Orb.SPEAKING -> "Stop"
        }
        binding.mic.background = orbBackground(state)
        if (state == orbState && orbPulse?.isRunning == true) return
        orbState = state

        orbPulse?.cancel()
        orbPulse = null
        binding.mic.alpha = 1f
        binding.mic.scaleX = 1f
        binding.mic.scaleY = 1f

        val pulse = when (state) {
            // Listening grows and shrinks, the way a person leans in.
            Orb.LISTENING -> ObjectAnimator.ofPropertyValuesHolder(
                binding.mic,
                PropertyValuesHolder.ofFloat(View.SCALE_X, 1f, 1.09f),
                PropertyValuesHolder.ofFloat(View.SCALE_Y, 1f, 1.09f),
            ).apply { duration = LISTEN_PULSE_MS }
            // Thinking fades in place: no movement, just life.
            Orb.THINKING -> ObjectAnimator.ofFloat(binding.mic, View.ALPHA, 1f, 0.55f)
                .apply { duration = THINK_PULSE_MS }
            Orb.IDLE, Orb.SPEAKING -> null
        }
        if (pulse != null) {
            pulse.repeatMode = ValueAnimator.REVERSE
            pulse.repeatCount = ValueAnimator.INFINITE
            pulse.start()
            orbPulse = pulse
        }
    }

    private fun orbBackground(state: Orb): GradientDrawable {
        val (fill, stroke) = when (state) {
            Orb.IDLE -> "#35356B" to "#4B4B8F"
            Orb.LISTENING -> "#1E5C4C" to "#35B894"
            Orb.THINKING -> "#5E4A18" to "#C9A43A"
            Orb.SPEAKING -> "#402F63" to "#8E6BFF"
        }
        return GradientDrawable().apply {
            shape = GradientDrawable.OVAL
            setColor(Color.parseColor(fill))
            setStroke(dp(1), Color.parseColor(stroke))
        }
    }

    /**
     * Keep the conversation going without a tap.
     *
     * After she finishes answering, the mic opens again on its own for the
     * obvious follow-up ("and tomorrow?"). It only re-arms once per turn, and
     * only while the screen is actually in front of the user — a phone listening
     * in someone's pocket is a battery drain and a privacy problem.
     */
    private fun maybeFollowUp() {
        if (!armsFollowUp) return
        armsFollowUp = false
        if (!lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) return
        val granted = ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) ==
            PackageManager.PERMISSION_GRANTED
        if (!granted || !hasProvider()) return
        lifecycleScope.launch {
            // A beat, so her last word isn't clipped by the mic opening.
            delay(450)
            if (!busy && !voice.isListening) voice.startListening()
        }
    }

    private fun wireButtons() {
        binding.mic.setOnClickListener {
            if (!hasProvider()) {
                appendLine("SENSEI", "I need an AI key first — tap Key.")
                showKeyDialog()
                return@setOnClickListener
            }
            when {
                voice.isListening -> voice.stopListening()
                // The fastest way to shut her up is the button that started it.
                speakingNow -> {
                    voice.stop()
                    setStatus("Ready")
                }
                else -> {
                    armsFollowUp = false
                    requestMic()
                }
            }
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
        binding.voiceButton.setOnClickListener { showVoiceDialog() }

        binding.syncButton.setOnClickListener {
            if (pcUrl().isEmpty() || pcToken().isEmpty()) showPcDialog() else syncNow(force = true)
        }
        binding.syncButton.setOnLongClickListener {
            showPcDialog()
            true
        }
    }

    private fun submitTyped() {
        val text = binding.input.text?.toString().orEmpty()
        binding.input.setText("")
        // Typed at a keyboard: don't grab the microphone afterwards, they are
        // clearly not talking.
        send(text, followUp = false)
    }

    private fun requestMic() {
        val granted = ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) ==
            PackageManager.PERMISSION_GRANTED
        if (granted) voice.startListening() else micPermission.launch(Manifest.permission.RECORD_AUDIO)
    }

    private fun send(raw: String, followUp: Boolean = true) {
        // Dropping the message silently made a slow turn look like a dead app.
        if (busy) {
            setStatus("Still answering the last one…")
            return
        }
        val text = raw.trim()
        if (text.isEmpty()) return
        // A real turn means the last check-in was seen, so "two ignored in a row"
        // starts over and she'll ask again tomorrow.
        CheckIn.answered(this)

        if (!hasProvider()) {
            appendLine("SENSEI", "I need an AI key first — tap Key.")
            showKeyDialog()
            return
        }

        val active = brain ?: buildBrain() ?: return
        brain = active
        busy = true
        if (voice.isListening) voice.stopListening()
        appendLine("You", text)
        setOrb(Orb.THINKING)
        setStatus("Thinking…")

        lifecycleScope.launch {
            val startedAt = System.currentTimeMillis()
            var spoke = false
            lastFirstWordMs = 0L
            // Null when the phone's own engine will do the talking; then there
            // is nothing to overlap and the whole reply is spoken at the end.
            val stream = voice.stream()
            try {
                val reply = active.ask(text) { sentence ->
                    if (!spoke) {
                        spoke = true
                        lastFirstWordMs = System.currentTimeMillis() - startedAt
                    }
                    stream?.say(sentence)
                }
                lastTurnMs = System.currentTimeMillis() - startedAt
                appendLine("SENSEI", reply)
                reportTurn(text, reply, lastTurnMs, active.lastTurnTools)
                setStatus("Speaking…")
                if (stream != null) {
                    // A fast-lane call or a tool's own line was never streamed.
                    if (!spoke) voice.speak(reply, local = active.lastTurnLocalVoice)
                    stream.finish()
                } else {
                    voice.speak(reply, local = active.lastTurnLocalVoice)
                }
                armsFollowUp = followUp
            } catch (e: Exception) {
                stream?.finish()
                lastTurnMs = System.currentTimeMillis() - startedAt
                appendLine("SENSEI", "I couldn't think that through: ${e.message ?: "unknown error"}")
                showReady()
            } finally {
                busy = false
                if (!speakingNow) setOrb(Orb.IDLE)
                // A turn may have saved a fact — ship it while the app is warm.
                // Throttled, so this is at most one request a minute.
                syncNow(force = false)
            }
        }
    }

    /**
     * Report a finished turn to the laptop, so the control room shows what the
     * phone is actually doing. Fire and forget: the HUD is optional, a spoken
     * answer is not, so a sleeping laptop must never disturb a turn.
     */
    private fun reportTurn(user: String, reply: String, ms: Long, tools: List<String>) {
        if (pcUrl().isEmpty() || pcToken().isEmpty()) return
        lifecycleScope.launch {
            try {
                relay.report(
                    JSONObject()
                        .put("user", user)
                        .put("reply", reply)
                        .put("ms", ms)
                        .put("tools", JSONArray(tools))
                        // The phone does thinking and speaking in one stretch, so
                        // the only honest stage boundary it can report is none.
                        .put("stages", JSONObject().put("llm", ms)),
                )
            } catch (e: Exception) {
                // Dashboard only; nothing to recover from.
            }
        }
    }

    // ── Memory sync with the laptop ──────────────────────────────────────────

    private fun syncNow(force: Boolean) {
        val url = pcUrl()
        val token = pcToken()
        if (url.isEmpty() || token.isEmpty() || syncing) return
        val now = System.currentTimeMillis()
        if (!force && now - lastSyncAt < SYNC_INTERVAL_MS) return
        lastSyncAt = now
        syncing = true
        updateSyncButton()

        lifecycleScope.launch {
            try {
                val pushes = withContext(Dispatchers.IO) { memory.pendingPushes() }
                val result = syncClient.sync(url, token, pushes)
                val sent = pushes.filterNot { result.rejected.contains(it.text) }
                val mirrored = withContext(Dispatchers.IO) {
                    memory.ackPushes(sent)   // PC stored these — leave the outbox
                    memory.mergePulled(result.facts)  // PC list is canonical
                }
                lastSyncError = ""
                // The laptop lists its tools, so the phone offers all of them —
                // fetched before the mode flips, or the first PC turn would be
                // offered nothing but the phone's own tools.
                loadLaptopCatalogue()
                // The sync answering means the laptop is there, which is what
                // decides whether the laptop-only tools exist this turn.
                setBackendMode(Backend.PC)
                if (!busy) {
                    val pcTools = registry.laptopToolCount()
                    setStatus(
                        "Synced with laptop — ${sent.size} sent, " +
                            "${memory.countMemories()} facts known ($mirrored from laptop)" +
                            if (pcTools > 0) ", $pcTools laptop tools" else "",
                    )
                }
            } catch (e: Exception) {
                lastSyncError = friendlySyncError(e)
                setBackendMode(Backend.PHONE)
                if (!busy) {
                    setStatus("$lastSyncError · ${memory.pendingSyncCount()} unsent")
                }
            } finally {
                syncing = false
                updateSyncButton()
            }
        }
    }

    /**
     * Ask the laptop what it can do and register all of it.
     *
     * A failure keeps the previous list: a laptop that dropped off the tailnet
     * for one heartbeat hasn't actually lost its tools, and emptying them would
     * make the next PC turn useless.
     */
    private suspend fun loadLaptopCatalogue() {
        val items = try {
            relay.tools()
        } catch (e: Exception) {
            return
        }
        registry.setLaptopCatalogue(items)
    }

    /**
     * "Failed to connect to /100.x.y.z:8090" tells the user nothing they can
     * act on. A token/sync error already carries a clear sentence; a network
     * failure is almost always Tailscale being off or a stale laptop address.
     */
    /**
     * The chip reports reachability, and the tool list follows it — the laptop
     * tools are only offered while the laptop is actually answering.
     */
    private fun setBackendMode(mode: Backend) {
        if (mode == backendMode) return
        backendMode = mode
        binding.chip.text = mode.label
    }

    private fun friendlySyncError(e: Exception): String =
        if (e is SyncException) {
            e.message ?: "Sync failed."
        } else {
            "Can't reach the laptop — is Tailscale on for both, and is that address current?"
        }

    /** The button doubles as the queue indicator, so unsent facts are visible. */
    private fun updateSyncButton() {
        binding.syncButton.text = when {
            syncing -> "…"
            pcUrl().isEmpty() || pcToken().isEmpty() -> "Sync"
            else -> {
                val pending = memory.pendingSyncCount()
                if (pending > 0) "Sync $pending" else "Sync"
            }
        }
    }

    private fun showPcDialog() {
        val urlInput = EditText(this).apply {
            // The 100.x address can change when Tailscale is reinstalled, so
            // the laptop's MagicDNS machine name is the more durable choice.
            hint = "laptop's Tailscale address (100.x.y.z) or machine name"
            setText(pcUrl())
            setSingleLine()
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
        }
        val tokenInput = EditText(this).apply {
            hint = "Token from the laptop"
            setText(pcToken())
            setSingleLine()
            // The field opens pre-filled, so a plain paste used to APPEND the
            // new token to the old one — the PC then answers "bad token" and
            // nothing explains why. Select-all means a paste replaces it.
            setSelectAllOnFocus(true)
            // A token is not prose: no autocorrect, no capitalisation.
            inputType = InputType.TYPE_CLASS_TEXT or
                InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD
        }
        val layout = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            val pad = (16 * resources.displayMetrics.density).toInt()
            setPadding(pad, pad, pad, 0)
            addView(urlInput)
            addView(tokenInput)
        }

        AlertDialog.Builder(this)
            .setTitle("Laptop memory sync")
            .setMessage(
                "Address of the laptop over Tailscale — its 100.x.y.z address or " +
                    "machine name — and the SENSEI_PHONE_TOKEN from its .env. " +
                    "Both stay on this phone. Hold Sync to change this later.",
            )
            .setView(layout)
            .setPositiveButton("Save & sync") { _, _ ->
                prefs.edit()
                    .putString(KEY_PC_URL, urlInput.text.toString().trim())
                    .putString(KEY_PC_TOKEN, tokenInput.text.toString().trim())
                    .apply()
                relay.update(pcUrl(), pcToken())
                lastSyncAt = 0
                updateSyncButton()
                syncNow(force = true)
            }
            .setNeutralButton("Pair with code") { _, _ -> showPairDialog() }
            .setNegativeButton("Cancel", null)
            .show()
    }

    /**
     * Pair with six digits instead of copying the token.
     *
     * The laptop prints a code (`sensei-agent pair-code`), the phone trades it
     * for the real token, and the secret never passes through a keyboard. The
     * address lives in this dialog too, because pairing needs somewhere to send
     * the code before a token exists.
     */
    private fun showPairDialog() {
        val urlInput = EditText(this).apply {
            hint = "laptop's Tailscale address (100.x.y.z) or machine name"
            setText(pcUrl())
            setSingleLine()
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
        }
        val codeInput = EditText(this).apply {
            hint = "6-digit code"
            setSingleLine()
            inputType = InputType.TYPE_CLASS_NUMBER
        }
        val layout = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            val pad = (16 * resources.displayMetrics.density).toInt()
            setPadding(pad, pad, pad, 0)
            addView(urlInput)
            addView(codeInput)
        }

        AlertDialog.Builder(this)
            .setTitle("Pair with code")
            .setMessage(
                "Run `sensei-agent pair-code` on the laptop and type the six digits. " +
                    "The code lasts five minutes and works once. Hold Sync to paste the " +
                    "token by hand instead.",
            )
            .setView(layout)
            .setPositiveButton("Pair") { _, _ ->
                val url = urlInput.text.toString().trim()
                val code = codeInput.text.toString().trim()
                if (url.isEmpty() || code.isEmpty()) {
                    toast("I need the laptop's address and the code.")
                    return@setPositiveButton
                }
                prefs.edit().putString(KEY_PC_URL, url).apply()
                // No token yet: the code is what gets it.
                relay.update(url, "")
                setStatus("Pairing…")
                lifecycleScope.launch {
                    try {
                        val token = relay.pair(code)
                        prefs.edit().putString(KEY_PC_TOKEN, token).apply()
                        relay.update(url, token)
                        lastSyncAt = 0
                        updateSyncButton()
                        appendLine("SENSEI", "Paired with the laptop.")
                        syncNow(force = true)
                    } catch (e: Exception) {
                        appendLine("SENSEI", "Pairing failed: ${e.message ?: "unknown error"}")
                        showReady()
                    }
                }
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun rebuildBrain() {
        brain = buildBrain()
    }

    /**
     * Groq first, Gemini as the fallback.
     *
     * Groq's free plan allows about 1,000 requests a day *per model* and its
     * models answer in roughly a second; Gemini's free per-model budget is what
     * used to run out part-way through a conversation and strand the second
     * message. Either key on its own is enough to talk to her.
     */
    private fun buildBrain(): PhoneBrain? {
        val clients = mutableListOf<LlmClient>()
        // One client per key. The chain walks them in order, so a second free
        // key is the cheapest way to double a daily cap — and a spent key sits
        // out for a few minutes instead of being retried every turn.
        for (key in keysIn(groqKey())) clients += GroqClient(key)
        for (key in keysIn(apiKey())) clients += GeminiClient(key)
        // Last, so it only answers once the fast one and the fallback are both
        // spent — but it is a real third tank rather than an error message.
        for (key in keysIn(openRouterKey())) clients += OpenRouterClient(key)
        return if (clients.isEmpty()) {
            null
        } else {
            PhoneBrain(
                LlmChain(clients),
                registry,
                QuickActions(controls, scheduler, info, agenda) { name -> registry.openApp(name) },
            ) { backendMode }
        }
    }

    /**
     * Idle status that also reports how long the last turn took. Without a
     * number there is no way to tell "the model is slow" from "speech is slow".
     */
    private fun showReady() {
        setStatus(
            when {
                lastTurnMs <= 0 -> "Ready"
                lastFirstWordMs > 0 -> "Ready · first word ${lastFirstWordMs} ms · turn ${lastTurnMs} ms"
                else -> "Ready · last turn ${lastTurnMs} ms"
            },
        )
    }

    private fun hasProvider(): Boolean =
        groqKey().isNotEmpty() || apiKey().isNotEmpty() || openRouterKey().isNotEmpty()

    private fun showKeyDialog() {
        // The field opens pre-filled, so select-all keeps a paste from
        // appending to the key that is already there.
        val groqInput = EditText(this).apply {
            hint = "Groq keys (console.groq.com) — comma separated, tried first"
            setText(groqKey())
            setSingleLine()
            setSelectAllOnFocus(true)
            inputType = InputType.TYPE_CLASS_TEXT or
                InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD
        }
        val openRouterInput = EditText(this).apply {
            hint = "OpenRouter keys (openrouter.ai) — comma separated, last resort"
            setText(openRouterKey())
            setSingleLine()
            setSelectAllOnFocus(true)
            inputType = InputType.TYPE_CLASS_TEXT or
                InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD
        }
        val searchInput = EditText(this).apply {
            hint = "Exa API key (exa.ai) — for web search"
            setText(searchKey())
            setSingleLine()
            setSelectAllOnFocus(true)
            inputType = InputType.TYPE_CLASS_TEXT or
                InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD
        }
        val geminiInput = EditText(this).apply {
            hint = "Gemini keys (Google AI Studio) — comma separated, fallback"
            setText(apiKey())
            setSingleLine()
            setSelectAllOnFocus(true)
            inputType = InputType.TYPE_CLASS_TEXT or
                InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD
        }
        val layout = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            val pad = (16 * resources.displayMetrics.density).toInt()
            setPadding(pad, pad / 2, pad, 0)
            addView(groqInput)
            addView(geminiInput)
            addView(openRouterInput)
            addView(searchInput)
        }

        AlertDialog.Builder(this)
            .setTitle("AI keys · v${versionLabel()}")
            .setMessage(
                "Groq is used first — free tier, about 1,000 requests a day per model " +
                    "and much faster replies. Gemini is the fallback for when Groq is " +
                    "out. Either key alone is enough. The Exa key is what lets her " +
                    "actually search the web instead of guessing. The Gemini key also " +
                    "gives her the better voice — tap Voice to pick one. All three stay " +
                    "on this phone.\n\nEach free tier is per key, so paste two or three " +
                    "comma-separated keys and the daily limits add up. A key that runs " +
                    "out sits out for a few minutes instead of being retried on every turn.\n\n" +
                    "OpenRouter is the third tank: it asks the catalogue which models are free " +
                    "right now and uses those, so it needs no model list from you — just a key " +
                    "from openrouter.ai/keys.",
            )
            .setView(layout)
            .setPositiveButton("Save") { _, _ ->
                prefs.edit()
                    .putString(KEY_GROQ_KEY, groqInput.text.toString().trim())
                    .putString(KEY_API_KEY, geminiInput.text.toString().trim())
                    .putString(KEY_OPENROUTER_KEY, openRouterInput.text.toString().trim())
                    .putString(KEY_SEARCH_KEY, searchInput.text.toString().trim())
                    .apply()
                rebuildBrain()
                setStatus("Ready")
                toast("Keys saved")
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    /** "key1, key2  key3" -> three keys. One field, many free tiers. */
    private fun keysIn(raw: String): List<String> =
        raw.split(',', ' ', '\n', ';')
            .map { it.trim() }
            .filter { it.isNotEmpty() }
            .distinct()

    private fun apiKey(): String = prefs.getString(KEY_API_KEY, "").orEmpty().trim()

    private fun groqKey(): String = prefs.getString(KEY_GROQ_KEY, "").orEmpty().trim()

    private fun searchKey(): String = prefs.getString(KEY_SEARCH_KEY, "").orEmpty().trim()

    private fun openRouterKey(): String =
        prefs.getString(KEY_OPENROUTER_KEY, "").orEmpty().trim()

    private fun versionLabel(): String = try {
        packageManager.getPackageInfo(packageName, 0).versionName.orEmpty()
    } catch (e: Exception) {
        "?"
    }

    private fun pcUrl(): String = prefs.getString(KEY_PC_URL, "").orEmpty().trim()

    private fun pcToken(): String = prefs.getString(KEY_PC_TOKEN, "").orEmpty().trim()

    /**
     * One message, as a bubble: hers on the left in the app's own colour, the
     * user's on the right. A single joined block of text was hard to follow back
     * through, which is the whole reason for the change.
     */
    private fun appendLine(speaker: String, text: String) {
        if (text.isBlank()) return
        val fromUser = speaker == "You"
        val bubble = TextView(this).apply {
            setText(text)
            textSize = 15.5f
            setTextColor(Color.parseColor(if (fromUser) "#EDEDF2" else "#DEDEE8"))
            setLineSpacing(dp(2).toFloat(), 1f)
            setPadding(dp(14), dp(10), dp(14), dp(10))
            background = bubbleBackground(fromUser)
            // A long answer still has to leave room for the other side.
            maxWidth = (resources.displayMetrics.widthPixels * 0.82f).toInt()
            setTextIsSelectable(true)
        }
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = if (fromUser) Gravity.END else Gravity.START
            setPadding(0, dp(4), 0, dp(4))
            addView(bubble)
        }
        binding.messages.addView(row)
        // The transcript is a conversation, not an archive: old turns are dropped
        // so a long session doesn't grow the view tree without limit.
        while (binding.messages.childCount > MAX_BUBBLES) {
            binding.messages.removeViewAt(0)
        }
        binding.scroll.post { scrollToLatest() }
    }

    /**
     * Scroll the transcript to the newest message without moving focus.
     *
     * `fullScroll(View.FOCUS_DOWN)` was doing the typing bug all by itself: it
     * runs `scrollAndFocus`, which looks for a focusable view in the bounds it is
     * about to reveal and calls `requestFocus()` on it. The text field sits
     * *outside* the scroller, so that search finds nothing, falls back to the
     * ScrollView, and the ScrollView takes the focus the user just gave the text
     * field. The keyboard stays open because the IME was never told to close, but
     * its input connection is gone — every keystroke went nowhere, on a screen
     * that looked perfectly normal. It fired on the keyboard opening, on tapping
     * the field, and on every reply that arrived while the user was typing.
     */
    private fun scrollToLatest() {
        binding.scroll.post {
            // The content height after this frame's layout is the newest message.
            binding.scroll.scrollTo(0, binding.messages.height)
        }
    }

    private fun bubbleBackground(fromUser: Boolean): GradientDrawable =
        GradientDrawable().apply {
            cornerRadius = dp(18).toFloat()
            setColor(Color.parseColor(if (fromUser) "#2B2B47" else "#16161F"))
            if (!fromUser) setStroke(dp(1), Color.parseColor("#23232E"))
        }

    private fun dp(value: Int): Int =
        (value * resources.displayMetrics.density).toInt()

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
        const val PERMISSION_REQUEST = 7
        const val PREFS = "sensei"
        const val KEY_API_KEY = "gemini_api_key"
        const val KEY_GROQ_KEY = "groq_api_key"
        const val KEY_OPENROUTER_KEY = "openrouter_api_key"
        const val KEY_VOICE = "tts_voice"
        const val KEY_SEARCH_KEY = "search_api_key"
        const val KEY_PC_URL = "pc_url"
        const val KEY_PC_TOKEN = "pc_token"
        // At most one sync a minute unless the user taps the button.
        const val SYNC_INTERVAL_MS = 60_000L

        /** How many messages stay on screen. */
        const val MAX_BUBBLES = 80

        const val KEY_ASKED_EXACT = "asked_exact_alarms"
        const val LISTEN_PULSE_MS = 620L
        const val THINK_PULSE_MS = 900L
    }
}

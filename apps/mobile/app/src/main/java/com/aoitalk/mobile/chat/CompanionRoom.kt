package com.aoitalk.mobile.chat

import android.Manifest
import android.content.pm.PackageManager
import android.graphics.ImageDecoder
import android.net.Uri
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.input.InputTransformation
import androidx.compose.foundation.text.input.TextFieldLineLimits
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.*
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.MobileClient
import kotlinx.coroutines.*
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.channels.ReceiveChannel
import org.json.JSONObject

internal fun companionVoiceSlug(characters: List<Character>): String? {
    fun normalize(value: String) = java.text.Normalizer.normalize(value, java.text.Normalizer.Form.NFKC)
        .filterNot { it.isWhitespace() || it in "_-" }.lowercase()
    val canonical = characters.filter { normalize(it.slug) == "meikahime" }
    val matches = canonical.ifEmpty { characters.filter { normalize(it.name) == "鳴花ヒメ" } }
    return matches.singleOrNull()?.slug?.takeIf { it.isNotBlank() }
}

/** A silence timeout or an empty transcript re-arms capture without sending a message. */
internal suspend fun nextCompanionPhrase(
    capture: suspend () -> String?,
    transcribe: suspend (String) -> String,
): String {
    while (true) {
        currentCoroutineContext().ensureActive()
        val wav = capture() ?: continue
        currentCoroutineContext().ensureActive()
        val phrase = transcribe(wav).trim()
        currentCoroutineContext().ensureActive()
        if (phrase.length > 4000) throw DeliveryError("発話が長すぎます。短く区切ってください。")
        if (phrase.isNotBlank()) return phrase
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun CompanionAudioButton(
    label: String, icon: String, checked: Boolean, enabled: Boolean = true, toggle: () -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    TooltipBox(
        positionProvider = TooltipDefaults.rememberPlainTooltipPositionProvider(),
        tooltip = { PlainTooltip { Text(label) } },
        state = rememberTooltipState(),
    ) {
        IconToggleButton(
            checked, { toggle() }, Modifier.semantics { contentDescription = label }, enabled = enabled,
            colors = IconButtonDefaults.iconToggleButtonColors(
                checkedContainerColor = when (icon) {
                    "recording" -> colors.error
                    "microphone" -> colors.primaryContainer
                    else -> colors.surface
                },
                checkedContentColor = when (icon) {
                    "recording" -> colors.onError
                    "microphone" -> colors.onPrimaryContainer
                    else -> colors.primary
                },
            ),
        ) { ChatGlyph(icon) }
    }
}

/** The embedded 113 page leaves the camera controls to its host. */
@Composable
private fun CameraRanges(life: Boolean, selected: String, choose: (String) -> Unit) {
    val options = roomViews.filterKeys { life || it != "room" }.toList()
    SingleChoiceSegmentedButtonRow(Modifier.fillMaxWidth().padding(horizontal = 8.dp)) {
        options.forEachIndexed { index, (key, value) ->
            SegmentedButton(
                selected = key == selected,
                onClick = { choose(key) },
                shape = SegmentedButtonDefaults.itemShape(index, options.size),
                icon = {},
                contentPadding = PaddingValues(horizontal = 2.dp),
                modifier = Modifier.height(36.dp),
            ) { Text(value, maxLines = 1, style = MaterialTheme.typography.labelMedium) }
        }
    }
}

/** Short answers for conversations the character engine does not take part in. They are not kept. */
internal fun previewReply(text: String, activity: String, turn: Int): Cue = when {
    Regex("静かに|話しかけないで").containsMatchIn(text) -> Cue("", "nod")
    Regex("ただいま|帰ったよ").containsMatchIn(text) -> Cue("おかえり！", "happy")
    Regex("何して|なにして").containsMatchIn(text) -> Cue(activities[activity] + "中だよ。", "nod")
    Regex("疲れ|つかれ|つらい|相談|悲しい").containsMatchIn(text) -> Cue("うん。ここで少し休んでいきなよ。", "sad")
    Regex("うまくいった|大成功|嬉しい|うれしい").containsMatchIn(text) -> Cue("やったね！", "happy", bloom = true)
    Regex("やった|合格した|公開した").containsMatchIn(text) ->
        Cue("やったじゃん！", "invite", bloom = true)
    "ハイタッチ" in text -> Cue("はいっ、ここ！", "invite")
    Regex("ありがと|かわいい|上手").containsMatchIn(text) -> Cue("えへへ、ありがと。", "happy")
    else -> Cue(listOf("うん、聞いてるよ。", "ふむふむ。", "うんうん、それで？")[turn % 3], "nod")
}

/** How long a PCM WAV plays. */
internal fun wavMillis(wav: ByteArray): Long {
    if (wav.size < 44) return 0
    val rate = java.nio.ByteBuffer.wrap(wav, 28, 4).order(java.nio.ByteOrder.LITTLE_ENDIAN).int
    return if (rate <= 0) 0 else (wav.size - 44) * 1000L / rate
}

internal const val TELL_EARLY_MS = 6_000L

internal fun isFrontWaiting(asking: Boolean, expecting: Boolean, telling: Boolean): Boolean =
    (asking || expecting) && !telling

internal fun isFrontThinking(asking: Boolean, expecting: Boolean, tellingWaiting: Boolean): Boolean =
    asking || expecting || tellingWaiting

/** What is still to be said of an answer, and how many of its sentences were handed over. */
private class Telling { val rest = Channel<String>(Channel.UNLIMITED); var said = 0 }

/** Streams sentence cues in sync with voice synthesis; keeps the prior listen cue until the first voice arrives or [earlyMs] elapses. */
internal suspend fun runTelling(
    rest: ReceiveChannel<String>,
    firstSentence: String,
    speaksAnswers: Boolean,
    filledUntil: Long = 0L,
    nowMs: () -> Long = { System.currentTimeMillis() },
    earlyMs: Long = TELL_EARLY_MS,
    finishDelayMs: Long = 1_200L,
    synthesize: suspend (String) -> ByteArray?,
    play: suspend (String, ByteArray) -> Unit,
    onCue: (Cue) -> Unit,
    onSaid: (Boolean) -> Unit,
) = coroutineScope {
    val clips = Channel<Pair<String, ByteArray?>>(Channel.RENDEZVOUS)
    launch {
        for (text in rest) {
            val sound = if (!speaksAnswers) null else synthesize(text)
            clips.send(text to sound)
        }
        clips.close()
    }
    var first = true
    var shownEarly = false
    val early = launch {
        delay(earlyMs)
        shownEarly = true
        onCue(Cue(firstSentence, "nod", felt = true, voiced = false))
    }
    for ((text, sound) in clips) {
        early.cancel()
        if (first) delay((filledUntil - nowMs()).coerceIn(0, 6_000))
        val repeatFirst = first && shownEarly
        first = false
        if (!repeatFirst) onCue(Cue(text, "nod", felt = true, voiced = sound != null))
        else if (sound != null) onCue(Cue(text, "none", felt = true, voiced = true, captionOnly = true))
        if (sound != null) play(text, sound) else delay(900L + text.length * 85)
    }
    onSaid(false)
    delay(finishDelayMs)
    onCue(Cue())
}

private fun answers(lines: List<Line>) = lines.filter { it.role == "assistant" && it.text.isNotBlank() }

/** Reserve space above the model so even a close-up leaves the face unobstructed. */
@Composable
internal fun CompanionBubble(text: String) {
    if (text.isBlank()) return
    Box(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 4.dp), contentAlignment = Alignment.Center) {
        Surface(shape = RoundedCornerShape(18.dp, 18.dp, 18.dp, 4.dp),
            color = MaterialTheme.colorScheme.primaryContainer,
            contentColor = MaterialTheme.colorScheme.onPrimaryContainer) {
            key(text) {
                Text(text, Modifier.heightIn(max = 116.dp).verticalScroll(rememberScrollState())
                    .padding(horizontal = 14.dp, vertical = 8.dp))
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun CompanionRoom(
    client: MobileClient, slug: String?, close: () -> Unit, session: String?, character: String?,
    // The conversation on screen, including one not yet created on the server.
    conversation: String? = session,
    // Her own conversation: what is said here goes through the chat, with its chosen model.
    talking: Room? = null, chat: Conversations? = null, visible: Boolean = true,
    bar: @Composable (Boolean) -> Unit,
) {
    val assets = LocalContext.current.assets
    val tabs = remember { CompanionTab.available(assets) }
    val available = tabs.size > 1
    // Not keyed by the conversation: its id changes when the first message creates it on the server.
    var tab by remember(character) { mutableStateOf(tabs.first()) }
    // The chosen 3D model, remembered across visits. The new 113 is the default.
    val modelPrefs = LocalContext.current.getSharedPreferences("workspace.companion", 0)
    var modelPage by remember {
        mutableStateOf(modelPrefs.getString("model3d", null)?.takeIf { it in model3dPages } ?: "front3d113")
    }
    // Coming back to 対面 from 生活 restores the model that was showing.
    var faceTab by remember { mutableStateOf(CompanionTab.Front) }
    var roomText by remember(character) { mutableStateOf("") }
    // Direct delivery restores cancelled and failed messages to the conversation draft.
    val direct = talking?.direct == true
    val draft = if (direct) talking.draft.text else roomText
    // The normal chat may have an unrelated, unfinished draft underneath this room.
    val project = talking?.thread?.projectId
    var roomFiles by remember(character, chat?.roomEpoch, project) { mutableStateOf(emptyList<Attachment>()) }
    val uploading = com.aoitalk.mobile.rememberAction(character, chat?.roomEpoch, project)
    val files = if (direct) talking.draft.files else roomFiles
    val hasInput = draft.isNotBlank() || files.isNotEmpty()
    fun editText(text: String) {
        if (direct) chat?.compose(talking.draft.copy(text = text)) else roomText = text.take(4000)
    }
    val messages = remember(conversation, character) { mutableStateListOf<Pair<Boolean, String>>() }
    /** The answers already there when she started waiting for the next one. */
    var expecting by remember { mutableStateOf<Set<String>?>(null) }
    // Another conversation is being opened: nothing typed or awaited carries over.
    val present = talking != null
    LaunchedEffect(present) { if (!present) { expecting = null; roomText = "" } }
    val life = tab == CompanionTab.Life
    val page = companionPage(tab, faceTab, modelPage)
    var hidden by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    val keyboard = LocalSoftwareKeyboardController.current
    val focus = LocalFocusManager.current
    val haptic = LocalHapticFeedback.current
    val online by client.online.collectAsStateWithLifecycle()
    val store = remember(client) { CompanionStore(client) }
    var result by remember(store) { mutableStateOf<HomeResult?>(null) }
    var ready by remember { mutableStateOf(false) }
    var active by remember { mutableStateOf(false) }
    var status by remember { mutableStateOf<String?>(null) }
    var panel by remember { mutableStateOf("") }
    // What the 3D page was last asked to do: where she is, or how much of the room to show.
    var wish by remember(modelPage) { mutableStateOf<JSONObject?>(null) }
    var living by remember(modelPage) { mutableStateOf("home") }
    var framed by remember(modelPage) { mutableStateOf("full") }
    var cue by remember { mutableStateOf(Cue()) }
    var reaction by remember { mutableStateOf<Job?>(null) }
    var audio by remember { mutableStateOf<Job?>(null) }
    var voice by remember { mutableStateOf(modelPrefs.getBoolean("voice", true)) }
    var r18 by remember { mutableStateOf(R18State.load(modelPrefs)) }
    fun setR18(next: R18State) { r18 = next; next.save(modelPrefs) }
    var spoken by remember { mutableStateOf<Pair<String, ByteArray>?>(null) }
    var microphoneOn by remember(client, character) { mutableStateOf(false) }
    var recording by remember { mutableStateOf(false) }
    var captureJob by remember { mutableStateOf<Job?>(null) }
    fun stopMicrophone() {
        // A paused Activity might not recompose again until it is foregrounded.
        microphoneOn = false
        captureJob?.cancel()
        recording = false
    }
    var pageSpeaking by remember { mutableStateOf(false) }
    // The playback job covers synthesis and all sentences, including the spaces between them.
    LaunchedEffect(audio) {
        val current = audio ?: return@LaunchedEffect
        current.join()
        if (current === audio) audio = null
    }
    var shared by remember { mutableStateOf<ImageBitmap?>(null) }
    var loading by remember { mutableStateOf<Job?>(null) }
    var doing by remember { mutableStateOf("") }
    val record = rememberTouchRecorder(client, session, character)
    var greeted by remember { mutableStateOf(false) }
    var invited by remember { mutableStateOf(false) }
    var quiet by remember { mutableStateOf(false) }
    // The character engine answers for this conversation: talk there instead of the short answers here.
    var linked by remember(session, character) { mutableStateOf(false) }
    var asking by remember { mutableStateOf<Job?>(null) }
    var turn by remember { mutableIntStateOf(0) }
    /** The answer she is saying sentence by sentence while the rest may still be written. */
    var telling by remember { mutableStateOf<Telling?>(null) }
    /** True while telling is waiting for its first sentence caption to appear. */
    var tellingWaiting by remember { mutableStateOf(false) }
    /** The word that fills the wait is heard until then. */
    var filledUntil by remember { mutableLongStateOf(0L) }
    var saidSeq by remember { mutableIntStateOf(0) }
    var saidEvent by remember { mutableStateOf<Pair<Int, Boolean>?>(null) }
    fun emitSaid(clear: Boolean) { saidEvent = (++saidSeq) to clear }

    fun stop(keepListening: Boolean = false) {
        telling?.rest?.close()
        telling = null
        tellingWaiting = false
        reaction?.cancel()
        audio?.cancel()
        asking?.cancel()
        asking = null
        if (!keepListening) {
            cue = Cue()
            emitSaid(clear = true)
        }
        spoken = null
    }

    fun sync(task: suspend () -> HomeResult) {
        scope.launch {
            try {
                result = task()
                ready = true
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                status = "部屋の保存データを確認できません。"
            }
        }
    }
    fun update(edit: (CompanionHome) -> CompanionHome) {
        if (ready) sync { store.update(edit) }
    }

    val speakingPage = page != null && page in speakingPages
    var playback by remember { mutableStateOf<Job?>(null) }
    suspend fun play(text: String, sound: ByteArray) = coroutineScope {
        if (!voice) return@coroutineScope
        // Muting ends only the current clip. The stream must continue delivering captions.
        val playing = launch {
            if (speakingPage) {
                val clip = text to sound
                spoken = clip
                try { delay(wavMillis(sound)) } finally { if (spoken === clip) spoken = null }
            } else playVoiceSample(sound, AUDIO_KEY)
        }
        playback = playing
        try { playing.join() } finally { if (playback === playing) playback = null }
    }
    suspend fun voiceOf(text: String): ByteArray {
        val reply = client.send("POST", "/api/mobile-voice/speech",
            JSONObject().put("text", text).put("character_name", slug)).obj()
        return Speech.decode(reply.requiredStr("audio_base64"))
    }
    val speaksAnswers = voice && online && slug != null

    /** Says the sentences of an answer as they come. The next voice is made while one plays. */
    fun tell(sentences: List<String>, last: Boolean) {
        val now = telling ?: run {
            if (!active || sentences.isEmpty()) return
            val keepListening = cue.gesture == "listen" && cue.text.isEmpty()
            stop(keepListening = keepListening)
            Telling().also { next ->
                telling = next
                tellingWaiting = true
                val job = scope.launch {
                    // When her voice is not ready, this answer goes on in words alone.
                    var silent = false
                    try {
                        runTelling(
                            rest = next.rest,
                            firstSentence = sentences.first(),
                            speaksAnswers = speaksAnswers,
                            filledUntil = filledUntil,
                            synthesize = { text ->
                                if (!voice || silent) null else try {
                                    withTimeoutOrNull(20_000) { voiceOf(text) }.also { silent = it == null }
                                } catch (e: Exception) {
                                    if (e is CancellationException) throw e
                                    status = "読み上げを利用できません。"
                                    null
                                }
                            },
                            play = ::play,
                            onCue = {
                                cue = it
                                if (it.text.isNotBlank()) tellingWaiting = false
                            },
                            onSaid = ::emitSaid,
                        )
                    } finally {
                        tellingWaiting = false
                    }
                }
                audio = job
            }
        }
        sentences.drop(now.said).forEach { now.rest.trySend(it) }
        now.said = maxOf(now.said, sentences.size)
        if (last) { now.rest.close(); telling = null }
    }

    fun respond(next: Cue) {
        if (!active) return
        if (next.gesture == "invite") invited = true
        stop()
        val voiced = voice && online && slug != null && next.text.isNotBlank()
        cue = next.copy(voiced = voiced)
        val job = scope.launch {
            if (voiced) {
                try {
                    play(next.text, voiceOf(next.text))
                } catch (e: Exception) {
                    if (e is CancellationException) throw e
                    status = "読み上げを利用できません。"
                } finally {
                    emitSaid(clear = false)
                }
            }
        }
        audio = job
        reaction = scope.launch {
            delay(if (next.gesture == "invite") 6200L else (1100L + next.text.length * 85).coerceIn(3200L, 120000L))
            job.join()
            cue = Cue()
        }
    }

    fun send(phrase: String? = null) {
        val text = (phrase ?: draft).trim()
        if ((text.isEmpty() && files.isEmpty()) || uploading.busy ||
            (phrase == null && microphoneOn) || asking != null || expecting != null) return
        // The keyboard would come back after the next menu while the field keeps the focus.
        focus.clearFocus()
        if (talking != null && chat != null) {
            if (talking.busy || talking.state.awaiting || !chat.outbox.ready.value || talking.thread.ownerId.isBlank()) {
                if (phrase != null) microphoneOn = false
                status = "まだ送れません。少し待ってからもう一度送ってください。"
                return
            }
            val pendingBefore = chat.outbox.pending.value
            if (direct) {
                // The direct draft is also the recovery copy if delivery fails.
                if (phrase != null) editText(text)
                chat.send(r18 = r18.enabled)
            } else chat.send(text, fromRoom = true, r18 = r18.enabled, roomFiles = roomFiles)
            val sent = if (direct) chat.room.value?.state?.awaiting == true
                else chat.outbox.pending.value !== pendingBefore
            if (!sent || chat.room.value?.error != null) {
                if (phrase != null) {
                    microphoneOn = false
                    if (!direct) roomText = phrase
                }
                if (!sent && chat.room.value?.error == null) status = "まだ送れません。少し待ってからもう一度送ってください。"
                return
            }
            stop()
            roomText = ""
            roomFiles = emptyList()
            expecting = answers(talking.lines).map { it.id }.toSet()
            cue = Cue("", "listen")
            return
        }
        if (linked && session != null) {
            stop()
            roomText = ""
            messages.add(true to text)
            cue = Cue("", "listen")
            val job = scope.launch(start = CoroutineStart.LAZY) {
                try {
                    val answer = talk(client, session, text, r18.enabled)
                    asking = null
                    turn++
                    messages.add(false to answer)
                    tell(sentences(answer), last = true)
                } catch (e: Exception) {
                    if (e is CancellationException) throw e
                    stop()
                    if (roomText.isEmpty()) roomText = text
                    status = description(e)
                }
            }
            asking = job
            job.start()
            return
        }
        val answer = previewReply(text, result?.home?.activity ?: "write", messages.count { it.first })
        quiet = answer.text.isBlank()
        roomText = ""
        messages.add(true to text)
        if (answer.text.isNotEmpty()) messages.add(false to answer.text)
        while (messages.size > 160) messages.removeAt(0)
        respond(answer)
    }

    val microphone = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) microphoneOn = true else status = "マイクの使用が許可されていません。"
    }
    fun showImage(source: suspend () -> ImageBitmap) {
        loading?.cancel()
        loading = scope.launch {
            try { shared = source() }
            catch (e: Exception) {
                if (e is CancellationException) throw e
                status = "画像を開けません。"
            }
        }
    }
    val photo = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri: Uri? ->
        if (uri?.scheme == "content") showImage {
            withContext(Dispatchers.IO) {
                ImageDecoder.decodeBitmap(ImageDecoder.createSource(context.contentResolver, uri)) { decoder, info, _ ->
                    val longest = maxOf(info.size.width, info.size.height)
                    decoder.setTargetSampleSize(((longest+1199)/1200).coerceAtLeast(1))
                }.asImageBitmap()
            }
        }
    }

    LifecycleResumeEffect(client) {
        active = true
        onPauseOrDispose { active = false; stopMicrophone(); stop() }
    }
    LaunchedEffect(store, active, online, life, page) {
        if (!active || !life) return@LaunchedEffect
        if (!greeted && page == null) {
            greeted = true
            if (cue == Cue() && expecting == null && draft.isBlank()) respond(Cue("おかえり！", "hello"))
        }
        sync {
            val restored = if (ready) store.refresh() else store.open()
            val advanced = store.tick(System.currentTimeMillis(), false)
            advanced.copy(status = advanced.status ?: restored.status)
        }
    }
    // She acts out the answer once it is complete, wherever it was asked from.
    val awaiting = talking?.state?.awaiting == true
    val latest = talking?.let { answers(it.lines).lastOrNull() }
    LaunchedEffect(awaiting) {
        if (awaiting && expecting == null) expecting = answers(talking.lines).map { it.id }.toSet()
    }
    LaunchedEffect(expecting, awaiting, latest?.id, latest?.text) {
        val before = expecting ?: return@LaunchedEffect
        val reply = latest?.takeIf { !awaiting && it.id !in before } ?: return@LaunchedEffect
        expecting = null
        turn++
        if (reply.failed) stop()
        else tell(sentences(spoken(reply.text)), last = true)
    }
    // She starts on the first sentence while the rest is still being written.
    val written = talking?.state?.stream.orEmpty()
    LaunchedEffect(awaiting, written) {
        if (!awaiting || expecting == null || written.isBlank()) return@LaunchedEffect
        tell(finishedSentences(written), last = false)
        delay(350)
        tell(finishedSentences(written, settled = true), last = false)
    }
    val outgoing = chat?.outbox?.pending?.collectAsStateWithLifecycle()?.value.orEmpty()
    val undelivered = talking != null && outgoing.any { it.session == conversation && it.error != null }
    val directFailure = talking?.direct == true && !awaiting && talking.error != null
    LaunchedEffect(undelivered, directFailure) {
        if (undelivered || directFailure) { microphoneOn = false; expecting = null; stop() }
    }

    // Turning the mic off, leaving this screen, or starting playback cancels both
    // capture and STT. Never append a transcript to a typed message.
    val mayListen = visible && online && !hidden && panel.isEmpty() && !hasInput && !uploading.busy &&
        !undelivered && !directFailure
    LaunchedEffect(mayListen) { if (!mayListen) microphoneOn = false }
    val canCapture = active && microphoneOn && mayListen && audio == null && !pageSpeaking &&
        asking == null && expecting == null && !awaiting && talking?.busy != true
    val deliverPhrase by rememberUpdatedState<(String) -> Unit> { phrase ->
        if (active && microphoneOn && !pageSpeaking && audio == null && mayListen &&
            (chat == null || chat.room.value?.thread?.id == conversation)) send(phrase)
    }
    LaunchedEffect(canCapture, conversation, client) {
        if (!canCapture) return@LaunchedEffect
        val owner = currentCoroutineContext().job
        captureJob = owner
        try {
            // Allow the speaker and the platform's capture buffers to settle after a reply.
            delay(320)
            val caps = client.get("/api/mobile-voice/capabilities").obj()
            if (!caps.optBoolean("input_enabled")) throw DeliveryError("音声入力を利用できません。")
            val limit = caps.getInt("max_recording_seconds")
            val phrase = nextCompanionPhrase(
                capture = {
                    recording = true
                    try { Speech.record(context, limit) } finally { if (captureJob === owner) recording = false }
                },
                transcribe = { wav ->
                    val body = talking?.thread?.takeUnless { it.local }?.let(Speech::scope) ?: JSONObject()
                    client.send("POST", "/api/mobile-voice/transcriptions",
                        body.put("audio_base64", wav).put("mime_type", "audio/wav")).obj().textValue("text")
                },
            )
            ensureActive()
            deliverPhrase(phrase)
        } catch (e: Exception) {
            if (e is CancellationException && e !is TimeoutCancellationException) throw e
            if (captureJob === owner) {
                microphoneOn = false
                status = description(e)
            }
        } finally {
            if (captureJob === owner) captureJob = null
        }
    }
    val home = result?.home ?: CompanionHome()
    val paused = cue.interruptsActivity
    val isPaused by rememberUpdatedState(paused)
    var musicPlaying by remember { mutableStateOf(false) }

    // A silent invitation is allowed once per visit. Ignore it to resume without a reminder.
    val canInvite = page == null && !microphoneOn && active && ready && !invited && !quiet && !musicPlaying && panel.isEmpty() &&
        shared == null && draft.isEmpty() && cue.gesture.isEmpty() && expecting == null && home.activity != "rest"
    LaunchedEffect(canInvite) {
        if (canInvite) {
            delay(90_000)
            respond(Cue(gesture = "invite"))
        }
    }
    LaunchedEffect(active, ready, life) {
        if (!active || !ready || !life) return@LaunchedEffect
        while (isActive) {
            delay(30_000)
            val now = System.currentTimeMillis()
            sync { store.tick(now, isPaused, poll = true) }
        }
    }
    LaunchedEffect(paused, active, ready, life) {
        if (!ready || !active || !paused || !life) return@LaunchedEffect
        val now = System.currentTimeMillis()
        sync { store.tick(now, false) }
        try { awaitCancellation() } finally {
            if (scope.isActive) sync { store.tick(System.currentTimeMillis(), true) }
        }
    }
    @Composable
    fun lifeActions(hide: () -> Unit) {
        MenuAction("写真を一緒に見る", hide) { photo.launch("image/*") }
        MenuAction("作品を見る・聴く", hide, ready) { panel = "works" }
        MenuAction("ハイタッチ", hide) { respond(Cue("はいっ、ここ！", "invite")) }
        MenuAction("部屋を再同期", hide, online) { sync { if (ready) store.refresh() else store.open() } }
    }
    @Composable
    fun BoxScope.sharedImage() {
        shared?.let { image ->
            Surface(Modifier.align(Alignment.TopStart).padding(6.dp).fillMaxWidth(.36f).fillMaxHeight(.34f),
                shape = RoundedCornerShape(12.dp)) {
                Box {
                    Image(image, "一緒に見ている画像", Modifier.matchParentSize().pointerInput(image) {
                        detectTapGestures { point -> if (asking == null && expecting == null) respond(Cue("", "point", -1f + point.x / size.width * .5f, -1f + point.y / size.height)) }
                    })
                    IconButton({ shared = null }, Modifier.align(Alignment.TopEnd).semantics { contentDescription = "画像を閉じる" }) {
                        ChatGlyph("close")
                    }
                }
            }
        }
    }
    BackHandler {
        when {
            hidden -> hidden = false
            panel.isNotEmpty() -> panel = ""
            else -> close()
        }
    }
    Column(Modifier.fillMaxSize().imePadding()) {
        if (!hidden) {
            bar(page == ROOM_PAGE)
            Notice(status, { status = null }, "閉じる")
            if (talking?.direct == false) Notice(talking.draft.model?.runtimeError)
            Notice(talking?.error, { chat?.showError(null) }, "閉じる")
            if (life && result?.conflict != null) Notice("別の端末でも部屋が変わりました。", { panel = "conflict" }, "確認")
            if (undelivered) Notice("送れていないメッセージがあります。", close, "チャットで確認")
        }
        if (page != null) {
            Box(Modifier.weight(1f).fillMaxWidth()) {
                key(page) {
                    CompanionFront(client, session, character, page,
                        tabs = {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Box(Modifier.weight(1f)) {
                                    CompanionTabs(tabs, if (life) CompanionTab.Life else CompanionTab.Front) {
                                        tab = if (it == CompanionTab.Front) faceTab else it
                                        living = "home"
                                        if (framed == "room") framed = "full"
                                        wish = null
                                    }
                                }
                                Actions(if (life) "一緒に過ごす" else "対面の操作", compact = true) { dismiss ->
                                    R18MenuRow(r18.enabled) { setR18(r18.copy(enabled = it, study = false)) }
                                    if (page == ROOM_PAGE) MenuAction("部屋と過ごし方", dismiss) {
                                        tab = CompanionTab.Life
                                        panel = "room3d"
                                    }
                                    MenuAction("履歴", dismiss) { panel = "history" }
                                    if (life) lifeActions(dismiss)
                                }
                            }
                        },
                        close = close, hidden = hidden, hide = { keyboard?.hide(); hidden = true },
                        voice = voice, spoken = spoken, room = roomLook(home, life), wish = wish, cue = cue,
                        turn = turn, feeling = { linked = it != null }, speaking = {
                            pageSpeaking = it
                            if (it) captureJob?.cancel()
                        },
                        viewed = { framed = it },
                        attending = microphoneOn || draft.isNotBlank() || asking != null || expecting != null,
                        chooseModel = { chosen ->
                            if (chosen != "front") {
                                modelPage = chosen
                                modelPrefs.edit().putString("model3d", chosen).apply()
                            }
                            faceTab = if (chosen == "front") CompanionTab.Front else CompanionTab.Model3d
                            tab = faceTab
                        },
                        r18 = remember(r18) { r18.json() },
                        waiting = isFrontWaiting(asking != null, expecting != null, telling != null),
                        thinking = isFrontThinking(asking != null, expecting != null, tellingWaiting),
                        filled = { filledUntil = System.currentTimeMillis() + it },
                        saidEvent = saidEvent)
                }
                if (life && !hidden) sharedImage()
                if (!hidden && r18.enabled && page == "front3d113")
                    R18StorageButton(r18, ::setR18, Modifier.align(Alignment.CenterStart).padding(start = 8.dp))
                if (hidden) FilledTonalButton({ hidden = false },
                    Modifier.align(Alignment.TopEnd).padding(8.dp),
                    contentPadding = PaddingValues(horizontal = 10.dp)) { Text("UI表示") }
            }
        } else {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                IconButton(close, Modifier.semantics { contentDescription = "チャットに戻る" }) { ChatGlyph("back") }
                Column(Modifier.weight(1f)) {
                    Text("鳴花ヒメ", style = MaterialTheme.typography.titleMedium)
                    Text(if (talking != null || linked) "生活" else "生活・仮応答", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                TextButton({ panel = "home" }, enabled = ready) { Text("部屋") }
                if (!available) TextButton({ panel = "history" }) { Text("履歴") }
                Actions("一緒に過ごす", compact = true) { hide ->
                    if (available) MenuAction("履歴", hide) { panel = "history" }
                    lifeActions(hide)
                    R18MenuRow(r18.enabled) { setR18(r18.copy(enabled = it, study = false)) }
                }
            }
            if (available) CompanionTabs(tabs, tab) { tab = if (it == CompanionTab.Front) faceTab else it }
            CompanionBubble(cue.text)
            Box(Modifier.weight(1f).fillMaxWidth()) {
                CompanionLifeView(client, session, character, home, cue, recording || draft.isNotBlank(), shared != null, active,
                    turn, { linked = it != null },
                    Modifier.matchParentSize()) { event ->
                    when (event) {
                        is LifeEvent.Touch -> if (!recording) {
                            if (event.reply.gesture == "clap") haptic.performHapticFeedback(HapticFeedbackType.LongPress)
                            else record(event.record)
                            // While she is thinking a touch is remembered, but does not cut her off.
                            if (asking == null && expecting == null) respond(event.reply)
                        }
                        is LifeEvent.Use -> when (event.item) {
                            "frame" -> panel = "works"
                            "plant" -> panel = "home"
                            else -> update { it.advance(System.currentTimeMillis(), choose = when (event.item) {
                                "shelf" -> "read"; "sofa" -> "rest"; else -> "write"
                            }) }
                        }
                        is LifeEvent.Doing -> doing = event.label
                        LifeEvent.Failed -> status = "この端末では生活の部屋を表示できません。"
                        LifeEvent.Ready -> Unit
                    }
                }
                sharedImage()
            }
            Row(Modifier.padding(horizontal=12.dp, vertical=5.dp), verticalAlignment=Alignment.CenterVertically) {
                Note(if (asking != null || expecting != null) "考え中…" else doing.ifEmpty { activities[home.activity].orEmpty() } + "  ·  " +
                    (result?.status ?: if (ready) "プレビュー" else "部屋を読み込み中"), Modifier.weight(1f))
            }
        }
        if (!hidden && page == ROOM_PAGE) CameraRanges(life, framed) {
            framed = it
            wish = JSONObject().put("view", it)
        }
        if (!hidden && !microphoneOn && talking != null && !talking.thread.local)
            SuggestionBar(client, talking, online && asking == null && expecting == null && !awaiting) { editText(it) }
        if (!hidden && talking != null && chat != null) {
            com.aoitalk.mobile.ActionStatus(uploading)
            if (files.isNotEmpty()) HorizontalChoices {
                files.forEachIndexed { i, file ->
                    DraftAttachment(client, file, project, remove = {
                        val kept = files.filterIndexed { j, _ -> i != j }
                        if (direct) chat.compose(talking.draft.copy(files = kept)) else roomFiles = kept
                    })
                }
            }
        }
        if (!hidden) Row(Modifier.fillMaxWidth().padding(bottom=6.dp),verticalAlignment=Alignment.CenterVertically) {
            CompanionAudioButton(
                if (microphoneOn) "マイクを停止" else "音声で入力",
                if (recording) "recording" else "microphone", microphoneOn, microphoneOn || mayListen,
            ) {
                if (microphoneOn) stopMicrophone()
                else if (context.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) microphoneOn = true
                else microphone.launch(Manifest.permission.RECORD_AUDIO)
            }
            CompanionAudioButton(if (voice) "読み上げを停止" else "読み上げを再開",
                if (voice) "voice" else "muted", voice) {
                voice = !voice
                modelPrefs.edit().putBoolean("voice", voice).apply()
                if (!voice) {
                    spoken = null
                    emitSaid(clear = false)
                    playback?.cancel()
                }
            }
            var field by remember { mutableStateOf(TextFieldValue()) }
            val input = if (field.text == draft) field else TextFieldValue(draft, TextRange(draft.length))
            val readOnly = microphoneOn || (direct && awaiting)
            OutlinedTextField(rememberChatInput(input) {
                field = it
                if (it.text != draft) {
                    if (cue.gesture.isNotEmpty() && asking == null && expecting == null) stop()
                    editText(it.text)
                }
            }, Modifier.weight(1f).receiveChatImages(
                online && !readOnly && !uploading.busy && chat != null && talking != null && !talking.busy
            ) { uris ->
                if (chat != null) {
                    if (direct) chat.attach(uris)
                    else uploading.run { for (uri in uris) roomFiles += chat.uploadAttachment(uri, project) }
                }
            }, placeholder = { Text(if (recording) "録音中" else if (microphoneOn) "会話中" else if (page == ROOM_PAGE) "character-01 に話しかける" else "ヒメに話しかける",maxLines=1,overflow=TextOverflow.Ellipsis) },
                inputTransformation = if (direct) null else InputTransformation { if (length > 4000) replace(4000, length, "") },
                lineLimits = TextFieldLineLimits.SingleLine, keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
                onKeyboardAction = { send() }, readOnly = readOnly, shape = RoundedCornerShape(21.dp))
            if ((cue.gesture.isNotEmpty() && !hasInput) || musicPlaying || expecting != null || asking != null)
                IconButton({
                    if (expecting != null) { if (awaiting) chat?.stop(); expecting = null }
                    stop()
                },Modifier.semantics { contentDescription="停止" }) { ChatGlyph("stop") }
            else IconButton({ send() }, Modifier.semantics { contentDescription="送信" },
                enabled = !microphoneOn && !uploading.busy && talking?.busy != true && hasInput) { ChatGlyph("send") }
        }
    }
    val dismiss = { panel = "" }
    when (panel) {
        "home" -> Panel("部屋と過ごし方",dismiss) {
            listOf("activity" to ("過ごし方" to activities), "gift" to ("手渡す" to gifts),
                "scene" to ("場所" to scenes), "light" to ("明かり" to lights), "weather" to ("天気" to weathers)
            ).forEach { (key, group) ->
                Text(group.first,style=MaterialTheme.typography.titleSmall)
                HorizontalChoices {
                    val selected = if (key=="activity") home.activity else home.state.optString(key,group.second.keys.first())
                    group.second.forEach { (id, label) ->
                        FilterChip(selected == id, {
                            if (key=="activity") update { it.advance(System.currentTimeMillis(), choose=id) }
                            else update { it.edit(key,id) }
                            if (key=="gift" && id!="none") { dismiss(); respond(Cue("ありがと！","happy",1f,1f)) }
                        }, { Text(label) })
                    }
                }
            }
        }
        "room3d" -> Panel("部屋と過ごし方", dismiss) {
            @Composable
            fun choices(title: String, options: Map<String, String>, selected: String, choose: (String) -> Unit) {
                Text(title, style = MaterialTheme.typography.titleSmall)
                HorizontalChoices {
                    options.forEach { (id, label) -> FilterChip(selected == id, { choose(id) }, { Text(label) }) }
                }
            }
            choices("過ごし方", roomLives, living) { living = it; wish = JSONObject().put("life", it) }
            choices("明かり", lights, home.state.optString("light", "auto")) { id -> update { it.edit("light", id) } }
            choices("天気", weathers, home.state.optString("weather", "auto")) { id -> update { it.edit("weather", id) } }
        }
        "conflict" -> Ask("サーバーの部屋を使いますか？", "この端末で未同期の部屋の変更は破棄されます。", "読み込む",dismiss) {
            dismiss(); sync { store.refresh(useServer=true) }
        }
        "history" -> com.aoitalk.mobile.InPlace(if (talking == null && !linked) "この部屋の仮応答" else "この部屋の会話", dismiss, scroll = false) {
            val said = talking?.lines?.filter { it.role == "user" || it.role == "assistant" }
                ?.map { (it.role == "user") to if (it.role == "user") it.text else spoken(it.text) } ?: messages
            LazyColumn(Modifier.fillMaxWidth().heightIn(max=420.dp),reverseLayout=true) {
                items(said.asReversed()) { (user,text) ->
                    Text((if(user) "あなた" else if (page == ROOM_PAGE) "character-01" else "ヒメ") + "　" + text,Modifier.padding(horizontal=16.dp,vertical=8.dp))
                }
            }
        }
        "works" -> Panel(if (page == ROOM_PAGE) "character-01 の作品" else "ヒメの作品",dismiss) {
            val works = home.state.optJSONObject("life")?.optJSONArray("works")
            val space = (works?.length() ?: 0) < 128
            HorizontalChoices {
                for ((kind,label) in listOf("draw" to "絵を仕上げる","music" to "曲を仕上げる")) {
                    OutlinedButton({ update { it.advance(System.currentTimeMillis(),finish=kind) } },enabled=space) {Text(label)}
                }
            }
            if (!space) Note("保存できる作品数の上限に達しました。")
            repeat(works?.length() ?: 0) { i ->
                val item = works?.optJSONObject(i) ?: return@repeat
                val music = item.optString("kind") == "music"
                val seed = item.optInt("seed")
                TextButton({
                    dismiss()
                    stop()
                    if (music) audio = scope.launch {
                        musicPlaying = true
                        try { playVoiceSample(withContext(Dispatchers.Default) { companionTrack(seed) }) }
                        catch (e: Exception) {
                            if (e is CancellationException) throw e
                            status = "曲を再生できません。"
                        } finally { musicPlaying = false }
                    } else showImage { withContext(Dispatchers.Default) { companionArt(seed).asImageBitmap() } }
                }) { Text((if(music) "聴く" else "見る") + "　" + item.optString("title")) }
            }
        }
    }
}

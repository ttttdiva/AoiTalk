package com.aoitalk.mobile.chat

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.pm.PackageManager
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaDataSource
import android.media.MediaPlayer
import android.media.MediaRecorder
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.compose.LifecycleResumeEffect
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.rig.RigAudio
import kotlinx.coroutines.*
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONObject
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.Base64
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException
import kotlin.math.abs

/** PCM is kept in memory for one foreground utterance, never queued or written to disk. */
internal class VoiceGate {
    private var voiced = 0
    private var quiet = 0
    private var elapsed = 0
    fun observe(milliseconds: Int, peak: Int): Boolean? {
        val ms = milliseconds.coerceIn(0, 250)
        elapsed += ms
        if (peak >= 261) { voiced += ms; quiet = 0 } else quiet += ms
        return when {
            voiced >= 300 && quiet >= 1100 -> true
            voiced < 300 && elapsed >= 10_000 -> false
            else -> null
        }
    }
    fun heardSpeech() = voiced >= 300
}

internal fun speechParts(raw: String, limit: Int): List<String> {
    require(limit > 0)
    val text = raw.replace(Regex("\u0060\u0060\u0060[\\s\\S]*?\u0060\u0060\u0060"), " コード部分は画面を確認してください。 ")
        .replace(Regex("!?\\[([^]]*)]\\([^)]*\\)"), "$1")
        .replace(Regex("https?://\\S+|<[^>]+>|[*_\u0060~]"), "").trim()
    val result = mutableListOf<String>()
    var first = 0
    while (first < text.length) {
        val length = text.codePointCount(first, text.length).coerceAtMost(limit)
        var end = text.offsetByCodePoints(first, length)
        if (end < text.length) {
            val boundary = text.lastIndexOfAny(charArrayOf('。', '！', '？', '\n'), end - 1)
            if (boundary >= first + length / 3) end = boundary + 1
        }
        result.add(text.substring(first, end))
        first = end
    }
    return result
}

private class AudioSource(private val bytes: ByteArray) : MediaDataSource() {
    override fun getSize(): Long = bytes.size.toLong()
    override fun close() = Unit
    override fun readAt(position: Long, buffer: ByteArray, offset: Int, size: Int): Int {
        if (position < 0 || position >= bytes.size) return -1
        val start = position.toInt()
        val count = size.coerceAtMost(bytes.size - start)
        bytes.copyInto(buffer, offset, start, start + count)
        return count
    }
}

internal suspend fun playVoiceSample(bytes: ByteArray, character: String? = null) {
    Speech.sample(bytes, character)
}

internal object Speech {
    private const val RATE = 16000
    private val exclusive = Mutex()

    @SuppressLint("MissingPermission")
    suspend fun record(context: Context, maxSeconds: Int): String? = exclusive.withLock {
        com.aoitalk.mobile.tts.LocalTtsManager.stopIfActive()
        withContext(Dispatchers.IO) {
            if (context.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                throw DeliveryError("マイクの使用を許可してください。")
            }
            val channel = AudioFormat.CHANNEL_IN_MONO
            val format = AudioFormat.ENCODING_PCM_16BIT
            val frame = ShortArray(RATE / 20)
            val bufferSize = AudioRecord.getMinBufferSize(RATE, channel, format)
            if (bufferSize <= 0) throw DeliveryError("端末のマイクを利用できません。")
            val recorder = AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, RATE, channel, format,
                maxOf(bufferSize, 4 * frame.size))
            val duration = maxSeconds.coerceIn(1, 29)
            val data = ByteBuffer.allocate(RATE * 2 * duration + 44).order(ByteOrder.LITTLE_ENDIAN)
            val detector = VoiceGate()
            data.position(44)
            try {
                recorder.startRecording()
                if (recorder.recordingState != AudioRecord.RECORDSTATE_RECORDING) throw DeliveryError("録音を開始できません。")
                while (data.remaining() >= frame.size * 2) {
                    ensureActive()
                    val count = recorder.read(frame, 0, frame.size, AudioRecord.READ_BLOCKING)
                    if (count <= 0) throw DeliveryError("マイクの入力を確認してください。")
                    var peak = 0
                    for (i in 0 until count) {
                        peak = maxOf(peak, abs(frame[i].toInt()))
                        data.putShort(frame[i])
                    }
                    if (detector.observe(count * 1000 / RATE, peak) != null) break
                }
                ensureActive()
                if (!detector.heardSpeech()) return@withContext null
                val size = data.position()
                data.rewind()
                data.put("RIFF".toByteArray()).putInt(size - 8).put("WAVEfmt ".toByteArray())
                    .putInt(16).putShort(1).putShort(1).putInt(RATE).putInt(RATE * 2)
                    .putShort(2).putShort(16).put("data".toByteArray()).putInt(size - 44)
                Base64.getEncoder().encodeToString(data.array().copyOf(size))
            } finally {
                runCatching { recorder.stop() }
                recorder.release()
            }
        }
    }

    suspend fun speak(client: MobileClient, thread: Thread, text: String, limit: Int, avatar: String?) = exclusive.withLock {
        com.aoitalk.mobile.tts.LocalTtsManager.stopIfActive()
        for (part in speechParts(text, limit.coerceIn(1, 400))) {
            currentCoroutineContext().ensureActive()
            val result = client.send("POST", "/api/mobile-voice/speech",
                scope(thread).put("text", part).put("character_name", thread.character)).obj()
            withTimeout(120_000) { play(decode(result.requiredStr("audio_base64")), avatar) }
        }
    }

    fun scope(thread: Thread) = JSONObject().put("conversation_session_id", thread.id)
        .ifPresent("project_id", thread.projectId)

    suspend fun decode(audio: String): ByteArray = withContext(Dispatchers.Default) {
        if (audio.length > 12 * 1024 * 1024) throw ProtocolError()
        Base64.getDecoder().decode(audio)
    }

    suspend fun sample(bytes: ByteArray, character: String?) = exclusive.withLock {
        com.aoitalk.mobile.tts.LocalTtsManager.stopIfActive()
        withTimeout(120_000) { play(bytes, character) }
    }

    private suspend fun play(bytes: ByteArray, character: String?) = withContext(Dispatchers.Main.immediate) {
        if (bytes.isEmpty()) throw ProtocolError()
        val player = MediaPlayer()
        var meter: Long? = null
        var tracking: Job? = null
        try {
            player.setAudioAttributes(AudioAttributes.Builder().setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                .setUsage(AudioAttributes.USAGE_MEDIA).build())
            player.setDataSource(AudioSource(bytes))
            suspendCancellableCoroutine<Unit> { awaiting ->
                player.setOnCompletionListener { if (awaiting.isActive) awaiting.resume(Unit) }
                player.setOnErrorListener { _, _, _ ->
                    if (awaiting.isActive) awaiting.resumeWithException(DeliveryError("音声を再生できません。"))
                    true
                }
                player.setOnPreparedListener {
                    if (!awaiting.isActive) return@setOnPreparedListener
                    try {
                        player.start()
                        if (character != null) {
                            val owner = runCatching { RigAudio.begin(character, bytes) }.getOrNull()
                            meter = owner
                            if (owner != null) tracking = launch {
                                while (isActive) {
                                    runCatching { RigAudio.position(owner, player.currentPosition.toLong(), player.isPlaying) }
                                    delay(40)
                                }
                            }
                        }
                    } catch (e: Exception) {
                        if (awaiting.isActive) awaiting.resumeWithException(e)
                    }
                }
                player.prepareAsync()
            }
        } finally {
            tracking?.cancel()
            meter?.let { runCatching { RigAudio.end(it) } }
            player.setOnCompletionListener(null)
            player.setOnErrorListener(null)
            player.setOnPreparedListener(null)
            player.release()
        }
    }
}

@Composable
internal fun VoicePanel(
    client: MobileClient, room: Room, allowInput: Boolean, onText: (String) -> Unit, report: (String?) -> Unit,
    avatar: String?, onState: (String) -> Unit, close: () -> Unit,
) {
    if (room.thread.local || room.loading) return
    val context = LocalContext.current
    val key = room.thread.id
    val send by rememberUpdatedState(onText)
    val activeAvatar by rememberUpdatedState(avatar)
    val enabled by rememberUpdatedState(allowInput && !room.state.awaiting && 
        room.draft.editId == null && room.draft.files.isEmpty())
    var visible by remember(key) { mutableStateOf(true) }
    var ready by remember(key) { mutableStateOf(false) }
    var mode by remember(key) { mutableStateOf("off") }
    var caps by remember(key) { mutableStateOf<JSONObject?>(null) }
    var text by remember(key) { mutableStateOf("") }
    var speaking by remember(key) { mutableStateOf(false) }
    var microphone by remember(key) { mutableStateOf(false) }
    var paused by remember(key) { mutableStateOf(false) }
    val answer = room.lines.lastOrNull { it.role == "assistant" && it.text.isNotBlank() }
    var last by remember(key) { mutableStateOf(answer?.id.orEmpty()) }
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted && visible && !paused && enabled) microphone = true
        else if (!granted) report("マイクの使用を許可してください。文字入力は引き続き使えます。")
    }
    fun end() { visible = false; microphone = false; speaking = false; mode = "off"; text = ""; close() }
    LifecycleResumeEffect(key) {
        paused = false
        onPauseOrDispose { paused = true; end() }
    }
    DisposableEffect(key, mode, visible) {
        onState(if (visible) mode else "idle")
        onDispose { onState("idle") }
    }
    if (!visible) return
    LaunchedEffect(key, visible) {
        ready = false
        try {
            val data = client.get("/api/mobile-voice/capabilities").obj()
            if (data.opt("input_enabled") !is Boolean || data.opt("output_enabled") !is Boolean ||
                data.optInt("max_recording_seconds") <= 0 || data.optInt("max_speech_chars") <= 0) throw ProtocolError()
            caps = data
            ready = true
        } catch (e: Exception) {
            if (e is CancellationException) throw e
            end(); report(description(e))
        }
    }
    LaunchedEffect(microphone, ready, room.state.awaiting, answer?.id, speaking, allowInput, paused) {
        val data = caps ?: return@LaunchedEffect
        if (!ready || paused) return@LaunchedEffect
        if (room.state.awaiting || !allowInput) { text = "応答待ち"; return@LaunchedEffect }
        try {
            if (answer != null && answer.id != last) {
                last = answer.id
                if (speaking) {
                    mode = "speaking"
                    text = "読み上げ中"
                    val speaker = room.avatarSlug()
                    if (!answer.failed && speaker != null) {
                        Speech.speak(client, room.thread.copy(character = speaker), answer.text,
                            data.getInt("max_speech_chars"), activeAvatar)
                    }
                }
                mode = "idle"
            }
            if (!microphone) { text = "マイク停止中"; return@LaunchedEffect }
            if (!enabled) { microphone = false; return@LaunchedEffect }
            while (isActive && enabled && microphone) {
                text = "聴き取り中"
                mode = "listening"
                val audio = Speech.record(context, data.getInt("max_recording_seconds")) ?: continue
                if (!enabled) break
                text = "音声を文字に変換中"
                mode = "transcribing"
                val response = client.send("POST", "/api/mobile-voice/transcriptions",
                    Speech.scope(room.thread).put("audio_base64", audio).put("mime_type", "audio/wav")).obj()
                val phrase = response.textValue("text").trim()
                ensureActive()
                if (phrase.isEmpty()) continue
                if (phrase.length > 4000) throw DeliveryError("発話が長すぎます。短く区切ってください。")
                if (enabled) {
                    send(phrase)
                    text = "応答待ち"
                    mode = "waiting"
                }
                break
            }
        } catch (e: Exception) {
            if (e is CancellationException && e !is TimeoutCancellationException) throw e
            microphone = false
            speaking = false
            report(description(e))
        }
    }
    LaunchedEffect(mode) {
        if (mode == "waiting") {
            delay(120_000)
            microphone = false
            report("応答を確認できないためマイクを停止しました。")
        }
    }
    HorizontalChoices {
        Note(text.ifBlank { "音声機能を確認中" })
        if (caps?.opt("input_enabled") == true) FilterChip(microphone, {
            if (microphone) microphone = false else permission.launch(Manifest.permission.RECORD_AUDIO)
        }, label = { Text(if (microphone) "マイクを切る" else "発話を送信") }, enabled = microphone || enabled)
        if (caps?.opt("output_enabled") == true) FilterChip(speaking,
            { speaking = !speaking }, label = { Text("読み上げ") })
        TextButton({ end() }) { Text("音声を終了") }
    }
}

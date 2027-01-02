package com.aoitalk.mobile.chat

import android.Manifest
import android.content.pm.PackageManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import com.aoitalk.mobile.MobileClient
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import org.json.JSONObject

/** Preview and a microphone check share the conversation audio path. No sample is saved or uploaded. */
@Composable
internal fun RigVoice(
    client: MobileClient, character: String, slug: String, online: Boolean, play: (Boolean) -> Unit,
) {
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    var busy by remember { mutableStateOf<String?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var active by remember { mutableStateOf(false) }
    var current by remember { mutableStateOf<Job?>(null) }
    var recording by remember { mutableStateOf<ByteArray?>(null) }
    var requested by remember { mutableStateOf(false) }
    val latest by rememberUpdatedState(play)

    fun run(label: String, work: suspend () -> Unit) {
        if (!active || busy != null) return
        busy = label
        error = null
        current = scope.launch {
            try { work() }
            catch (e: Exception) {
                if (e is CancellationException && e !is TimeoutCancellationException) throw e
                error = if (e is TimeoutCancellationException) "音声の処理がタイムアウトしました。" else description(e)
            } finally {
                latest(false)
                busy = null
            }
        }
    }
    fun sample(bytes: ByteArray) = run("再生中") {
        latest(true)
        playVoiceSample(bytes, character)
    }
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
        if (it) requested = true else error = "マイクの使用が許可されていません。"
    }
    LifecycleResumeEffect(character) {
        active = true
        onPauseOrDispose {
            active = false
            current?.cancel()
            latest(false)
            recording = null
            requested = false
        }
    }
    LaunchedEffect(requested, active) {
        if (!requested || !active) return@LaunchedEffect
        requested = false
        run("録音中") {
            recording = null
            val audio = Speech.record(context, 10) ?: throw DeliveryError("音声を検出できませんでした。")
            val bytes = Speech.decode(audio)
            if (active) recording = bytes
        }
    }
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        if (busy != null) Row {
            TextButton({ current?.cancel() }) { Text(busy.orEmpty() + " · 停止") }
        } else {
            HorizontalChoices {
                OutlinedButton({
                    run("試聴を準備中") {
                        val capability = client.get("/api/mobile-voice/capabilities").obj()
                        if (capability.opt("output_enabled") != true) throw DeliveryError("この環境では音声出力を利用できません。")
                        val reply = client.send("POST", "/api/mobile-voice/speech", JSONObject()
                            .put("character_name", slug).put("text", "こんにちは。今日はどんなお話をしましょうか。")).obj()
                        val bytes = Speech.decode(reply.requiredStr("audio_base64"))
                        kotlin.coroutines.coroutineContext.ensureActive()
                        if (!active) return@run
                        busy = "再生中"
                        latest(true)
                        playVoiceSample(bytes, character)
                    }
                }, enabled = online && active) { Text("声と口パクを確認") }
                TextButton({
                    if (context.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED)
                        requested = true else permission.launch(Manifest.permission.RECORD_AUDIO)
                }, enabled = active) { Text("録音テスト（最大10秒）") }
                recording?.let { bytes ->
                    TextButton({ sample(bytes) }, enabled = active) { Text("録音を再生") }
                    TextButton({ recording = null }) { Text("録音を消去") }
                }
            }
        }
        Notice(error, { error = null }, "閉じる")
    }
}

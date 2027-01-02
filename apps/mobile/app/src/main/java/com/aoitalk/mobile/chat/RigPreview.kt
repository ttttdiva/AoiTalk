package com.aoitalk.mobile.chat

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.RequestError
import com.aoitalk.mobile.rig.RigCanvas
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

internal fun rigProblem(error: Exception): String = when ((error as? RequestError)?.status) {
    404 -> "該当するキャラクターかモデルが見つかりません。保存済みの ZIP があれば再度取り込んでください。"
    409 -> "使用版または設定が更新されました。再読み込みして確認してください。"
    422 -> "形式と設定値を確認してください。"
    429 -> "登録数の上限または制作の混雑により受付できません。"
    else -> description(error)
}

private val expressionLabels = mapOf("neutral" to "ふつう", "happy" to "にっこり", "worried" to "困り顔",
    "shy" to "照れ笑い", "surprised" to "驚き")

@Composable
internal fun RigPreview(
    client: MobileClient, character: String, slug: String, build: RigCandidate, online: Boolean,
    active: Boolean, canChange: Boolean, editing: (Boolean) -> Unit, writing: (Boolean) -> Unit,
    activate: () -> Unit,
) {
    val store = LocalAppearance.current
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val motion = motionAllowed()
    var foreground by remember { mutableStateOf(false) }
    var paused by remember { mutableStateOf(false) }
    var speaking by remember { mutableStateOf(false) }
    var face by remember { mutableStateOf(false) }
    var expression by remember { mutableStateOf("neutral") }
    var load by remember { mutableStateOf("loading") }
    var caps by remember { mutableStateOf(build.capabilities) }
    var schema by remember { mutableStateOf<PlaybackSchema?>(null) }
    var current by remember { mutableStateOf<Playback?>(null) }
    var values by remember { mutableStateOf<JSONObject?>(null) }
    var dirty by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf<String?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var conflict by remember { mutableStateOf(false) }
    var saving by remember { mutableStateOf(false) }
    var resetting by remember { mutableStateOf(false) }
    var refresh by remember { mutableIntStateOf(0) }
    var confirmReload by remember { mutableStateOf(false) }
    val controls = remember(schema, caps) { schema?.controls(caps).orEmpty() }

    LifecycleResumeEffect(character, build.id) {
        foreground = true
        onPauseOrDispose { foreground = false }
    }

    fun update(settings: JSONObject, changed: Boolean) {
        values = settings
        dirty = changed
        editing(changed)
    }
    fun accept(snapshot: Playback) {
        current = snapshot
        update(snapshot.effective, false)
        conflict = false
    }
    LaunchedEffect(refresh) {
        error = null
        message = null
        load = "loading"
        current = null
        try {
            val paths = withContext(Dispatchers.IO) {
                context.assets.open("rig/web/js/runtime/playback-settings.schema.json").bufferedReader().use {
                    PlaybackSchema(JSONObject(it.readText()))
                }
            }
            val snapshot = store.rig.playback(character, build.id)
            paths.verify(snapshot.effective)
            paths.verify(snapshot.defaults)
            schema = paths
            accept(snapshot)
        } catch (e: Exception) {
            if (e is CancellationException) throw e
            error = rigProblem(e)
        }
    }
    fun save(reset: Boolean) {
        val base = current ?: return
        val draft = values ?: return
        val paths = schema ?: return
        if (saving || conflict || !online || !base.editable || base.offline) return
        saving = true
        writing(true)
        error = null
        message = null
        scope.launch {
            try {
                val patch = if (reset) null else paths.patch(base.effective, draft, controls)
                val data = store.rig.save(base, patch)
                paths.verify(data.effective)
                accept(data)
                store.changed()
                message = if (reset) "モデルの既定値に戻しました。" else "会話の再生設定を保存しました。"
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                conflict = e is RequestError && e.status == 409
                error = rigProblem(e)
            } finally {
                saving = false
                writing(false)
            }
        }
    }

    Heading(build.title + if (active) " · 使用中" else " · プレビュー")
    if (foreground && current != null) {
        key(refresh) {
            RigCanvas(
                client, character, build.id, Modifier.fillMaxWidth().height(250.dp),
                state = if (speaking) "speaking" else "idle", expression = expression,
                view = if (face) "face" else "full", paused = paused || !motion,
                settings = values?.takeIf { current?.editable == true }, playbackManifest = current?.manifest,
                onLoad = { load = it },
                onCapabilities = { if (it.toString() != caps.toString()) caps = it },
            )
        }
    }
    if (load == "loading" && error == null) LinearProgressIndicator(Modifier.fillMaxWidth())
    if (load != "ready" && load != "loading") {
        Notice("このモデルを再生できません。パッケージと保存状態を確認してください。",
            { if (dirty) confirmReload = true else refresh++ }, "再読込")
    }
    if (!active) Button(activate, enabled = canChange && online && current?.offline == false &&
        load == "ready" && !dirty && !saving) {
        Text("確認して使用")
    }
    HorizontalChoices {
        TextButton({ paused = !paused }, enabled = motion && load == "ready") {
            Text(if (paused) "動きを再開" else "動きを停止")
        }
        if ("face" in caps.strings("views")) TextButton({ face = !face }) {
            Text(if (face) "全身を表示" else "顔を拡大")
        }
        caps.strings("expressions").forEach { id ->
            FilterChip(expression == id, { expression = id }, label = { Text(expressionLabels[id] ?: id.take(40)) })
        }
    }
    RigVoice(client, character, slug, online) { playing ->
        speaking = playing
        if (playing && motion) paused = false
    }
    HorizontalDivider()
    Heading("会話中の動き")
    Notice(error, { if (dirty) confirmReload = true else refresh++ }, "再読込")
    Notice(message, error = false)
    val base = current
    val draft = values
    if (base != null && draft != null) {
        if (!base.editable) Note("動きは固定")
        else {
            val editable = online && !base.offline && !saving && !conflict && canChange && load == "ready"
            if (base.offline) Notice("オフライン・端末保存分",
                { refresh++ }, "再取得", false)
            PlaybackEditor(controls, draft, editable) { field, value ->
                val paths = schema ?: return@PlaybackEditor
                try {
                    val next = paths.update(draft, field, value)
                    val edits = paths.patch(base.effective, next, controls)
                    update(next, edits.length() > 1)
                    message = null
                    error = null
                } catch (e: Exception) { error = rigProblem(e) }
            }
            if (controls.isNotEmpty()) {
                if (dirty) Note("プレビュー・未保存")
                HorizontalChoices {
                    Button({ save(false) }, enabled = editable && dirty) { Text("変更を保存") }
                    TextButton({ update(base.effective, false) }, enabled = dirty && !saving) { Text("変更を破棄") }
                    TextButton({ resetting = true }, enabled = editable) { Text("既定値に戻す") }
                }
            }
        }
    }
    if (resetting) Ask("再生設定をリセットしますか？", "この版に保存した変更を取り消し、モデルの既定値に戻します。",
        "既定値に戻す", { resetting = false }) { save(true) }
    if (confirmReload) Ask("未保存の変更を破棄しますか？", "最新の再生設定を取得します。",
        "再読み込み", { confirmReload = false }) { refresh++ }
}

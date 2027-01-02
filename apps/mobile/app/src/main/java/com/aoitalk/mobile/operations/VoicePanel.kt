package com.aoitalk.mobile.operations

import android.content.ContentResolver
import android.net.Uri
import android.provider.OpenableColumns
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import com.aoitalk.mobile.chat.playVoiceSample
import kotlinx.coroutines.*
import org.json.JSONArray
import org.json.JSONObject
import java.util.Locale
import java.util.UUID

private data class ReferencePick(val uri: Uri, val name: String)

private suspend fun readReference(resolver: ContentResolver, uri: Uri): ReferencePick = withContext(Dispatchers.IO) {
    if (uri.scheme != ContentResolver.SCHEME_CONTENT) throw RequestError(422)
    val columns = arrayOf(OpenableColumns.DISPLAY_NAME)
    val name = resolver.query(uri, columns, null, null, null)?.use { cursor ->
        if (!cursor.moveToFirst()) throw RequestError(422)
        cursor.getString(0)?.substringAfterLast('/')?.substringAfterLast('\\')
    }?.takeIf { it.endsWith(".wav", true) } ?: throw RequestError(422)
    val header = ByteArray(12)
    resolver.openInputStream(uri)?.use { java.io.DataInputStream(it).readFully(header) } ?: throw RequestError(422)
    if (String(header, 0, 4, Charsets.US_ASCII) != "RIFF" ||
        String(header, 8, 4, Charsets.US_ASCII) != "WAVE") throw RequestError(422)
    ReferencePick(uri, name)
}

private suspend fun previewBytes(
    client: MobileClient, session: VoiceSession, payload: JSONObject,
): ByteArray {
    try {
        return client.postMediaBytes(session.base + "/preview", payload, 64 * 1024 * 1024)
    } catch (failure: Exception) {
        // The server additionally verifies both the principal and the character.
        // When the transport is interrupted, never retry synthesis or cancel another request.
        if (failure is CancellationException || failure is java.io.IOException) withContext(NonCancellable) {
            withTimeoutOrNull(5000) {
                if (client.scope == session.scope && client.userId == session.actor && client.online.value) {
                    runCatching {
                        client.send("POST", session.base + "/cancel/" + segment(payload.getString("request_id")))
                    }
                }
            }
        }
        throw failure
    }
}

private fun seconds(time: Double) = String.format(Locale.JAPAN, "%.1f秒", time)

@Composable
internal fun VoicePanel(client: MobileClient, id: String, close: () -> Unit) {
    val online by client.online.collectAsStateWithLifecycle()
    val permission by client.permissionRevision.collectAsStateWithLifecycle()
    val session = remember(client, id, permission) { VoiceSession(client, id) }
    BackHandler { close() }
    Column(Modifier.fillMaxSize()) {
        PageTitle("Drama3 音声設定", close)
        if (!online) Notice("音声の設定や試聴にはサーバーとの接続が必要です。")
        else key(session) {
            Load(session, fetch = { session.verify() }) { character ->
                VoiceEditor(client, session, character)
            }
        }
    }
}

@Composable
private fun VoiceEditor(client: MobileClient, session: VoiceSession, initial: JSONObject) {
    val action = rememberAction(session)
    val owner = LocalLifecycleOwner.current
    val scope = rememberCoroutineScope()
    val resolver = LocalContext.current.contentResolver
    var current by remember { mutableStateOf(initial) }
    var draft by remember { mutableStateOf(VoiceDraft.read(initial)) }
    var advanced by remember { mutableStateOf(false) }
    var prompt by remember { mutableStateOf("こんにちは。今日はどんな一日でしたか？") }
    var active by remember { mutableStateOf<Job?>(null) }
    var playing by remember { mutableStateOf<String?>(null) }
    var picked by remember { mutableStateOf<ReferencePick?>(null) }
    var transcript by remember { mutableStateOf("") }
    var consent by remember { mutableStateOf(false) }
    var removing by remember { mutableStateOf<VoiceReference?>(null) }
    var enable by remember { mutableStateOf(false) }
    var notice by remember { mutableStateOf<String?>(null) }
    val selected = current.opt("voice_engine") == DRAMA
    val error = draft.error()
    val idle = !action.busy && active == null
    fun stop() { active?.cancel() }
    DisposableEffect(owner) {
        val listener = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_STOP) stop()
        }
        owner.lifecycle.addObserver(listener)
        onDispose { owner.lifecycle.removeObserver(listener); stop() }
    }

    fun play(label: String, load: suspend () -> ByteArray) {
        if (active != null || action.busy) return
        notice = null
        val job = scope.launch(start = CoroutineStart.LAZY) {
            try {
                session.verify()
                val bytes = load()
                ensureActive()
                playVoiceSample(bytes, session.id)
            } catch (cancel: CancellationException) {
                throw cancel
            } catch (failure: Exception) {
                notice = if (failure is RequestError && failure.status == 503)
                    "音声サービスが準備できていません。"
                    else failureMessage(failure)
            } finally {
                active = null
                playing = null
            }
        }
        active = job
        playing = label
        job.start()
    }

    fun save() {
        action.run {
            notice = null
            val updated = session.save(current, draft)
            current = updated
            draft = VoiceDraft.read(updated)
            action.refresh("音声設定を保存しました。")
        }
    }
    fun clearPick() {
        picked = null
        transcript = ""
        consent = false
    }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null && idle) action.run {
            clearPick()
            notice = null
            picked = readReference(resolver, uri)
        }
    }
    fun changeReferences(work: suspend () -> String) {
        if (!idle) return
        action.run {
            notice = null
            session.verify()
            try {
                notice = work()
            } finally {
                // Refresh even after an ambiguous network outcome. No automatic replay.
                action.revision++
            }
        }
    }

    Column(Modifier.fillMaxSize()) {
        if (active != null) {
            ToolRow(playing ?: "試聴", "停止") { stop() }
            LinearProgressIndicator(Modifier.fillMaxWidth())
        }
        ActionStatus(action)
        Notice(notice)
        Sheet {
            Section(current.required("name"))
            if (selected) Text("Drama3 を使用中")
            Choices {
                voiceModels.forEach { (model, label) ->
                    FilterChip(draft.model == model, { draft = draft.copy(model = model) }, { Text(label) }, enabled = idle)
                }
            }
            ToggleLine("サーバーの固定音声を使う", draft.fixed, idle) { draft = draft.copy(fixed = it) }
            if (draft.fixed) {
                TextFieldLine("サーバーの絶対パス（.voice.gguf）", draft.file, { draft = draft.copy(file = it) }, 2, idle)
            }
            TextFieldLine(if (draft.model == DRAMA_V2) "感情タグ（英語・任意）" else "感情タグ（日本語・任意）",
                draft.emotion, { draft = draft.copy(emotion = it) }, enabled = idle)
            TextButton({ advanced = !advanced }) { Text(if (advanced) "生成条件を閉じる" else "生成条件を調整") }
            if (advanced) {
                TextFieldLine("シード", draft.seed, { draft = draft.copy(seed = it) }, enabled = idle)
                TextFieldLine("Temperature", draft.temperature, { draft = draft.copy(temperature = it) }, enabled = idle)
                TextFieldLine("Top K", draft.topK, { draft = draft.copy(topK = it) }, enabled = idle)
                TextFieldLine("Top P", draft.topP, { draft = draft.copy(topP = it) }, enabled = idle)
            }
            Notice(error)
            Choices {
                Button({ if (selected) save() else enable = true }, enabled = idle && error == null) {
                    Text(if (selected) "設定を保存" else "Drama3 に切り替えて保存")
                }
                OutlinedButton({ draft = VoiceDraft.read(current) }, enabled = idle) { Text("元に戻す") }
            }
            Load(session, action.revision, fetch = { session.references() }) { list ->
                Section("試聴")
                TextFieldLine("読み上げる文章", prompt, { prompt = it }, 2, idle)
                OutlinedButton({
                    val payload = draft.preview(prompt, UUID.randomUUID().toString(), list)
                    play("試聴を生成・再生中") { previewBytes(client, session, payload) }
                }, enabled = idle && error == null && prompt.isNotBlank() && prompt.length <= 20000) { Text("保存せずに試聴") }
                Section("参照音声  " + list.rows.size + " / 32")
                Text(seconds(list.seconds) + " / " + seconds(list.maximum))
                list.rows.forEachIndexed { index, asset ->
                    HorizontalDivider()
                    Text((index + 1).toString() + "　" + asset.name + "　" + seconds(asset.seconds),
                        style = MaterialTheme.typography.titleSmall)
                    Text(asset.transcript)
                    Choices {
                        TextButton({ play(asset.name) {
                            client.mediaBytes(session.base + "/" + segment(asset.id) + "/content", 64 * 1024 * 1024)
                        } }, enabled = idle) { Text("再生") }
                        listOf(-1, 1).forEach { offset ->
                            TextButton({
                                changeReferences {
                                    val order = list.reordered(index, offset)
                                    val reply = client.send("PATCH", session.base + "/order",
                                        JSONObject().put("asset_ids", JSONArray(order))).obj()
                                    if (!reply.flag("success") ||
                                        reply.rows("assets").map { it.required("id") } != order) throw ProtocolError()
                                    "順序を変更しました。"
                                }
                            }, enabled = idle && index + offset in list.rows.indices) {
                                Text(if (offset == -1) "上へ" else "下へ")
                            }
                        }
                        TextButton({ removing = asset }, enabled = idle) { Text("削除") }
                    }
                }
                if (list.canAdd) {
                    OutlinedButton({ picker.launch(arrayOf("audio/wav", "audio/x-wav", "audio/wave")) },
                        enabled = idle) { Text("WAV を選択") }
                    picked?.let { file ->
                        Text(file.name)
                        TextFieldLine("正確な文字起こし", transcript, { transcript = it }, 3, idle)
                        ToggleLine("自分の声、または話者本人の事前同意を得た録音です", consent, idle) { consent = it }
                        Choices {
                            Button({
                                val fields = voiceUploadFields(file.name, transcript, consent)
                                changeReferences {
                                    val reply = client.upload(session.base, file.uri, "file", fields).obj()
                                    if (!reply.flag("success") ||
                                        reply.getJSONObject("asset").required("transcript") != fields["transcript"])
                                        throw ProtocolError()
                                    clearPick()
                                    "参照音声を追加しました。"
                                }
                            }, enabled = idle && consent && transcript.isNotBlank()) { Text(current.required("name") + " に登録") }
                            TextButton({ clearPick() }, enabled = idle) { Text("選択解除") }
                        }
                    }
                }
                else Text("登録上限に達しました。")
            }
            Section("Drama3 の接続")
            OutlinedButton({
                action.run {
                    notice = null
                    session.verify()
                    val health = client.get("/api/tts/drama3/health").obj()
                    if (health.opt("healthy") == false || health.label("status") in setOf("failed", "error", "unavailable"))
                        throw RequestError(503)
                    val offered = client.get("/api/tts/drama3/models").rows("data").map { it.required("id") }
                    val available = voiceModels.filter { it.first in offered }.joinToString("、") { it.second }
                    notice = if (available.isBlank()) "対応モデルが見つかりません。"
                        else "利用できるモデル　" + available
                }
            }, enabled = idle) { Text("接続とモデルを確認") }
            Text("Built with Fish Audio", style = MaterialTheme.typography.bodySmall)
        }
    }
    if (enable) Confirm("読み上げ方式を切り替えますか？",
        current.required("name") + " の音声を Drama3 に変更します。", "切り替える", { enable = false }) { save() }
    removing?.let { asset ->
        Confirm("参照音声を削除", current.required("name") + " から「" + asset.name + "」を削除します。",
            "削除", { removing = null }) {
            changeReferences {
                val result = client.send("DELETE", session.base + "/" + segment(asset.id)).obj()
                if (!result.flag("success") || result.getJSONObject("asset").required("id") != asset.id) throw ProtocolError()
                "参照音声を削除しました。"
            }
        }
    }
}

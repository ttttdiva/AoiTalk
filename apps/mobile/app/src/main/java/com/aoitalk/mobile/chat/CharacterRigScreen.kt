package com.aoitalk.mobile.chat

import com.aoitalk.mobile.Reveal
import android.content.Intent
import android.net.Uri
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.RequestError
import com.aoitalk.mobile.segment
import com.aoitalk.mobile.stringOrNull
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import org.json.JSONObject

private data class ConfirmRig(val label: String, val detail: String, val submit: () -> Unit)

@Composable
fun CharacterRigScreen(client: MobileClient, characterId: String, slug: String, onBack: () -> Unit) {
    key(client, characterId, slug) { CharacterRig(client, characterId, slug, onBack) }
}

@Composable
private fun CharacterRig(client: MobileClient, character: String, slug: String, onBack: () -> Unit) {
    val preferences = LocalAppearance.current
    if (preferences.client !== client) return
    val settings by preferences.state.collectAsStateWithLifecycle()
    val grant by client.permissionRevision.collectAsStateWithLifecycle()
    val online by client.online.collectAsStateWithLifecycle()
    val root = rigPath(character)
    val api = preferences.rig
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    val scroll = rememberScrollState()
    var visible by remember { mutableStateOf(false) }
    var granted by remember { mutableLongStateOf(grant) }
    var data by remember { mutableStateOf<RigCatalog?>(null) }
    var production by remember { mutableStateOf<JSONObject?>(null) }
    var preview by remember { mutableStateOf<String?>(null) }
    var previous by remember { mutableStateOf<String?>(null) }
    var expanded by remember { mutableStateOf(false) }
    var changing by remember { mutableStateOf(false) }
    var uploadPercent by remember { mutableStateOf<Int?>(null) }
    var saveBusy by remember { mutableStateOf(false) }
    var dirty by remember { mutableStateOf(false) }
    var problem by remember { mutableStateOf<String?>(null) }
    var notice by remember { mutableStateOf<String?>(null) }
    var confirmation by remember { mutableStateOf<ConfirmRig?>(null) }
    var revision by remember { mutableIntStateOf(0) }
    var limit by remember { mutableIntStateOf(8) }
    val busy = changing || saveBusy
    val current = data?.takeIf { grant == granted }
    val target = current?.candidate(preview ?: current.active)
    val waiting = current?.builds?.any { it.running } == true
    val editable = online && !busy && current != null && !current.offline && !dirty
    fun guard(action: () -> Unit) {
        if (busy) return
        if (!dirty) action()
        else confirmation = ConfirmRig("変更を破棄", "会話中の動きに未保存の変更があります。") { dirty = false; action() }
    }
    fun operation(work: suspend () -> Unit) {
        if (changing || saveBusy) return
        changing = true
        problem = null
        notice = null
        scope.launch(com.aoitalk.mobile.UploadProgress { uploadPercent = it }) {
            try { work() }
            catch (e: Exception) {
                if (e is CancellationException) throw e
                if (e is RequestError && e.status in setOf(401, 403, 404)) data = null
                problem = rigProblem(e)
            } finally { changing = false }
        }
    }
    suspend fun catalog() {
        val mark = client.permissionRevision.value
        val next = api.catalog(character)
        if (mark != client.permissionRevision.value) throw RequestError(403)
        previous = previous?.takeIf { next.candidate(it)?.playable == true && it != next.active }
        preview = preview?.takeIf { next.candidate(it)?.playable == true }
        granted = mark
        data = next
    }
    fun reload() = operation {
        catalog()
        revision++
        if (online) production = try { client.get("/api/rig-production/settings").obj() }
            catch (e: Exception) { if (e is CancellationException) throw e else null }
    }
    fun switch(selected: String?) {
        val old = current ?: return
        if (!editable) return
        operation {
            val next = api.activate(old, selected)
            previous = old.active
            preview = null
            data = next
            preferences.changed()
            revision++
            notice = if (selected == null) "静止画に戻しました。" else "使用するモデルを変更しました。"
            scroll.scrollTo(0)
        }
    }
    fun upload(kind: String, uri: Uri) {
        if (!editable) return
        operation {
            val value = client.upload(root + "/" + kind, uri, "file").obj().checked()
            val imported = if (kind == "import") RigCandidate.read(value) else null
            catalog()
            if (imported != null) {
                preview = imported.id.takeIf { data?.candidate(it)?.playable == true }
                notice = "モデル候補を取り込みました。"
            } else notice = "制作に使用する画像を登録しました。"
            revision++
            preferences.changed()
            scroll.scrollTo(0)
        }
    }
    val packages = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) upload("import", uri)
    }
    val source = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) upload("source", uri)
    }
    fun produce(action: String, id: String? = null) {
        if (!editable) return
        operation {
            val path = if (action == "create") root + "/builds" else
                root + "/builds/" + segment(requireNotNull(id)) + "/" + action
            val body = if (action == "create" && id != null) JSONObject().put("revision", id) else null
            val result = client.send("POST", path, body).obj().checked()
            if (action == "edit") {
                val url = result.stringOrNull("web_url")?.toHttpUrlOrNull()
                if (url == null || url.username.isNotEmpty() || url.password.isNotEmpty() ||
                    (!url.isHttps && url.host != client.server.toHttpUrlOrNull()?.host)) {
                    throw DeliveryError("この端末から開ける制作画面の URL が未設定です。")
                }
                confirmation = ConfirmRig("制作画面を開く", url.host + " を端末のブラウザで開きます。") {
                    try { context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url.toString()))) }
                    catch (_: Exception) { problem = "ブラウザで制作画面を開けません。" }
                }
                return@operation
            }
            RigCandidate.read(result)
            catalog()
            notice = "制作状況を更新しました。"
        }
    }
    LifecycleResumeEffect(character) {
        visible = true
        onPauseOrDispose { visible = false }
    }
    LaunchedEffect(character) { reload() }
    LaunchedEffect(waiting, visible, online, busy, dirty) {
        if (waiting && visible && online && !busy && !dirty) {
            delay(4000)
            operation { catalog() }
        }
    }
    BackHandler { guard(onBack) }
    Column(Modifier.fillMaxSize()) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Heading("アバターと再生設定", Modifier.weight(1f))
            TextButton({ guard { reload() } }, enabled = !busy) { Text("再読込") }
            TextButton({ guard(onBack) }, enabled = !busy) { Text("閉じる") }
        }
        if (busy) com.aoitalk.mobile.TransferStatus(uploadPercent)
        Notice(if (grant != granted) "アクセス権を確認し直してください。" else problem,
            if (busy) null else ({ guard { reload() } }), "再取得")
        Notice(notice, error = false)
        Column(Modifier.fillMaxSize().verticalScroll(scroll).padding(horizontal = 16.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            settings.settings?.let { prefs ->
                PreferenceSwitch("会話にアバターを表示",
                    prefs.avatar, !settings.busy) { preferences.save(prefs.copy(avatar = it)) }
            }
            Notice(settings.error, { scope.launch { preferences.refresh() } }, "再取得")
            if (current == null) return@Column
            if (current.offline) Note("オフライン・保存済み")
            if (target?.playable == true) {
                key(target.id, revision, granted) {
                    RigPreview(client, character, slug, target, online, target.id == current.active,
                        !changing && !current.offline, { dirty = it }, { saveBusy = it }) { switch(target.id) }
                }
            } else {
                if (current.source) RigImage(client, root + "/source.png", Modifier.fillMaxWidth().height(180.dp), "登録した画像")
                if (target != null) Note(target.label)
            }
            HorizontalChoices {
                if (preview != null && preview != current.active) {
                    TextButton({ guard { preview = null } }, enabled = !busy) { Text("使用中の表示に戻る") }
                }
                previous?.let { id ->
                    if (current.candidate(id)?.playable == true) TextButton({ switch(id) }, enabled = editable) {
                        Text("前のモデルに戻す")
                    }
                }
                if (current.active != null && current.source) TextButton({ switch(null) }, enabled = editable) {
                    Text("静止画に戻す")
                }
            }
            HorizontalDivider()
            Heading("モデルの候補")
            OutlinedButton({ packages.launch(arrayOf("application/zip", "application/x-zip-compressed")) },
                enabled = editable) { Text("モデルの ZIP を取り込む") }
            val rows = current.builds.take(limit).toMutableList()
            current.selected?.let { if (it !in rows) rows.add(it) }
            for (row in rows) key(row.id) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    if (row.playable) RigImage(client, root + "/assets/" + segment(row.id) + "/preview.png",
                        Modifier.size(56.dp, 68.dp))
                    Column(Modifier.weight(1f)) {
                        Text(row.title + if (row.id == current.active) " · 使用中" else "")
                        Note(row.label)
                    }
                }
                HorizontalChoices {
                    if (row.playable) TextButton({
                        guard { preview = row.id; scope.launch { scroll.scrollTo(0) } }
                    }, enabled = !busy) { Text("プレビュー") }
                    if (row.running) TextButton({ produce("cancel", row.id) }, enabled = editable) { Text("制作を中止") }
                    if (row.production && current.production) {
                        if (row.status in setOf("failed", "cancelled", "canceled", "needs_input")) {
                            TextButton({ produce("resume", row.id) }, enabled = editable && !waiting) { Text("制作を再開") }
                        }
                        TextButton({ produce("create", row.id) }, enabled = editable && !waiting && current.provider) { Text("この候補から再制作") }
                        TextButton({ produce("edit", row.id) }, enabled = editable) { Text("制作画面を開く") }
                    }
                }
            }
            if (limit < current.builds.size) TextButton({ limit += 8 }) { Text("以前の候補を表示") }
            HorizontalDivider()
            TextButton({ expanded = !expanded }) { Text(if (expanded) "制作設定を閉じる" else "画像から制作する") }
            Reveal(expanded, spacing = 10.dp) {
                OutlinedButton({
                    confirmation = ConfirmRig("画像を選ぶ", "制作に使用する画像を登録します。") {
                        source.launch(arrayOf("image/png", "image/jpeg", "image/webp"))
                    }
                }, enabled = editable && !waiting) { Text("制作に使う画像を登録") }
                Button({ produce("create") }, enabled = editable && !waiting && current.source && current.provider) {
                    Text("画像からモデルを制作")
                }
                production?.let { status ->
                    ProductionSettings(status, editable && !waiting) { action, body ->
                        operation {
                            production = client.send(if (action == "settings") "PUT" else "POST",
                                "/api/rig-production/" + action, body).obj().checked()
                            catalog()
                        }
                    }
                } ?: Note("制作連携の設定を取得できません。")
            }
            Spacer(Modifier.height(18.dp))
        }
    }
    confirmation?.let { ask ->
        Ask(ask.label + "しますか？", ask.detail, ask.label, { confirmation = null }, ask.submit)
    }
}

@Composable
private fun ProductionSettings(state: JSONObject, available: Boolean, send: (String, JSONObject) -> Unit) {
    var path by remember(state) { mutableStateOf(state.textValue("path")) }
    val enabled = state.opt("enabled") == true
    val installed = state.opt("installed") == true
    val ready = state.opt("ready") == true
    fun submit(action: String, active: Boolean = enabled) {
        val body = JSONObject().put("path", path.trim().ifBlank { null } ?: JSONObject.NULL)
        if (action == "settings") body.put("enabled", active)
        send(action, body)
    }
    Heading("See-through Rig")
    Note(when {
        ready -> "利用可能"
        installed -> "制作環境の設定を確認してください。"
        else -> "未導入"
    })
    if (state.opt("can_manage") != true) {
        Note("管理者のみ編集可")
        return
    }
    PreferenceSwitch("制作連携を使う", enabled, available) { submit("settings", it) }
    OutlinedTextField(path, { path = it.take(1024) }, Modifier.fillMaxWidth(), singleLine = true,
        label = { Text("サーバー上の制作アプリの場所") })
    HorizontalChoices {
        TextButton({ submit("settings") }, enabled = available) { Text("場所を保存") }
        if (installed) TextButton({ submit("doctor") }, enabled = available) { Text("接続を確認") }
        else TextButton({ submit("install") }, enabled = available) { Text("制作アプリを導入") }
        if (installed && !ready) TextButton({ submit("prepare") }, enabled = available) { Text("制作環境を準備") }
        if (installed && state.opt("managed") == true) TextButton({ submit("update") }, enabled = available) { Text("制作アプリを更新") }
    }
}

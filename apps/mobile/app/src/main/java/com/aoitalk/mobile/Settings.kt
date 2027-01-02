package com.aoitalk.mobile

import androidx.activity.compose.BackHandler
import com.aoitalk.mobile.docs.ARCHIVE_SCHEMA
import com.aoitalk.mobile.docs.legacyGet
import com.aoitalk.mobile.docs.requireLegacyActor
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter

@Composable
internal fun Settings(client: AuthenticatedClient, model: AppModel, open: (String) -> Unit,
                      factChanged: suspend (String?) -> Unit, openMemo: () -> Unit) {
    val state by model.connection.collectAsStateWithLifecycle()
    val online by client.online.collectAsStateWithLifecycle()
    val app = LocalContext.current
    val version = remember { app.packageManager.getPackageInfo(app.packageName, 0).versionName }
    var logout by remember { mutableStateOf(false) }
    var switch by remember { mutableStateOf(false) }
    if (logout) Confirm("すべての端末からログアウトしますか？", "ログアウト", { logout = false }) {
        model.switchAccount(logout = true)
    }
    if (switch) Confirm("この端末の接続を終了しますか？", "接続先を変更", { switch = false }) {
        model.switchAccount()
    }
    var page by rememberSaveable(client.scope) { mutableStateOf<SettingPage?>(null) }
    val index = rememberSaveableStateHolder()
    val current = page
    fun close() { page = null }
    BackHandler(current != null) { close() }
    WorkspaceHeaderActions(emptyList(), overrideTitle = current?.label ?: "設定",
        onBack = if (current == null) null else ::close)
    when (current) {
        null -> index.SaveableStateProvider("index") {
            SettingsIndex(guest = false) { target ->
                when (target) {
                    SettingPage.Notifications -> open("preferences/notifications")
                    SettingPage.Device -> open("device")
                    SettingPage.Gateway -> model.manageGateway(client)
                    SettingPage.Sync -> open("sync")
                    SettingPage.Projects -> open("projects")
                    SettingPage.Apps -> open("apps")
                    SettingPage.Automations -> open("automations")
                    SettingPage.Reports -> open("reports")
                    SettingPage.Finance -> open("finance")
                    SettingPage.Memo -> openMemo()
                    SettingPage.PersonalMemory -> open("memory")
                    SettingPage.Advanced -> open("preferences")
                    SettingPage.Switch -> switch = true
                    SettingPage.Logout -> logout = true
                    else -> page = target
                }
            }
        }
        SettingPage.Profile -> com.aoitalk.mobile.operations.ProfilePreferences(client, ::close)
        SettingPage.Memory -> UserInformation(client, factChanged, memory = { open("memory") }, finance = { open("finance") },
            openDocument = { open("docs/$it/personal") })
        SettingPage.Appearance -> Sheet {
            OptionPicker("外観", state.theme,
                listOf("system" to "端末に合わせる", "light" to "ライト", "dark" to "ダーク"), model::setTheme)
            ItemRow("チャットの表示・送信確認") { open("appearance") }
        }
        SettingPage.Audio -> com.aoitalk.mobile.settings.Audio(client)
        SettingPage.Locations -> LocationGuide(open)
        SettingPage.Models -> com.aoitalk.mobile.operations.WorkSettings(client, open, ::close)
        SettingPage.Web -> com.aoitalk.mobile.settings.WebSearch(client)
        SettingPage.Usage -> com.aoitalk.mobile.settings.Usage(client)
        SettingPage.Instructions -> com.aoitalk.mobile.settings.CustomInstructions(client)
        SettingPage.Shared -> com.aoitalk.mobile.operations.SharedCharacters(client, ::close)
        SettingPage.Character -> com.aoitalk.mobile.settings.CharacterPreferences(client, open)
        SettingPage.Connection -> Column(Modifier.fillMaxSize()) {
            ItemRow(client.username, client.server, if (online) "接続中" else "オフライン")
            NetworkSettings(client)
        }
        SettingPage.Power -> com.aoitalk.mobile.settings.ServerPower(client)
        SettingPage.Tools -> com.aoitalk.mobile.settings.Mcp(client)
        SettingPage.Remote -> com.aoitalk.mobile.settings.RemoteServers(client)
        SettingPage.Storage -> com.aoitalk.mobile.docs.MediaStorage(client)
        SettingPage.About -> Sheet {
            Notice("AoiTalk " + version.orEmpty())
            com.aoitalk.mobile.tts.ChibiNoticesButton()
            if (!BuildConfig.DEBUG) {
                TextButton({ model.checkUpdate() }, enabled = !state.checking) { Text("更新を確認") }
                Notice(state.updateMessage)
                val action = rememberAction(client)
                TextButton({
                    action.run {
                        val intent = MobileUpdater(app).installer()
                        if (intent == null) action.message = "確認済みの新しい APK はありません。"
                        else app.startActivity(intent)
                    }
                }, enabled = !action.busy) { Text("ダウンロードした更新を開く") }
                ActionStatus(action)
            }
        }
        else -> Unit
    }
}

@Composable
internal fun SyncPanel(client: AuthenticatedClient, engine: SyncEngine) {
    val state by engine.state.collectAsStateWithLifecycle()
    val actions = rememberAction(client)
    var files by remember(client) { mutableStateOf<List<JSONObject>>(emptyList()) }
    LaunchedEffect(client, state.running) { files = client.files.list() }
    var archive by remember { mutableStateOf(false) }
    var selected by remember { mutableStateOf<PendingWrite?>(null) }
    var discard by remember { mutableStateOf(false) }
    if (archive) {
        MigrationPanel(client) { archive = false }
        return
    }
    if (selected != null) {
        val row = requireNotNull(selected)
        BackHandler { selected = null }
        if (discard) Confirm("端末に残っている変更案を破棄しますか？", "破棄", { discard = false }) {
            actions.run {
                engine.discard(row)
                selected = null
            }
        }
        Sheet {
            ToolRow(row.title, "戻る") { selected = null }
            Notice(editLabel(row))
            SelectionContainer {
                Column {
                    val payload = row.data.getJSONObject("payload")
                    payload.keys().forEach { field ->
                        Text(field, style = MaterialTheme.typography.labelMedium)
                        Text(payload.opt(field)?.toString().orEmpty())
                    }
                }
            }
            if (row.needsReview || row.state == "queued") {
                TextButton({ discard = true }, enabled = !actions.busy && !state.running) { Text("この変更案を破棄") }
            }
            ActionStatus(actions)
        }
        return
    }

    Column(Modifier.fillMaxSize()) {
        val last = state.lastSuccess?.let {
            Instant.ofEpochMilli(it).atZone(ZoneId.systemDefault())
                .format(DateTimeFormatter.ofPattern("yyyy/MM/dd HH:mm"))
        }
        ItemRow("最終同期", last ?: "未実施")
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button({ actions.run { client.files.resume() }; engine.startPull() }, enabled = !state.running && !actions.busy) {
                Text(if (state.running) "同期中" else "同期する")
            }
            OutlinedButton({ archive = true }, enabled = !state.running) { Text("旧版の記録") }
        }
        ActionStatus(actions)
        if (state.status.isNotBlank() && state.status != actions.message) Notice(state.status)
        Text("送信待ちと競合　" + (state.pending.size + files.size) + " 件", style = MaterialTheme.typography.titleMedium)
        LazyColumn {
            items(files, key = { it.text("key") }) { item ->
                ItemRow(item.text("path"), if (item.optBoolean("attempted"))
                    "送信結果が不明" else "接続待ち")
            }
            items(state.pending, key = { it.id }) { row ->
                ItemRow(row.title, editLabel(row)) { selected = row }
            }
        }
    }
}

private fun editLabel(row: PendingWrite) = when (row.state) {
    "retry" -> "送信結果の照合待ち"
    "conflict" -> "別の更新と競合しています"
    "unknown" -> "送信結果が不明・自動再送停止中"
    "rejected" -> "変更が拒否されました。"
    "sending" -> "送信中"
    else -> "未送信"
}

@Composable
private fun MigrationPanel(client: AuthenticatedClient, close: () -> Unit) {
    val permission by client.permissionRevision.collectAsStateWithLifecycle()
    val online by client.online.collectAsStateWithLifecycle()
    val state by androidx.lifecycle.compose.LocalLifecycleOwner.current.lifecycle.currentStateFlow.collectAsState()
    var accepted by remember(client) { mutableLongStateOf(permission) }
    if (!online || state != androidx.lifecycle.Lifecycle.State.RESUMED || permission != accepted) {
        BackHandler(onBack = close)
        Column {
            ToolRow("旧版の記録", "戻る", close)
            Notice(if (online) "アクセス権を未確認" else "オフライン")
            if (online) TextButton({ accepted = permission }) { Text("再確認") }
        }
        return
    }
    key(client, client.scope, permission) { AuthorizedArchive(client, permission, close) }
}

private fun archiveLabel(kind: String): String = when (kind) {
    "conversation" -> "ローカル会話"
    "pending" -> "会話の未送信入力"
    "draft" -> "下書き"
    "edit" -> "保留操作"
    else -> "権限を確認できない項目"
}

@Composable
private fun AuthorizedArchive(client: AuthenticatedClient, grant: Long, close: () -> Unit) {
    val app = LocalContext.current.applicationContext
    val old = remember(app) { ExistingMobile(app) }
    val actions = rememberAction(client)
    val root = "archive:" + client.scope
    var summary by remember { mutableStateOf<LegacySummary?>(null) }
    var selected by remember { mutableStateOf<JSONObject?>(null) }
    fun checkGrant() {
        if (!client.online.value || client.permissionRevision.value != grant) throw RequestError(403)
    }
    BackHandler { if (selected == null) close() else selected = null }
    selected?.let { row ->
        val kind = row.text("kind")
        val reference = row.text("slot")
        val slot = "$root:$reference"
        Column {
            ToolRow(archiveLabel(kind), "戻る") { selected = null }
            Load(client, slot, grant, fetch = {
                withContext(Dispatchers.IO) {
                    checkGrant()
                    old.verifiedSource(client)
                    client.requireLegacyActor()
                    val data = if (kind == "edit") {
                        val operation = row.text("operation")
                        if (reference != "outbox:" + sha256(operation.toByteArray())) throw RequestError(403)
                        old.readArchivedEdit(client, operation)
                    } else requireNotNull(client.store.load(slot))
                    when (kind) {
                        "edit" -> Unit
                        "conversation" -> {
                            val metadata = JSONObject(data.text("session_metadata"))
                            if (data.opt("user_id") != client.userId || !data.has("project_id") ||
                                !data.isNull("project_id") || !data.isNull("deleted_at") ||
                                (metadata.opt("local_only") != true && metadata.opt("local_only") != 1)) {
                                throw RequestError(403)
                            }
                        }
                        "pending" -> client.checkLegacySession(data.text("session"), data.stringOrNull("project"))
                        "draft" -> {
                            val id = data.stringOrNull("session") ?: throw RequestError(403)
                            if (reference.startsWith("dots:")) {
                                if (client.legacyGet("/api/aoidots/thread", mapOf("session_id" to id)).opt("session_id") != id)
                                    throw RequestError(403)
                            } else {
                                val result = try {
                                    client.legacyGet("/api/conversations/" + segment(id))
                                } catch (failure: RequestError) {
                                    if (failure.status != 404 || !old.privateDraft(client, id)) throw failure
                                    null
                                }
                                if (result != null) {
                                    val current = result.optJSONObject("session") ?: result
                                    if (!pendingOwnerMatches(current, client.userId, id, current.stringOrNull("project_id")))
                                        throw RequestError(403)
                                }
                            }
                        }
                        else -> throw RequestError(403)
                    }
                    checkGrant()
                    data
                }
            }) { data ->
                if (kind == "conversation") {
                    val messages = data.getJSONArray("lines")
                    LazyColumn {
                        item { Heading(data.label("title").ifBlank { "ローカル会話" }) }
                        items(messages.length()) { index ->
                            val key = "$slot:" + messages.getString(index)
                            Load(key, grant, fetch = { withContext(Dispatchers.IO) {
                                checkGrant()
                                requireNotNull(client.store.load(key)).also { checkGrant() }
                            } }) {
                                Text(it.label("role"), style = MaterialTheme.typography.labelSmall)
                                SelectionContainer { Text(it.text("content"), Modifier.padding(vertical = 8.dp)) }
                            }
                        }
                    }
                } else {
                    Sheet {
                        val title = data.label("title", "name", "text", "content")
                        val body = data.optJSONObject("body_json")
                        val original = if (kind == "edit" && body?.opt("format") == "doc_block" &&
                            body.opt("block_type") in setOf("markdown", "code")) body.stringOrNull("content") else null
                        val fields = listOfNotNull(title.takeIf { it.isNotBlank() }, data.stringOrNull("description"), original)
                        SelectionContainer { Text(fields.joinToString("\n\n")) }
                    }
                }
            }
        }
        return
    }
    LaunchedEffect(client, grant) {
        val saved = withContext(Dispatchers.IO) { client.store.load(root) }
        if (saved?.opt("schema") == ARCHIVE_SCHEMA && client.permissionRevision.value == grant) {
            summary = LegacySummary("保管済み", saved.rows("items"), saved.getLong("unknown"))
        }
    }
    Column {
        ToolRow("旧版の記録", "戻る", close)
        Button({
            actions.run {
                val next = try {
                    withContext(Dispatchers.IO) { old.capture(client) }
                } catch (failure: LegacyCaptureFailure) {
                    actions.message = failure.stage + "を確認できませんでした。旧版の原本は保持しています。"
                    return@run
                }
                checkGrant()
                summary = next
            }
        }, enabled = !actions.busy) { Text("照合して保管") }
        ActionStatus(actions)
        summary?.let { data ->
            Notice(data.message)
            if (data.unknown > 0) Notice("所有者や権限を確認できない " + data.unknown + " 件は元の保存先に残しています。")
            LazyColumn {
                items(data.items.size, key = { data.items[it].text("slot") }) { index ->
                    val row = data.items[index]
                    val kind = when (row.opt("private_create")) {
                        "projects" -> "個人のプロジェクト原稿"
                        "tasks" -> "個人のタスク原稿"
                        else -> archiveLabel(row.text("kind"))
                    }
                    ItemRow(kind + " " + (index + 1)) { selected = row }
                }
            }
        }
    }
}

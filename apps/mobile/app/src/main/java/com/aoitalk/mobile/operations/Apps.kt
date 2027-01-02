package com.aoitalk.mobile.operations

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import org.json.JSONArray
import org.json.JSONObject
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

@Composable
fun AppsScreen(client: MobileClient, open: (String) -> Unit, initialId: String? = null) {
    var pending by remember(client, initialId) { mutableStateOf(initialId) }
    var page by rememberSaveable { mutableStateOf("") }
    val work = LocalWorkLinks.current.store
    fun close() { page = "" }
    BackHandler(page.isNotEmpty()) { close() }
    val project by client.projectId.collectAsStateWithLifecycle()
    val online by client.online.collectAsStateWithLifecycle()
    val access by client.permissionRevision.collectAsStateWithLifecycle()
    var selected by remember(client, project, access) { mutableStateOf<AppRef?>(null) }
    val action = rememberAction(client, project, access)
    val usageKey = "apps.usage"
    var usage by remember(client, access) { mutableStateOf(JSONObject()) }
    LaunchedEffect(client, access) {
        runCatching { client.readLocal(usageKey) }.getOrNull()?.let { usage = it }
    }
    val writer = rememberCoroutineScope()
    fun visit(key: String) {
        usage = JSONObject(usage.toString()).put(key, usage.optInt(key) + 1)
        writer.launch { runCatching { client.writeLocal(usageKey, usage) } }
    }
    if (page == "repos") {
        Repositories(client, open, ::close)
    } else if (page == "characters") {
        SharedCharacters(client, ::close)
    } else if (page == "models") {
        ModelPolicy(client, ::close, "モデル評価")
    } else if (work != null && page == "health") {
        HealthRecords(client, open, ::close)
    } else if (work != null && page == "sns") {
        SocialPosts(client, ::close)
    } else if (work != null && page == "jobs") {
        Engagements(client, open, ::close)
    } else if (work != null && page == "auto") {
        Automations(client, open, ::close)
    } else if (selected != null) {
        val app = requireNotNull(selected)
        key(app) { AppDetails(client, app) { selected = null; action.refresh() } }
    } else Column(Modifier.fillMaxSize()) {
        Choices {
            OutlinedButton({ open("projects") }) { Text(if (project == null) "プロジェクトを選択" else "プロジェクトを変更") }
            if (project != null) TextButton({ action.run { client.selectProject(null, null) } }, enabled = !action.busy) {
                Text("選択を解除")
            }
            TextButton({ action.refresh() }) { Text("再取得") }
        }
        ActionStatus(action)
        var filter by rememberSaveable { mutableStateOf("") }
        TextFieldLine("アプリを検索", filter, { filter = it })
        val list = androidx.compose.foundation.lazy.rememberLazyListState()
        var apps by remember(client, project, access) { mutableStateOf<List<ShelfItem>>(emptyList()) }
        var status by remember(work, online, access) { mutableStateOf<Map<String, String>>(emptyMap()) }
        LaunchedEffect(work, online, action.revision, page) {
            if (work == null || !online || page.isNotEmpty()) return@LaunchedEffect
            status = shelfStatus(client)
        }
        Load(client, project, access, online, action.revision, fetch = {
            val result = client.get("/api/apps", project?.let { mapOf("project_id" to it) }.orEmpty(), cache = true)
            val rows = result.rows("apps").map {
                val app = AppRef(it.required("id"), it.required("name"), it.label("permission"), project)
                ShelfItem("app/${app.id}", app.title, it.label("description"),
                    it.label("status_label").ifBlank { if (app.runner) "実行可能" else "閲覧のみ" }, app)
            }
            rows to result.offline
        }) { (rows, offline) ->
            LaunchedEffect(rows, pending) {
                if (apps != rows && !list.canScrollBackward) list.requestScrollToItem(0)
                apps = rows
                val target = pending ?: return@LaunchedEffect
                pending = null
                selected = rows.firstOrNull { it.app?.id == target }?.app
                if (selected == null) action.message = "この範囲でアプリを開けません。"
            }
            OfflineHint(offline)
        }
        val visible = remember(apps, work, status, filter, usage) {
            shelfItems(apps, work != null, status, filter, usage)
        }
        LazyColumn(Modifier.fillMaxSize(), state = list) {
            if (visible.isEmpty()) item { Notice("条件に合うアプリはありません。") }
            items(visible, key = { it.key }) { item ->
                ItemRow(item.title, status = item.status) {
                    visit(item.key)
                    when {
                        item.app != null -> selected = item.app
                        item.key in setOf("finance", "reports") -> open(item.key)
                        else -> page = item.key
                    }
                }
            }
        }
    }
}

private data class Snapshot(
    val runtime: Declaration,
    val runs: List<JSONObject>,
    val pending: Set<String>,
    val offline: Boolean,
)

private suspend fun readRuntime(client: MobileClient, store: RuntimeActions): Snapshot {
    val app = store.app
    val server = client.get(app.path + "/runtime", app.query, cache = true)
    val runtime = Declaration(app, server.obj())
    if (!app.runner) return Snapshot(runtime, emptyList(), emptySet(), server.offline)
    val page = client.get(app.path + "/runs", app.query + ("limit" to "50"), cache = true)
    val archived = page.offline || server.offline
    val (runs, pending) = store.check(page.rows("runs").map { app.verifyRun(it) }, !archived)
    return Snapshot(runtime, runs, pending, archived)
}

@Composable
private fun AppDetails(client: MobileClient, app: AppRef, back: () -> Unit) {
    val live by client.online.collectAsStateWithLifecycle()
    val store = remember(client, app) { RuntimeActions(client, app) }
    val action = rememberAction(client, app)
    var runId by remember { mutableStateOf<String?>(null) }
    var releases by remember { mutableStateOf(false) }
    var uncertain by remember { mutableStateOf(false) }
    var reset by remember { mutableStateOf<String?>(null) }
    fun close() { runId = null; releases = false; action.refresh() }
    BackHandler { if (!action.busy) { if (runId != null || releases) close() else back() } }
    if (releases) {
        Releases(client, app, ::close)
    } else if (runId != null) {
        key(runId) { RunDetail(client, app, requireNotNull(runId), ::close) }
    } else Column(Modifier.fillMaxSize()) {
        PageTitle(app.title, { if (!action.busy) back() }) { if (!action.busy) action.refresh() }
        if (app.canActivate) TextButton({ releases = true }, enabled = !action.busy) { Text("使用するリリースを選択") }
        ActionStatus(action)
        if (uncertain) Notice("処理結果を確認できません。")
        Load(client, app, live, action.revision, fetch = { readRuntime(client, store) }) { data ->
            val binding = data.runtime
            val online = live && !data.offline
            val blocked = data.pending + data.runs.filter { it.label("status") in activeStatuses }
                .map { it.label("action_id") }
            Sheet {
                OfflineHint(data.offline)
                Section("バージョン " + binding.release.label("version"))
                if (!app.runner) Notice("実行には実行者以上の権限が必要です。")
                if (!binding.available) Notice(binding.availability.stringOrNull("reason") ?: "現在は実行できません。")
                val active = data.runs.filter { it.label("status") in activeStatuses }.map { it.label("action_id") }
                val unresolved = data.pending - active.toSet()
                if (unresolved.isNotEmpty()) Notice("受付照合中")
                unresolved.forEach { pending ->
                    TextButton({ reset = pending }, enabled = online && !action.busy) {
                        Text((binding.actions[pending]?.label("label") ?: "未確認の操作") + " の受付記録を照合")
                    }
                }
                reset?.let { pending ->
                    Confirm("受付を再確認", "サーバーに実行記録がなければ端末の保留を解除しますか？",
                        "照合して解除", { reset = null }) {
                        action.run {
                            store.clearIfAbsent(pending)
                            uncertain = false
                            action.refresh("未確認の受付記録を解除しました。")
                        }
                    }
                }
                val run: (String, JSONObject) -> Unit = { id, input ->
                    if (id !in blocked && !action.busy && online && binding.permits(id)) {
                        action.run {
                            uncertain = false
                            try {
                                runId = store.submit(binding, id, input)
                            } catch (e: CancellationException) {
                                throw e
                            } catch (e: Exception) {
                                uncertain = e !is RequestError || e.status !in rejectedStatuses
                                if (uncertain) action.refresh()
                                throw e
                            }
                        }
                    }
                }
                key(binding.releaseId) {
                    if (binding.tree != null) {
                        RuntimeContent(client, binding, binding.tree, data.runs, online && !action.busy, blocked, run)
                    } else {
                        Text("このリリースにモバイル用の操作画面はありません。")
                    }
                }
                if (app.runner) {
                    Section("実行履歴")
                    if (data.runs.isEmpty()) Text("まだ実行されていません。")
                    data.runs.forEach { row ->
                        val name = binding.actions[row.label("action_id")]?.label("label") ?: row.label("action_id")
                        ItemRow(name, stamp(row.stringOrNull("created_at")), stateName(row.label("status")),
                            if (action.busy) null else { { runId = row.required("id") } })
                    }
                }
            }
        }
    }
}

@Composable
private fun Releases(client: MobileClient, app: AppRef, back: () -> Unit) {
    val action = rememberAction(app)
    val online by client.online.collectAsStateWithLifecycle()
    var confirm by remember { mutableStateOf<JSONObject?>(null) }
    Column(Modifier.fillMaxSize()) {
        PageTitle("リリース", back)
        ActionStatus(action)
        Load(client, app, online, fetch = {
            val result = client.get(app.path + "/releases", cache = true)
            val rows = result.rows("releases").onEach {
                if (it.required("app_id") != app.id) throw ProtocolError()
                segment(it.required("id"))
            }
            rows to result.offline
        }) { (releases, offline) ->
            OfflineHint(offline)
            LazyColumn {
                if (releases.isEmpty()) item { Notice("まだ発行されたリリースがありません。") }
                items(releases) { row ->
                    ItemRow(row.label("version"), row.label("changelog"), row.label("status"))
                    if (row.label("status") == "published") {
                        OutlinedButton({ confirm = row }, enabled = online && !offline && !action.busy) {
                            Text("この版を有効にする")
                        }
                    }
                }
            }
        }
    }
    confirm?.let { row ->
        Confirm("使用する版を変更", app.title + " の有効な版を " + row.label("version") + " に変更します。", "変更",
            { confirm = null }) {
            action.run {
                app.checkScope(client)
                if (!client.online.value || !app.canActivate) throw ProtocolError()
                val id = row.required("id")
                val reply = client.send("POST", app.path + "/releases/" + segment(id) + "/activate")
                if (Declaration(app, reply.obj()).releaseId != id) throw ProtocolError()
                back()
            }
        }
    }
}

@Composable
private fun RunDetail(client: MobileClient, app: AppRef, runId: String, back: () -> Unit) {
    val action = rememberAction(client, app, runId)
    val online by client.online.collectAsStateWithLifecycle()
    val path = app.path + "/runs/" + segment(runId)
    var stop by remember { mutableStateOf(false) }
    var logs by remember { mutableStateOf(false) }
    var files by remember { mutableStateOf(false) }
    Column(Modifier.fillMaxSize()) {
        PageTitle("実行の詳細", back) { if (!action.busy) action.refresh() }
        ActionStatus(action)
        Load(client, path, online, action.revision, fetch = {
            val response = client.get(path, app.query, cache = true)
            app.verifyRun(response.obj().getJSONObject("run"), runId) to response.offline
        }) { (initial, offline) ->
            val lifecycle = LocalLifecycleOwner.current.lifecycle
            var row by remember(initial) { mutableStateOf(initial) }
            var pollFailed by remember(initial) { mutableStateOf(false) }
            LaunchedEffect(client, path, online, offline, initial, lifecycle) {
                if (offline || !online) return@LaunchedEffect
                lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
                    while (row.label("status") in activeStatuses && row.label("status") != "unknown") {
                        delay(3500)
                        if (action.busy) continue
                        try {
                            app.checkScope(client)
                            val result = client.get(path, app.query).obj()
                            row = app.verifyRun(result.getJSONObject("run"), runId)
                        } catch (cancel: CancellationException) {
                            throw cancel
                        } catch (error: RequestError) {
                            if (error.status in setOf(401, 403, 404)) action.refresh()
                            else pollFailed = true
                            break
                        } catch (_: Exception) {
                            pollFailed = true
                            break
                        }
                    }
                }
            }
            Sheet {
                OfflineHint(offline)
                if (pollFailed) Notice("状態の自動更新が止まりました。")
                Section(stateName(row.label("status")))
                Text("開始　" + stamp(row.stringOrNull("started_at")))
                Text("準備　" + row.label("readiness_status") + "　処理　" + row.label("process_status"))
                Text("終了コード　" + if (row.isNull("exit_code")) "未確定" else display(row.opt("exit_code")))
                Text("リリース　" + row.label("release_id"), style = MaterialTheme.typography.bodySmall)
                if (row.label("status") == "unknown") Notice("実行状態を確認できません。")
                if (row.label("status") in activeStatuses - setOf("unknown", "stopping")) {
                    OutlinedButton({ stop = true }, enabled = online && !offline && !action.busy) { Text("停止を要求") }
                }
                row.optJSONObject("error")?.let { Notice(it.label("message", "code")) }
                if (!row.isNull("result")) {
                    Section("結果")
                    SelectionContainer { Text(display(row.opt("result"))) }
                }
                Choices {
                    FilterChip(logs, { logs = !logs }, { Text("ログ") })
                    FilterChip(files, { files = !files }, { Text("ファイル") })
                }
                if ((logs || files) && !online) Notice("オフライン")
                if (logs && online) Load(path, action.revision, fetch = {
                    val info = client.get(path + "/logs", app.query).obj()
                    if (info.required("run_id") != runId) throw ProtocolError()
                    when (val content = info.get("logs")) {
                        is String -> content
                        is JSONObject -> content.rows("entries").joinToString("\n") { it.required("line") }
                            .ifEmpty { content.label("data") }
                        else -> throw ProtocolError()
                    }
                }) { output -> SelectionContainer { Text(output.ifBlank { "ログはありません。" }) } }
                if (files && online) Load(path, action.revision, fetch = {
                    client.get(path + "/files", app.query).rows("files").onEach {
                        if (it.required("run_id") != runId) throw ProtocolError()
                        segment(it.required("artifact_id"))
                    }
                }) { entries ->
                    if (entries.isEmpty()) Text("出力ファイルはありません。")
                    entries.forEach { DownloadRunFile(client, app, runId, it.required("artifact_id"), it.label("filename")) }
                }
            }
        }
    }
    if (stop) Confirm("停止を要求", "この実行を停止しますか？", "停止", { stop = false }) {
        action.run {
            app.checkScope(client)
            val result = client.send("POST", path + "/stop", query = app.query).obj().getJSONObject("run")
            app.verifyRun(result, runId)
            action.refresh("停止を要求しました。")
        }
    }
}

@Composable
internal fun DownloadRunFile(client: MobileClient, app: AppRef, runId: String, fileId: String, label: String) {
    // A result can contain untrusted artifact references. Never follow a URL from it.
    val file = runCatching { segment(fileId) }.getOrNull()
    if (file == null) { Notice("出力ファイルを確認できません。"); return }
    val path = app.path + "/runs/" + segment(runId) + "/files/" + file
    val action = rememberAction(client, path)
    val choose = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/octet-stream")) { uri ->
        if (uri != null) action.run {
            app.checkScope(client)
            val metadata = client.get(path, app.query).obj()
            if (metadata.required("run_id") != runId || metadata.required("artifact_id") != fileId) throw ProtocolError()
            client.download(path + "/download", uri, app.query)
            action.refresh("保存しました。")
        }
    }
    OutlinedButton({ choose.launch(label.substringAfterLast('/').substringAfterLast('\\').filterNot(Char::isISOControl).take(255).ifBlank { "output" }) },
        enabled = !action.busy) { Text(label.ifBlank { "ファイルを保存" }) }
    ActionStatus(action)
}

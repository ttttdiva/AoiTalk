package com.aoitalk.mobile.operations

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import org.json.JSONArray
import org.json.JSONObject
import androidx.compose.foundation.text.selection.SelectionContainer

internal fun repositoryCommand(work: JSONObject, external: List<JSONObject>): String? {
    val id = work.stringOrNull("id") ?: return null
    if (work.opt("dirty") != false) return null
    if (work.opt("primary") != false || work.opt("target") != false || work.opt("card_owned") != false) return null
    if (external.any { protected ->
            (protected.opt("primary") == true || protected.opt("target") == true) &&
                listOf("branch", "worktree").any { key ->
                    val value = work.stringOrNull(key)
                    value != null && protected.stringOrNull(key) == value
                }
        }) return null
    val command = when (work.label("state")) {
        "awaiting_cleanup" -> "cleanup"
        "awaiting_integration" -> "integrate"
        else -> return null
    }
    return "/external-work/" + segment(id) + "/" + command
}

@Composable
internal fun Repositories(client: MobileClient, open: (String) -> Unit, back: () -> Unit) {
    val online by client.online.collectAsStateWithLifecycle()
    var selected by remember(client) { mutableStateOf<String?>(null) }
    var filter by remember { mutableStateOf("") }
    var revision by remember { mutableIntStateOf(0) }
    fun up() { if (selected == null) back() else { selected = null; revision++ } }
    BackHandler { up() }
    selected?.let {
        key(it) { Repository(client, it, open, ::up) }
        return
    }
    Column(Modifier.fillMaxSize()) {
        PageTitle("リポジトリ", ::up) { revision++ }
        TextFieldLine("名前・パスで検索", filter, { filter = it })
        Load(client, revision, online, fetch = {
            val result = client.get("/api/apps/repositories/dashboard", cache = true)
            result.obj().getJSONArray("repos").objects().onEach { it.required("id") } to result.offline
        }) { (rows, offline) ->
            OfflineHint(offline)
            val visible = rows.filter { it.label("name").contains(filter, true) || it.label("path").contains(filter, true) }
            LazyColumn(Modifier.fillMaxSize()) {
                if (visible.isEmpty()) item { Notice("該当するリポジトリはありません。") }
                items(visible) { row ->
                    val git = row.optJSONObject("status")
                    val status = when (git?.opt("dirty")) { true -> "未保存の変更"; false -> "変更なし"; else -> "未確認" }
                    ItemRow(row.label("name"), row.label("path"),
                        listOfNotNull(git?.stringOrNull("branch"), status).joinToString("  ·  ")) { selected = row.required("id") }
                }
            }
        }
    }
}

@Composable
private fun Repository(client: MobileClient, id: String, open: (String) -> Unit, back: () -> Unit) {
    val online by client.online.collectAsStateWithLifecycle()
    val root = "/api/apps/repositories/" + segment(id)
    var tab by remember { mutableStateOf("作業") }
    var document by remember { mutableStateOf<Pair<String, String>?>(null) }
    val action = rememberAction(client, id)
    var confirming by remember { mutableStateOf<Pair<String, String>?>(null) }
    fun up() { if (document != null) document = null else back() }
    BackHandler { if (!action.busy) up() }
    Column(Modifier.fillMaxSize()) {
        PageTitle("開発状況", ::up) { if (!action.busy) action.refresh() }
        ActionStatus(action)
        document?.let { (kind, path) ->
            Load(client, id, path, kind, online, action.revision, fetch = {
                val response = client.get(root + "/" + kind, mapOf("path" to path))
                response.obj().text("content")
            }) { content -> Sheet { Section(path); SelectionContainer { Text(content) } } }
            return@Column
        }
        Choices {
            val tabs = if (client.role == "admin") listOf("作業", "ブランチ", "外部作業", "資料") else listOf("作業", "資料")
            tabs.forEach { key ->
                FilterChip(tab == key, { tab = key }, { Text(key) }, enabled = !action.busy)
            }
        }
        when (tab) {
            "資料" -> Load(client, id, online, action.revision, fetch = {
                client.get(root + "/overview", cache = true)
            }) { result ->
                Sheet {
                    OfflineHint(result.offline)
                    val data = result.obj()
                    val commands = data.optJSONObject("config")?.optJSONObject("commands")
                    listOf("setup" to "準備", "start" to "起動", "verify" to "検証").forEach { (key, text) ->
                        commands?.stringOrNull(key)?.let { ItemRow(text, it) }
                    }
                    val files = data.strings("documents").map { "document" to it } + data.strings("logs").map { "log" to it }
                    files.forEach { file ->
                        ItemRow(file.second, status = if (file.first == "log") "ログ" else "開発資料",
                            onClick = if (result.offline) null else { { document = file } })
                    }
                    if (files.isEmpty()) Notice("公開されている資料とログはありません。")
                }
            }
            else -> Load(client, id, tab, online, action.revision, fetch = {
                val endpoint = if (tab == "ブランチ") "branches" else "external-work"
                val external = if (client.role == "admin" && tab != "作業") client.get(root + "/" + endpoint, cache = true) else null
                val items = external?.array()?.objects().orEmpty()
                if (items.any { it.required("repo_id") != id || it.required("owner_user_id") != client.userId }) throw ProtocolError()
                val work = if (tab == "作業") client.get(root + "/work-items", cache = true) else null
                val cards = work?.obj()?.let { payload ->
                    if (payload.required("id") != id) throw ProtocolError()
                    payload.getJSONArray("items").objects().flatMap { it.rows("cards") }
                }
                Triple(cards ?: items, items, work?.offline == true || external?.offline == true)
            }) { (rows, external, offline) ->
                OfflineHint(offline)
                val cards = tab == "作業"
                LazyColumn(Modifier.fillMaxSize()) {
                    if (rows.isEmpty()) item { Notice("表示する作業はありません。") }
                    items(rows) { row ->
                        val summary = row.label("result_summary", "summary", "commit_summary")
                        val status = when {
                            row.opt("target") == true -> "統合先"
                            row.opt("primary") == true -> "メインの作業場所"
                            row.opt("card_owned") == true -> "チャットが使用中"
                            row.label("state") == "awaiting_cleanup" -> "片付け待ち"
                            row.label("state") == "awaiting_integration" -> "反映待ち"
                            else -> stateName(row.label("state", "status"))
                        }
                        Section(row.label("title", "branch", "worktree").ifBlank { "ブランチなし" })
                        Text(listOf(status, row.label("agent", "agent_name", "author")).filter(String::isNotBlank).joinToString("  ·  "))
                        if (summary.isNotBlank()) Text(summary)
                        SelectionContainer {
                            Text(listOf(row.label("worktree"), row.label("sha", "commit"), row.label("diff_stat", "diff"))
                                .filter(String::isNotBlank).joinToString("\n"), style = MaterialTheme.typography.bodySmall)
                        }
                        row.optJSONObject("committed_change")?.let { delta ->
                            Text("統合先より " + delta.optInt("ahead") + " 件先行・" + delta.optInt("behind") +
                                " 件遅れ  ·  " + delta.optInt("files") + " ファイル  +" + delta.optInt("additions") + " −" + delta.optInt("deletions"))
                        }
                        // A non-admin cannot fetch the primary/target branch proof.
                        val command = if (tab == "外部作業" && client.role == "admin") repositoryCommand(row, external) else null
                        Choices {
                            if (cards) TextButton({ open("work/" + row.label("chat_id", "id")) }) { Text("チャットを開く") }
                            if (command != null) OutlinedButton({
                                confirming = command to row.label("branch", "worktree", "title")
                            }, enabled = online && !offline && !action.busy) {
                                Text(if (command.endsWith("cleanup")) "片付ける" else "反映する")
                            }
                        }
                        HorizontalDivider()
                    }
                }
            }
        }
    }
    confirming?.let { (command, target) ->
        val cleanup = command.endsWith("cleanup")
        Confirm(if (cleanup) "作業場所を片付ける" else "変更を統合する",
            if (cleanup) "統合済みの作業場所とブランチを片付けます。\n" + target else "統合先に反映します。\n" + target,
            if (cleanup) "片付ける" else "統合", { confirming = null }) {
            action.run {
                if (!client.online.value) throw ProtocolError()
                val result = client.send("POST", root + command).obj()
                action.refresh(result.label("reason", "state").ifBlank { "状態未確認" })
            }
        }
    }
}

package com.aoitalk.mobile

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import org.json.JSONObject

internal data class FileBookmark(val path: String, val label: String)

internal fun bookmarkEntries(nav: FileNavigation, rows: List<JSONObject>): List<FileBookmark> =
    rows.mapNotNull { row ->
        val path = row.stringOrNull("path")?.replace('\\', '/')?.trimEnd('/') ?: return@mapNotNull null
        if (!nav.accepts(path) || row.opt("kind") == "folder" ||
            path != nav.home && !path.startsWith(nav.home + "/")) return@mapNotNull null
        FileBookmark(path, row.stringOrNull("name") ?: path.substringAfterLast('/'))
    }.distinctBy { it.path }

internal fun fileBookmarkUrl(nav: FileNavigation, project: JSONObject?): String? {
    if (nav.project == null) return "/api/explorer/bookmarks"
    if (project?.stringOrNull("id") != nav.project) return null
    val space = project.stringOrNull("space_id") ?: return null
    return "/api/spaces/" + segment(space) + "/explorer/bookmarks"
}

@Composable
internal fun FileBookmarks(
    client: MobileClient, nav: FileNavigation, at: String, close: () -> Unit, open: (String, Boolean) -> Unit,
) {
    val action = rememberAction(nav, at)
    var remove by remember { mutableStateOf(false) }
    val online by client.online.collectAsState()
    AlertDialog(onDismissRequest = { if (!action.busy) close() },
        title = { Text(if (nav.project != null) "スペース共有ブックマーク" else "ブックマーク") },
        confirmButton = { TextButton(close, enabled = !action.busy) { Text("閉じる") } },
        text = {
            Column {
                ActionStatus(action)
                Load(nav, action.revision, fetch = {
                    val project = nav.project?.let { client.get("/api/projects/" + segment(it), cache = true) }
                    val url = fileBookmarkUrl(nav, project?.obj())
                    if (url == null) Triple(null, emptyList(), true)
                    else {
                        val reply = client.get(url, cache = true)
                        Triple(url, bookmarkEntries(nav, reply.rows("bookmarks")), reply.offline || project?.offline == true)
                    }
                }) { (url, rows, offline) ->
                    if (url == null) {
                        Notice("このプロジェクトに共有先のスペースがありません。")
                        return@Load
                    }
                    OfflineHint(offline)
                    val saved = rows.any { it.path == at }
                    if (at == nav.home || at.startsWith(nav.home + "/")) {
                        TextButton({
                            if (saved) remove = true
                            else action.run {
                                val body = JSONObject().put("name", at.substringAfterLast('/')).put("path", at)
                                    .put("kind", "bookmark")
                                if (client.send("POST", url, body).obj().opt("success") != true) throw ProtocolError()
                                action.refresh("現在地を登録しました。")
                            }
                        }, enabled = !offline && online && !action.busy) {
                            Text(if (saved) "現在地のブックマークを解除" else "現在地をブックマーク")
                        }
                    }
                    if (remove) Confirm("「$at」の登録を解除しますか？", "解除", { remove = false }) {
                        action.run {
                            if (client.send("DELETE", url, JSONObject().put("path", at)).obj().opt("success") != true)
                                throw ProtocolError()
                            action.refresh("登録を解除しました。")
                        }
                    }
                    if (rows.isEmpty()) Notice("この領域にはブックマークがありません。")
                    LazyColumn(Modifier.fillMaxWidth().heightIn(max = 320.dp)) {
                        items(rows, key = { it.path }) { row ->
                            ItemRow(row.label, row.path.removePrefix(nav.home).ifBlank { "/" }) {
                                action.run {
                                    val info = client.get("/api/explorer/info", mapOf("path" to row.path), cache = true).obj()
                                    val directory = info.opt("is_directory") as? Boolean ?: throw ProtocolError()
                                    if (info.opt("success") == false || info.stringOrNull("path") != row.path)
                                        throw ProtocolError()
                                    open(row.path, directory)
                                }
                            }
                        }
                    }
                }
            }
        })
}

internal fun fileEntryName(input: String, text: Boolean = false): String? {
    val name = input.trim()
    if (name.isEmpty() || name.endsWith('.') || name.any { it.isISOControl() || it in "\\\\/:*?\"<>|" }) return null
    val finalName = if (text && !name.contains('.')) "$name.md" else name
    return finalName.takeIf { it.length <= 255 }
}

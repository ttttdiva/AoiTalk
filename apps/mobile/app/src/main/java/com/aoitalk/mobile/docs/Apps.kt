package com.aoitalk.mobile.docs

import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import kotlinx.coroutines.delay
import org.json.JSONObject

private const val APPS = "$DOCS/supertag-apps"

@Composable
internal fun SupertagApps(client: MobileClient, show: (String) -> Unit) {
    var app by rememberSaveable { mutableStateOf("") }
    val online by client.online.collectAsStateWithLifecycle()
    BackHandler(app.isNotEmpty()) { app = "" }
    if (app.isNotEmpty()) {
        TextButton({ app = "" }) { Text("Supertag 一覧へ") }
    }
    when (app) {
        "photo" -> Photos(client, show)
        "music" -> Music(client, show)
        "contact" -> Contacts(client, show)
        "ledger" -> com.aoitalk.mobile.finance.Household(client, show)
        "roster" -> Roster(client, show)
        else -> {
            // Album membership is checked again by the media API. A photo view
            // remains reachable offline without caching the personal app catalogue.
            if (!online) ItemRow("保存済みのアルバム") { app = "photo" }
            Load(client, online, fetch = { client.get(APPS).rows("apps") }) { rows ->
                LazyColumn {
                    items(rows.filter { it.str("id") in setOf("photo", "music", "contact", "ledger") }) {
                        ItemRow(it.text("name")) { app = it.text("id") }
                    }
                    item { ItemRow("EventMonitorの名簿") { app = "roster" } }
                }
            }
        }
    }
}

internal fun spotify(row: JSONObject): String? {
    val id = row.str("id")
    val type = row.str("type")
    if (!Regex("[a-zA-Z0-9]{22}").matches(id) || type !in setOf("track", "playlist")) return null
    return "https://open.spotify.com/$type/$id".takeIf { row.str("external_url") == it }
}

@Composable
private fun Music(client: MobileClient, show: (String) -> Unit) {
    val uri = LocalUriHandler.current
    var query by remember { mutableStateOf("") }
    var kind by remember { mutableStateOf("track") }
    var request by remember { mutableStateOf<Pair<String, String>?>(null) }
    val action = rememberAction()
    Load(client, fetch = { client.get("$APPS/music/status").obj() }) { status ->
        if (status.opt("available") == true) {
            TextFieldLine("Spotifyを検索", query, { query = it })
            Actions {
                OptionPicker("種類", kind, listOf("track" to "曲", "playlist" to "プレイリスト")) { kind = it }
                Button({ request = query.trim() to kind }, enabled = query.isNotBlank() && query.length <= 200) { Text("検索") }
                TextButton({ request = null }) { Text("ライブラリ") }
            }
        } else {
            Notice(if (status.str("reason") == "unconfigured") "Spotifyは未設定です。" else "Spotify検索は無効です。")
        }
    }
    ActionStatus(action)
    val selected = request
    Load(client, selected, fetch = {
        if (selected == null) client.get("$APPS/music/library", mapOf("limit" to "200")).rows("items")
        else client.get("$APPS/music/search", mapOf("q" to selected.first, "type" to selected.second)).rows("items")
    }) { results ->
        LazyColumn {
            item { Heading(if (selected == null) "ライブラリ" else "検索結果") }
            if (results.isEmpty()) item { Notice("該当する音楽がありません。") }
            items(results) { row ->
                ItemRow(row.text("name"), row.strings("artists").joinToString("、"))
                Actions {
                    row.stringOrNull("node_id")?.let { id -> TextButton({ show(id) }) { Text("Docsで開く") } }
                    spotify(row)?.let { url ->
                        OutlinedButton({ action.run { uri.openUri(url) } }) { Text("Spotifyで開く") }
                    }
                }
            }
        }
    }
}

@Composable
private fun Contacts(client: MobileClient, show: (String) -> Unit) {
    var query by remember { mutableStateOf("") }
    var selected by rememberSaveable { mutableStateOf<String?>(null) }
    val id = selected
    if (id == null) {
        TextFieldLine("連絡先を検索", query, { query = it })
        Load(client, query, fetch = {
            delay(250)
            client.get("$APPS/contact/records", mapOf("q" to query, "limit" to "200")).rows("items")
        }) { rows ->
            LazyColumn {
                if (rows.isEmpty()) item { Notice("該当する連絡先がありません。") }
                items(rows, key = { it.text("id") }) {
                    ItemRow(it.text("title"), it.str("description")) { selected = it.text("id") }
                }
            }
        }
        return
    }
    BackHandler { selected = null }
    TextButton({ selected = null }) { Text("連絡先一覧へ") }
    Load(client, id, fetch = { client.get("$APPS/contact/records/" + segment(id)).obj() }) { data ->
        val contact = data.getJSONObject("contact")
        Sheet {
            ToolRow(contact.text("title"), "Docsで開く") { show(id) }
            Notice(contact.stringOrNull("description"))
            listOf("accounts" to "アカウント", "interactions" to "やり取り").forEach { (field, title) ->
                if (data.list(field).isNotEmpty()) Heading(title)
                data.list(field).forEach { item ->
                    ItemRow(item.text("title"), item.str("description")) { show(item.text("id")) }
                }
            }
            MediaGate(client) { ContactMedia(client, id) }
        }
    }
}

@Composable
private fun ContactMedia(client: MobileClient, id: String) {
    val path = nodeUrl(id) + "/contact-media"
    val action = rememberAction(id)
    var message by remember { mutableStateOf("") }
    var note by remember { mutableStateOf("") }
    var url by remember { mutableStateOf("") }
    var preview by remember { mutableStateOf<String?>(null) }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) action.run {
            val fields = mapOf("message" to message, "note" to note, "source_url" to url.trim())
                .filterValues { it.isNotBlank() }
            val result = client.upload(path, uri, "file", fields).obj()
            if (result.str("node_id") != id) throw ProtocolError()
            message = ""
            note = ""
            url = ""
            action.refresh("画像を追加しました。")
        }
    }
    Heading("共有画像")
    TextFieldLine("メッセージ", message, { message = it }, enabled = !action.busy)
    TextFieldLine("出典URL", url, { url = it }, enabled = !action.busy)
    TextFieldLine("補足", note, { note = it }, enabled = !action.busy)
    OutlinedButton({ picker.launch(arrayOf("image/*")) }, enabled = !action.busy) { Text("画像を選んで追加") }
    ActionStatus(action)
    Load(id, action.revision, fetch = { client.get(path).rows("items") }) { rows ->
        rows.forEach { media ->
            val urlPath = "$DOCS/contact-media/" + segment(media.text("id")) + "/file"
            val name = media.label("message", "note").ifBlank { "共有画像" }
            if (preview == urlPath) Picture(client, urlPath, name, false)
            TextButton({ preview = if (preview == urlPath) null else urlPath }) {
                Text(if (preview == urlPath) "画像を閉じる" else "共有画像を見る")
            }
            Text(listOf(media.str("message"), media.str("note"), media.str("source_url")).filter(String::isNotEmpty).joinToString("\n"))
            Download(client, urlPath, "contact-" + media.text("id"), media.text("mime_type"))
        }
    }
}

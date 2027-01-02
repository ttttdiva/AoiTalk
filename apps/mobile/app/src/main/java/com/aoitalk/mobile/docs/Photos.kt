package com.aoitalk.mobile.docs

import android.graphics.BitmapFactory
import android.net.Uri
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

private fun path(item: JSONObject) = "$MEDIA/" + segment(item.text("id"))

@Composable
internal fun Picture(client: MobileClient, path: String, title: String, mini: Boolean, album: JSONObject? = null) {
    val vault = rememberVault(client)
    val online by client.online.collectAsStateWithLifecycle()
    var bitmap by remember(path) { mutableStateOf<ImageBitmap?>(null) }
    var failed by remember(path) { mutableStateOf(false) }
    LaunchedEffect(client, path, online) {
        try {
            if (album != null && album.str("mime_type").startsWith("image/")) {
                val original = albumOriginal(album)
                val image = vault.image(original, mini)
                if (image != null) {
                    bitmap = image
                    return@LaunchedEffect
                }
            }
            if (!online) {
                failed = true
                return@LaunchedEffect
            }
            val bytes = client.mediaBytes(path, if (mini) 2 * 1024 * 1024 else 16 * 1024 * 1024)
            bitmap = withContext(Dispatchers.Default) {
                decodePicture(mini) { options ->
                    BitmapFactory.decodeByteArray(bytes, 0, bytes.size, options)
                } ?: throw ProtocolError()
            }
        } catch (cancel: CancellationException) {
            throw cancel
        } catch (_: Exception) {
            failed = true
        }
    }
    val size = if (mini) Modifier.size(72.dp) else Modifier.fillMaxWidth().heightIn(min = 96.dp, max = 340.dp)
    Box(size, contentAlignment = Alignment.Center) {
        val image = bitmap
        if (image != null) Image(image, title, Modifier.fillMaxWidth(),
            contentScale = if (mini) ContentScale.Crop else ContentScale.Fit)
        else if (failed) Text(if (mini) "画像なし" else "プレビューを取得できません。", style = MaterialTheme.typography.labelSmall)
        else CircularProgressIndicator(Modifier.size(24.dp))
    }
}

@Composable
internal fun Photos(client: MobileClient, show: (String) -> Unit) {
    MediaGate(client) { Gallery(client, show) }
}

@Composable
private fun Gallery(client: MobileClient, show: (String) -> Unit) {
    var album by rememberSaveable { mutableStateOf<String?>(null) }
    var all by rememberSaveable { mutableStateOf(false) }
    val online by client.online.collectAsStateWithLifecycle()
    // Reopen through the authenticated listing when connectivity changes.
    var item by remember(client, online) { mutableStateOf<JSONObject?>(null) }
    var query by remember { mutableStateOf("") }
    var favorites by remember { mutableStateOf(false) }
    var tag by remember(album, all) { mutableStateOf("") }
    var applied by remember { mutableStateOf("") }
    val action = rememberAction()
    val parent = album
    val media = parent != null || all
    // Network loss causes a new ACL check. Keep the exact remaining originals
    // outside that request's composition so retry cannot include completed files.
    val batch = remember(client, parent) { UploadBatch() }
    BackHandler(media) { album = null; all = false; favorites = false; applied = ""; query = "" }

    item?.let { current ->
        PhotoDetail(client, current, { item = null }, {
            item = null
            action.refresh(it)
        })
        return
    }
    Actions {
        FilterChip(!media, { album = null; all = false; favorites = false }, { Text("アルバム") })
        FilterChip(all, { album = null; all = true }, { Text("すべての写真・動画") })
        if (media) FilterChip(favorites, { favorites = !favorites }, { Text("お気に入り") })
        if (parent != null) TextButton({ show(parent) }) { Text("Docsで開く") }
    }
    Row(verticalAlignment = Alignment.CenterVertically) {
        OutlinedTextField(query, { query = it }, Modifier.weight(1f), singleLine = true, label = { Text("絞り込み") })
        TextButton({ applied = query.trim() }) { Text("検索") }
    }
    if (media && online) {
        Load(client, parent, fetch = {
            val target = if (parent != null) mapOf("node_id" to parent) else emptyMap()
            client.get("$MEDIA/tags", target).obj().strings("tags")
        }) { names ->
            if (names.isNotEmpty()) OptionPicker("タグ", tag, listOf("" to "すべて") +
                names.map { it to it }) { tag = it }
        }
    }
    ActionStatus(action)
    val url = when {
        parent != null -> nodeUrl(parent) + "/album-media"
        all -> MEDIA
        else -> "$DOCS/albums"
    }
    val params = buildMap {
        put("limit", PAGE_SIZE)
        if (applied.isNotBlank()) put("q", applied)
        if (media && favorites) put("favorites", "true")
        if (media && tag.isNotBlank()) put("tag", tag)
    }
    Load(client, url, params, online, action.revision, fetch = { client.mediaPage(url, params) }) { reply ->
        val next = rememberAction(reply)
        val initial = reply.obj()
        var rows by remember(reply) { mutableStateOf(initial.list("items")) }
        var cursor by remember(reply) { mutableStateOf(initial.stringOrNull("next_cursor")) }
        OfflineHint(reply.offline)
        if (parent != null && initial.opt("can_edit") == true && !reply.offline) {
            Uploads(client, parent, batch) { action.refresh(it) }
        } else if (batch.remaining.isNotEmpty()) {
            Notice("再試行待ち " + batch.remaining.size + " 件")
        }
        LazyColumn(Modifier.fillMaxSize()) {
            if (rows.isEmpty()) item { Notice(if (media) "表示できる写真・動画がありません。" else "アルバムがありません。") }
            items(rows, key = { if (media) it.text("id") else it.text("node_id") }) { row ->
                val cover = if (media) row else row.optJSONObject("cover")
                val name = if (media) row.text("filename") else row.text("title")
                Row(Modifier.fillMaxWidth().clickable {
                    if (media) item = row else {
                        album = row.text("node_id")
                        applied = ""
                        query = ""
                    }
                }.padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    if (cover != null) Picture(client, path(cover) + "/file/thumb", name, true, cover)
                    Column(Modifier.weight(1f)) {
                        Text(name, style = MaterialTheme.typography.titleSmall)
                        Text(if (media) row.str("album_title") else row.optInt("count").toString() + " 件",
                            style = MaterialTheme.typography.bodySmall)
                        if (row.strings("tags").isNotEmpty()) Text(row.strings("tags").joinToString(" ・ "),
                            style = MaterialTheme.typography.labelMedium)
                    }
                    if (row.opt("favorite") == true) Text("★", color = MaterialTheme.colorScheme.primary)
                }
                HorizontalDivider()
            }
            item {
                ActionStatus(next)
                cursor?.let { c ->
                    OutlinedButton({
                        next.run {
                            val result = client.mediaPage(url, params + ("cursor" to c)).obj()
                            val nextCursor = result.stringOrNull("next_cursor")
                            if (nextCursor == c) throw ProtocolError()
                            rows = (rows + result.list("items")).distinctBy { it.text(if (media) "id" else "node_id") }
                            cursor = nextCursor
                        }
                    }, enabled = !next.busy) { Text("次のページ") }
                }
            }
        }
    }
}

private class UploadBatch {
    var remaining by mutableStateOf<List<Uri>>(emptyList())
    var done by mutableIntStateOf(0)
}

@Composable
private fun Uploads(client: MobileClient, parent: String, batch: UploadBatch, complete: (String) -> Unit) {
    val action = rememberAction(parent)
    var remaining by batch::remaining
    var done by batch::done
    fun send() {
        action.run {
            while (remaining.isNotEmpty()) {
                val result = client.upload(nodeUrl(parent) + "/album-media", remaining.first(), "file").obj()
                if (result.getJSONObject("item").str("node_id") != parent) throw ProtocolError()
                remaining = remaining.drop(1)
                done++
            }
            complete(done.toString() + " 件を確認しました。")
        }
    }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { selected ->
        if (selected.isNotEmpty()) {
            remaining = selected.distinct()
            done = 0
            send()
        }
    }
    Actions {
        if (remaining.isEmpty()) OutlinedButton({ picker.launch(arrayOf("image/*", "video/*")) }) { Text("写真・動画を追加") }
        else {
            Text("完了 $done 件　残り " + remaining.size + " 件")
            TextButton(::send, enabled = !action.busy) { Text("残りを再試行") }
            TextButton({ complete("完了分を読み込みます。") }, enabled = !action.busy) { Text("完了分を見る") }
            TextButton({ remaining = emptyList() }, enabled = !action.busy) { Text("残りを取り消す") }
        }
    }
    ActionStatus(action)
}

@Composable
private fun PhotoDetail(client: MobileClient, item: JSONObject, close: () -> Unit, done: (String) -> Unit) {
    val action = rememberAction(item)
    val vault = rememberVault(client)
    val online by client.online.collectAsStateWithLifecycle()
    val url = path(item)
    var note by remember { mutableStateOf(item.str("note")) }
    var place by remember { mutableStateOf(item.str("place")) }
    var tags by remember { mutableStateOf(item.strings("tags").joinToString(", ")) }
    var favorite by remember { mutableStateOf(item.optBoolean("favorite")) }
    var remove by remember { mutableStateOf(false) }
    var suggestions by remember { mutableStateOf<List<String>>(emptyList()) }
    val video = item.str("mime_type").startsWith("video/")
    BackHandler { if (!action.busy) close() }
    Sheet {
        ToolRow(item.text("filename"), "一覧へ") { if (!action.busy) close() }
        if (online || !video) Picture(client, url + if (video) "/file/thumb" else "/file/preview", item.text("filename"), false, item)
        Text(item.text("album_title"))
        if (item.optLong("size_bytes", 0) > 0) OriginalActions(client, albumOriginal(item), item.text("filename"), item.text("mime_type"))
        ActionStatus(action)
        if (item.opt("can_edit") == true && online) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Checkbox(favorite, { favorite = it })
                Text("お気に入り")
            }
            TextFieldLine("撮影場所", place, { place = it })
            TextFieldLine("メモ", note, { note = it }, 2)
            TextFieldLine("タグ（カンマ区切り）", tags, { tags = it })
            if (!video) OutlinedButton({ action.run {
                suggestions = client.send("POST", "$url/suggest-tags", JSONObject()).obj().strings("tags")
                if (suggestions.isEmpty()) action.message = "タグ候補はありません。"
            } }, enabled = !action.busy) { Text("タグ候補を取得") }
            if (suggestions.isNotEmpty()) Actions {
                suggestions.forEach { tag ->
                    TextButton({ tags = (splitTags(tags) + tag).distinct().joinToString(", ") }) { Text("＋ $tag") }
                }
            }
            Actions {
                Button({ action.run {
                    val data = JSONObject().put("favorite", favorite).put("place", place).put("note", note)
                        .put("tags", JSONArray(splitTags(tags)))
                    if (client.send("PATCH", url, data).obj().str("id") != item.str("id")) throw ProtocolError()
                    done("保存しました。")
                } }, enabled = !action.busy) { Text("保存") }
                if (!video) TextButton({ action.run {
                    client.send("PUT", nodeUrl(item.text("node_id")) + "/album-cover", JSONObject().put("item_id", item.text("id")))
                    done("カバーを変更しました。")
                } }, enabled = !action.busy) { Text("カバーに設定") }
                TextButton({ remove = true }, enabled = !action.busy) { Text("アルバムから外す") }
            }
        } else Text(listOf(note, place, tags).filter { it.isNotEmpty() }.joinToString("\n"))
    }
    if (remove) Confirm("このアルバムから外しますか？", "外す", { remove = false }) {
        action.run {
            client.send("DELETE", url)
            client.newConnection()
            vault.discard(albumOriginal(item))
            done("アルバムから外しました。")
        }
    }
}

internal fun splitTags(raw: String): List<String> = raw.split(',', '、', '\n').map { it.trim() }.filter(String::isNotEmpty).distinct()

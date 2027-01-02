package com.aoitalk.mobile

import android.app.Activity
import android.content.ContentResolver
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.provider.OpenableColumns
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.LocalSaveableStateRegistry
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.text.style.TextOverflow
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID

private const val GUEST_DOCS = "guest:docs:v1"

internal data class LocalLibraryNote(val id: String, val title: String, val body: String)

internal class GuestNoteEditor : ViewModel() {
    val action by lazy { Action(viewModelScope) }
    var original by mutableStateOf<LocalLibraryNote?>(null)
        private set
    var draft by mutableStateOf<LocalLibraryNote?>(null)

    fun open(note: LocalLibraryNote?) {
        original = note
        draft = note
    }
}

private fun readLocalLibraryNotes(store: MemoryStore): List<LocalLibraryNote> {
    val data = store.load(GUEST_DOCS) ?: return emptyList()
    val notes = data.getJSONArray("notes")
    return List(notes.length()) { index ->
        val note = notes.getJSONObject(index)
        LocalLibraryNote(note.getString("id"), note.getString("title"), note.getString("body"))
    }
}

private fun saveLocalLibraryNote(store: MemoryStore, original: LocalLibraryNote, note: LocalLibraryNote) {
    synchronized(store) {
        val notes = readLocalLibraryNotes(store)
        val previous = notes.find { it.id == note.id }
        if (previous != null && previous != original && previous != note) {
            error("メモが変更されました。最新の内容を確認してください。")
        }
        val updated = JSONArray()
        for (item in listOf(note) + notes.filterNot { it.id == note.id }) {
            updated.put(JSONObject().put("id", item.id).put("title", item.title).put("body", item.body))
        }
        store.store(GUEST_DOCS, JSONObject().put("notes", updated))
    }
}

@Composable
internal fun GuestLibrary(store: MemoryStore, docs: Boolean, login: () -> Unit) {
    if (docs) {
        CompositionLocalProvider(LocalSaveableStateRegistry provides null) { LocalLibraryNotes(store, login) }
    } else GuestFiles(login)
}

@Composable
private fun LocalLibraryNotes(store: MemoryStore, login: () -> Unit) {
    val model = viewModel<GuestNoteEditor>(key = "guest:docs") { GuestNoteEditor() }
    val action = model.action
    val editing = model.original
    val draft = model.draft
    var discard by remember { mutableStateOf(false) }
    fun open(note: LocalLibraryNote?) {
        action.message = null
        model.open(note)
    }
    fun back() {
        if (!action.busy) {
            if (editing != draft) discard = true else open(null)
        }
    }
    var searching by remember { mutableStateOf(false) }
    var query by remember { mutableStateOf("") }
    fun newPage() {
        open(LocalLibraryNote(UUID.randomUUID().toString(), "", ""))
        searching = false
        query = ""
    }
    BackHandler(enabled = editing != null || searching) {
        if (editing != null) back() else { searching = false; query = "" }
    }
    WorkspaceHeaderActions(
        items = if (editing == null) listOf("新しいメモ" to ::newPage, "検索" to { searching = true }, "ログイン" to login) else emptyList(),
        dirty = action.busy || editing != draft, onBack = ::back, overrideTitle = editing?.title?.ifBlank { "新しいメモ" },
    )
    Column(Modifier.fillMaxSize().imePadding().padding(horizontal = 12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        val note = draft
        val original = editing
        if (note == null || original == null) {
            Reveal(searching) {
                OutlinedTextField(query, { query = it }, Modifier.fillMaxWidth(), singleLine = true,
                    label = { Text("タイトルと本文を検索") }, trailingIcon = {
                        TextButton({ searching = false; query = "" }) { Text("閉じる") }
                    })
            }
            ActionStatus(action)
            Load(store, action.revision, fetch = { withContext(Dispatchers.IO) { readLocalLibraryNotes(store) } }) { notes ->
                val visible = notes.filter { it.title.contains(query.trim(), true) || it.body.contains(query.trim(), true) }
                Box(Modifier.fillMaxWidth().weight(1f)) {
                    LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = 84.dp)) {
                        if (visible.isEmpty()) item { GuestEmpty(if (notes.isEmpty()) "メモはまだありません" else "条件に合うメモはありません") }
                        items(visible, key = { it.id }) { row ->
                            Row(Modifier.fillMaxWidth().clickable { open(row) }.heightIn(min = 52.dp).padding(vertical = 8.dp),
                                verticalAlignment = Alignment.CenterVertically) {
                                CompositionLocalProvider(LocalContentColor provides MaterialTheme.colorScheme.primary) { Mark("docs") }
                                Column(Modifier.weight(1f).padding(start = 12.dp)) {
                                    Text(row.title.ifBlank { "無題" }, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                    if (row.body.isNotBlank()) Text(row.body.lineSequence().first(), maxLines = 1,
                                        overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodySmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                                }
                            }
                            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                        }
                    }
                    if (!searching) GuestCreate("新しいメモ", ::newPage)
                }
            }
        } else {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                Text("この端末のみ", style = MaterialTheme.typography.labelMedium)
                Button(
                    enabled = !action.busy && note != original && (note.title.isNotBlank() || note.body.isNotBlank()),
                    onClick = {
                        action.run {
                            withContext(Dispatchers.IO) { saveLocalLibraryNote(store, original, note) }
                            open(null)
                            action.refresh("端末に保存しました。")
                        }
                    },
                ) { Text("保存") }
            }
            ActionStatus(action)
            OutlinedTextField(
                value = note.title, onValueChange = { model.draft = note.copy(title = it) },
                modifier = Modifier.fillMaxWidth(), label = { Text("タイトル") },
                enabled = !action.busy, singleLine = true,
            )
            OutlinedTextField(
                value = note.body, onValueChange = { model.draft = note.copy(body = it) },
                modifier = Modifier.fillMaxWidth().weight(1f), label = { Text("本文") },
                enabled = !action.busy,
            )
        }
    }
    if (discard) {
        AlertDialog(
            onDismissRequest = { discard = false },
            title = { Text("保存せずに一覧に戻りますか？") },
            confirmButton = { TextButton(onClick = { discard = false; open(null) }) { Text("変更を破棄") } },
            dismissButton = { TextButton(onClick = { discard = false }) { Text("編集を続ける") } },
        )
    }
}

private data class GuestFile(val name: String, val text: String = "", val bitmap: Bitmap? = null)

private fun previewGuestFile(resolver: ContentResolver, uri: Uri): GuestFile {
    require(uri.scheme == ContentResolver.SCHEME_CONTENT)
    val name = resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use {
        if (it.moveToFirst()) it.getString(0) else null
    } ?: "選択したファイル"
    val mime = resolver.getType(uri).orEmpty()
    if (mime.startsWith("image/")) {
        val options = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        resolver.openInputStream(uri)?.use { BitmapFactory.decodeStream(it, null, options) }
        if (options.outWidth > 0 && options.outHeight > 0) {
            options.inJustDecodeBounds = false
            while (maxOf(options.outWidth, options.outHeight) / options.inSampleSize.coerceAtLeast(1) > 1600) {
                options.inSampleSize = options.inSampleSize.coerceAtLeast(1) * 2
            }
            val image = resolver.openInputStream(uri)?.use { BitmapFactory.decodeStream(it, null, options) }
            if (image != null) return GuestFile(name, bitmap = image)
        }
    }
    val buffer = ByteArray(64 * 1024 + 1)
    val length = requireNotNull(resolver.openInputStream(uri)).use { input ->
        var count = 0
        while (count < buffer.size) {
            val size = input.read(buffer, count, buffer.size - count)
            if (size <= 0) break
            count += size
        }
        count
    }
    val text = buffer.decodeToString(0, minOf(length, buffer.lastIndex))
    val preview = when {
        length == 0 -> "空のファイルです。"
        text.contains('\u0000') || (!mime.startsWith("text/") && text.contains('\uFFFD')) ->
            "この形式はプレビューできません。"
        length == buffer.size -> text + "\n\n先頭の64 KBを表示しています。"
        else -> text
    }
    return GuestFile(name, preview)
}

@Composable
private fun GuestFiles(login: () -> Unit) {
    val resolver = LocalContext.current.contentResolver
    val action = rememberAction()
    var file by remember { mutableStateOf<GuestFile?>(null) }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        val uri = result.data?.data
        if (result.resultCode == Activity.RESULT_OK && uri != null) {
            file = null
            action.run {
                file = withContext(Dispatchers.IO) { previewGuestFile(resolver, uri) }
            }
        }
    }
    fun chooseFile() {
        if (!action.busy) picker.launch(Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            putExtra(Intent.EXTRA_LOCAL_ONLY, true)
            type = "*/*"
        })
    }
    BackHandler(enabled = file != null) { file = null }
    WorkspaceHeaderActions(items = listOf("ファイルを選択" to ::chooseFile),
        overrideTitle = file?.name, onBack = { file = null })
    Column(Modifier.fillMaxSize(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surface).padding(horizontal = 8.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
            FilterChip(true, { file = null }, { Text("ローカル") })
            FilterChip(false, login, { Text("サーバー") })
        }
        Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp), verticalAlignment = Alignment.CenterVertically) {
            Mark("filer")
            Text("ローカル / 端末", Modifier.weight(1f).padding(start = 8.dp), style = MaterialTheme.typography.bodySmall)
            TextButton({ chooseFile() }, enabled = !action.busy) { Text("ファイルを選択") }
        }
        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
        ActionStatus(action)
        file?.let { selected ->
            val bitmap = selected.bitmap
            if (bitmap != null) {
                Image(bitmap.asImageBitmap(), selected.name, Modifier.fillMaxWidth().weight(1f))
            } else {
                Column(Modifier.fillMaxWidth().weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 12.dp)) {
                    SelectionContainer { Text(selected.text) }
                }
            }
        }
    }
}

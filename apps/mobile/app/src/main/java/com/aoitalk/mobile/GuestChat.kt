package com.aoitalk.mobile

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.clickable
import androidx.compose.foundation.background
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.text.DateFormat
import java.util.Date
import java.util.UUID

internal const val guestSlot = "guest:chat:v1"
internal val guestAccess = Mutex()

private data class GuestNote(
    val id: String = UUID.randomUUID().toString(),
    val title: String = "",
    val body: String = "",
    val updated: Long = System.currentTimeMillis(),
) {
    val label get() = title.ifBlank { body.lineSequence().firstOrNull { it.isNotBlank() }?.take(48) ?: "新しい会話" }
}

private fun readGuestNotes(data: JSONObject?): List<GuestNote> {
    if (data == null) return emptyList()
    val entries = data.getJSONArray("drafts")
    val seen = mutableSetOf<String>()
    return List(entries.length()) { position ->
        val row = entries.getJSONObject(position)
        val id = row.getString("id")
        require(id.isNotBlank() && seen.add(id))
        GuestNote(id, row.getString("title"), row.getString("body"), row.getLong("updated"))
    }
}

private fun encodeGuestNotes(notes: List<GuestNote>): JSONObject {
    val rows = JSONArray()
    notes.forEach { note ->
        rows.put(JSONObject().put("id", note.id).put("title", note.title)
            .put("body", note.body).put("updated", note.updated))
    }
    return JSONObject().put("drafts", rows)
}

@Composable
internal fun GuestChat(store: MemoryStore, login: () -> Unit) {
    Column(Modifier.fillMaxSize().imePadding()) {
        Load(store, fetch = {
            guestAccess.withLock { withContext(Dispatchers.IO) { readGuestNotes(store.load(guestSlot)) } }
        }) { initial ->
            GuestDrafts(store, initial, login)
        }
    }
}

@Composable
private fun ColumnScope.GuestDrafts(store: MemoryStore, initial: List<GuestNote>, login: () -> Unit) {
    val scope = rememberCoroutineScope()
    var notes by remember(store) { mutableStateOf(initial) }
    var selected by remember(store) { mutableStateOf<String?>(null) }
    var query by remember { mutableStateOf("") }
    var deleting by remember { mutableStateOf<GuestNote?>(null) }
    var generation by remember { mutableLongStateOf(0L) }
    var saving by remember { mutableStateOf(false) }
    var failed by remember { mutableStateOf(false) }
    val current = notes.find { it.id == selected }
    val format = remember { DateFormat.getDateTimeInstance(DateFormat.SHORT, DateFormat.SHORT) }

    fun persist(next: List<GuestNote>) {
        notes = next
        val version = ++generation
        saving = true
        failed = false
        // Queue before the screen can disappear. A reopen waits for the last encrypted write.
        scope.launch(start = CoroutineStart.UNDISPATCHED) {
            withContext(NonCancellable) {
                guestAccess.withLock {
                    if (version == generation) {
                        val success = withContext(Dispatchers.IO) {
                            runCatching { store.store(guestSlot, encodeGuestNotes(next)) }.isSuccess
                        }
                        if (version == generation) {
                            failed = !success
                            saving = false
                        }
                    }
                }
            }
        }
    }
    fun update(note: GuestNote) {
        persist(listOf(note.copy(updated = System.currentTimeMillis())) + notes.filterNot { it.id == note.id })
    }
    var searching by remember { mutableStateOf(false) }
    var naming by remember { mutableStateOf(false) }
    fun newNote() {
        val note = GuestNote()
        selected = note.id
        query = ""
        searching = false
        update(note)
    }
    fun back() {
        if (!failed) {
            if (current != null) { selected = null; naming = false } else { query = ""; searching = false }
        }
    }
    BackHandler(enabled = current != null || failed || searching) { back() }
    WorkspaceHeaderActions(
        items = if (current == null) listOf(
            "新しい会話" to { newNote() },
            "会話を検索" to { searching = true },
            "ログイン" to login,
        ) else listOf("会話名を編集" to { naming = true }, "会話を削除" to { if (!saving) deleting = current }),
        overrideTitle = current?.title?.ifBlank { "新しい会話" },
        dirty = saving || failed, onBack = ::back,
    )
    if (failed) {
        Row(Modifier.padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
            Text("保存できませんでした。", color = MaterialTheme.colorScheme.error)
            TextButton(onClick = { persist(notes) }) { Text("再試行") }
        }
    }
    if (current == null) {
        Reveal(searching) {
            OutlinedTextField(value = query, onValueChange = { query = it }, singleLine = true,
                label = { Text("会話名・原稿を検索") }, modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp),
                trailingIcon = { TextButton({ back() }) { Text("閉じる") } })
        }
        val visible = notes.filter { it.label.contains(query.trim(), true) || it.body.contains(query.trim(), true) }
        Box(Modifier.fillMaxSize()) {
            LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = 84.dp)) {
                if (visible.isEmpty()) item {
                    GuestEmpty(if (notes.isEmpty()) "下書きなし" else "該当する会話はありません")
                }
                items(visible, key = { it.id }) { note ->
                    Row(Modifier.fillMaxWidth().clickable { selected = note.id }.padding(start = 16.dp, end = 4.dp)
                        .heightIn(min = 64.dp), verticalAlignment = Alignment.CenterVertically) {
                        CompositionLocalProvider(LocalContentColor provides MaterialTheme.colorScheme.primary) { Mark("chat") }
                        Column(Modifier.weight(1f).padding(horizontal = 12.dp, vertical = 8.dp)) {
                            Text(note.label, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            Text(format.format(Date(note.updated)) + " · 下書き",
                                color = MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.bodySmall)
                        }
                        var menu by remember { mutableStateOf(false) }
                        Box {
                            IconButton({ menu = true }, Modifier.semantics { contentDescription = "会話の操作" }) { Text("⋮", fontSize = 24.sp) }
                            DropdownMenu(menu, { menu = false }) {
                                DropdownMenuItem({ Text("編集") }, onClick = { menu = false; selected = note.id })
                                DropdownMenuItem({ Text("削除") }, enabled = !saving, onClick = { menu = false; deleting = note })
                            }
                        }
                    }
                }
            }
            if (!searching) GuestCreate("新しい会話", ::newNote)
        }
    } else {
        key(current.id) {
            Column(Modifier.fillMaxSize()) {
                Row(Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surface)
                    .padding(horizontal = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text("ローカル", style = MaterialTheme.typography.labelMedium)
                    Spacer(Modifier.weight(1f))
                    TextButton({ naming = !naming }) { Text(if (naming) "閉じる" else "会話名を編集") }
                }
                if (naming) OutlinedTextField(value = current.title, onValueChange = { update(current.copy(title = it)) },
                    label = { Text("会話名") }, singleLine = true, modifier = Modifier.fillMaxWidth().padding(12.dp))
                Spacer(Modifier.weight(1f))
                Surface(Modifier.fillMaxWidth().padding(horizontal = 10.dp, vertical = 12.dp),
                    shape = RoundedCornerShape(16.dp), color = MaterialTheme.colorScheme.surface,
                    border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline)) {
                    Column {
                        BasicTextField(value = current.body, onValueChange = { update(current.copy(body = it)) },
                            modifier = Modifier.fillMaxWidth().heightIn(min = 54.dp).padding(12.dp)
                                .semantics { contentDescription = "メッセージの下書き" },
                            maxLines = 7, cursorBrush = SolidColor(MaterialTheme.colorScheme.primary),
                            textStyle = MaterialTheme.typography.bodyLarge.copy(color = MaterialTheme.colorScheme.onSurface),
                            decorationBox = { input ->
                                Box {
                                    if (current.body.isEmpty()) Text("メッセージの下書き",
                                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                                    input()
                                }
                            })
                        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                        Row(Modifier.fillMaxWidth().padding(horizontal = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                            Text(if (failed) "未保存" else if (saving) "保存中…" else "端末に保存済み",
                                style = MaterialTheme.typography.bodySmall, modifier = Modifier.weight(1f))
                            TextButton(onClick = { back() }, enabled = !saving && !failed) { Text("完了") }
                        }
                    }
                }
            }
        }
    }
    deleting?.let { target ->
        AlertDialog(onDismissRequest = { deleting = null }, title = { Text("会話を削除しますか？") },
            text = { Text(target.label, maxLines = 3, overflow = TextOverflow.Ellipsis) },
            confirmButton = {
                TextButton(onClick = {
                    persist(notes.filterNot { it.id == target.id })
                    deleting = null
                    naming = false
                    selected = null
                }) { Text("削除") }
            },
            dismissButton = { TextButton(onClick = { deleting = null }) { Text("キャンセル") } })
    }
}

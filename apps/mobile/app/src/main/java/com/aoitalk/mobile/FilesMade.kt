package com.aoitalk.mobile

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.grid.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.work.Made
import com.aoitalk.mobile.work.MadeChip
import com.aoitalk.mobile.work.MadeList
import com.aoitalk.mobile.work.MadePreview
import com.aoitalk.mobile.work.WorkStore

internal fun fileSections(work: Boolean) = linkedMapOf("filer" to "ファイル", "filer/photos" to "写真").apply {
    if (work) put("filer/made", "作った物")
}

internal fun Made.destination() = "work/$chatId" + (messageId?.let { "/$it" } ?: "")

internal fun madeMatches(item: Made, chat: String, person: String, search: String) =
    (chat.isEmpty() || item.chatId == chat) && (person.isEmpty() || item.handle == person) &&
        listOf(item.title, item.summary, item.path, item.chatTitle, item.handle).any { it?.contains(search, true) == true }

internal suspend fun madeRows(load: suspend (String?) -> MadeList): List<Made> {
    val items = linkedMapOf<String, Made>()
    var before: String? = null
    while (true) {
        val page = load(before)
        val previous = items.size
        page.made.forEach { items[it.id] = it }
        if (!page.more) return items.values.toList()
        if (items.size == previous) throw ProtocolError()
        before = page.made.last().id
    }
}

@Composable
internal fun MadeShelf(store: WorkStore, open: (String) -> Unit) {
    val online by store.online.collectAsStateWithLifecycle()
    val state by store.state.collectAsStateWithLifecycle()
    var rows by remember(store) { mutableStateOf<List<Made>>(emptyList()) }
    var revision by remember(store) { mutableIntStateOf(0) }
    var loading by remember(store) { mutableStateOf(online) }
    var preview by remember(store) { mutableStateOf<Made?>(null) }
    var error by remember(store) { mutableStateOf<String?>(null) }
    var query by rememberSaveable { mutableStateOf("") }
    var chat by rememberSaveable { mutableStateOf("") }
    var person by rememberSaveable { mutableStateOf("") }
    LaunchedEffect(store) { store.changes.collect { if (it.made != null) revision++ } }
    LaunchedEffect(store, online, state.connected, revision) {
        if (!online) return@LaunchedEffect
        loading = true
        error = null
        try {
            rows = madeRows { before -> store.api.made(before = before, limit = 200) }
            if (rows.none { it.chatId == chat }) chat = ""
            if (rows.none { it.handle == person }) person = ""
        } catch (e: kotlinx.coroutines.CancellationException) {
            throw e
        } catch (e: Exception) {
            if (e is RequestError && deniesAccess(e)) {
                rows = emptyList()
                preview = null
            }
            error = failureMessage(e)
        } finally {
            loading = false
        }
    }
    val chats = remember(rows) {
        val unique = rows.distinctBy { it.chatId }
        val names = unique.groupingBy { it.chatTitle }.eachCount()
        unique.map { it.chatId to if (names[it.chatTitle] == 1) it.chatTitle else "${it.chatTitle} · ${it.chatId.take(8)}" }
    }
    val people = remember(rows) { rows.map { it.handle }.filter(String::isNotBlank).distinct().map { it to it } }
    val visible = remember(rows, query, chat, person) { rows.filter { madeMatches(it, chat, person, query.trim()) } }
    LazyVerticalGrid(GridCells.Adaptive(300.dp), Modifier.fillMaxSize().imePadding(),
        contentPadding = PaddingValues(horizontal = 12.dp), horizontalArrangement = Arrangement.spacedBy(16.dp)) {
        item(span = { GridItemSpan(maxLineSpan) }) {
            Column {
                TextFieldLine("作った物を検索", query, { query = it })
                Row {
                    Box(Modifier.weight(1f)) { OptionPicker("チャット", chat, listOf("" to "すべて") + chats) { chat = it } }
                    Box(Modifier.weight(1f)) { OptionPicker("担当", person, listOf("" to "全員") + people) { person = it } }
                }
                if (loading) LinearProgressIndicator(Modifier.fillMaxWidth())
                if (!online) Notice(if (rows.isEmpty()) "オフライン" else "オフライン・前回の内容")
                error?.let {
                    Notice(it)
                    if (rows.isNotEmpty()) Notice("前回の内容です。")
                    TextButton({ revision++ }, enabled = online) { Text("再試行") }
                }
                if (online && !loading && error == null && visible.isEmpty())
                    Notice(if (rows.isEmpty()) "作った物はまだありません。" else "条件に合う物はありません。")
            }
        }
        items(visible, key = { it.id }) { item ->
            Column(Modifier.fillMaxWidth().padding(top = 8.dp)) {
                MadeChip(store.api, item) { preview = item }
                if (item.summary.isNotBlank()) Text(item.summary, maxLines = 2, overflow = TextOverflow.Ellipsis,
                    style = MaterialTheme.typography.bodyMedium)
                Row(verticalAlignment = Alignment.CenterVertically) {
                    val info = listOf(item.handle, item.chatTitle, "第${item.version}版").filter(String::isNotBlank).joinToString(" · ")
                    Text(info, Modifier.weight(1f), maxLines = 2, overflow = TextOverflow.Ellipsis,
                        color = MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.bodySmall)
                    TextButton({ open(item.destination()) }) { Text("チャットへ") }
                }
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            }
        }
    }
    preview?.let { MadePreview(store, it, { preview = null }, open) }
}

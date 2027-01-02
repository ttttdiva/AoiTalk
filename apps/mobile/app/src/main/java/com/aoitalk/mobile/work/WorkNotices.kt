package com.aoitalk.mobile.work

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import com.aoitalk.mobile.chat.Note
import com.aoitalk.mobile.chat.Notice
import com.aoitalk.mobile.chat.messageTime

// Keep the original indices for deep links, page cursors and the unread boundary.
internal fun timelineRows(messages: List<ChatMessage>, boundary: String?): List<IntRange> = buildList {
    var start = 0
    for (i in 1 until messages.size) {
        val previous = messages[i - 1]
        val next = messages[i]
        // A worker may finish its turn by repeating the question it just posted.
        if (previous.id != boundary && previous.kind == "ask" && next.kind == "say" &&
            previous.by == next.by && previous.text.trim() == next.text.trim() &&
            next.refs.isEmpty() && next.attachments.isEmpty() && next.made.isEmpty() && next.replyTo == null) continue
        if (previous.id != boundary && previous.kind == next.kind &&
            (next.kind == "record" || (next.kind == "note" && previous.by == next.by && previous.text == next.text))) continue
        add(start until i)
        start = i
    }
    if (start < messages.size) add(start..messages.lastIndex)
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun WorkNotices(store: WorkStore, room: ChatDetail, messages: List<ChatMessage>) {
    var expanded by rememberSaveable { mutableStateOf(false) }
    val first = messages.first()
    val title = if (first.kind == "record") "作業の記録" else named(safeNotice(first.text), room.membersFull)
    Row(Modifier.fillMaxWidth().clickable(role = Role.Button, onClickLabel = "記録を見る") { expanded = true }
        .heightIn(min = 48.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(title, Modifier.weight(1f), style = MaterialTheme.typography.bodySmall,
            maxLines = 1, overflow = TextOverflow.Ellipsis, color = MaterialTheme.colorScheme.onSurfaceVariant)
        if (messages.size > 1) Note("${messages.size}件")
        Mark("more")
    }
    if (!expanded) return
    val turns = remember { mutableStateMapOf<String, DidTurn>() }
    ModalBottomSheet({ expanded = false }, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)) {
        Row(Modifier.padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(if (first.kind == "record") title else "お知らせ", Modifier.weight(1f), style = MaterialTheme.typography.titleSmall)
            TextButton({ expanded = false }) { Text("閉じる") }
        }
        LazyColumn(Modifier.fillMaxWidth(), contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            messages.forEach { message ->
                item(key = message.id) {
                    Note(listOf(messageTime(message.at),
                        room.membersFull.find { it.id == message.by }?.displayName ?: message.handle).filter(String::isNotBlank).joinToString("　"))
                }
                recordText(if (message.kind == "record") message.text else named(safeNotice(message.text), room.membersFull))
                val run = message.runId
                if (run != null && message.kind == "note") {
                    val turn = turns[run]
                    if (turn == null) item(key = "load:${message.id}") { LoadTurn(store, room.id, run) { turns[run] = it } }
                    else {
                        turn.reason?.let { item { Note(safeNotice(it)) } }
                        val lines = turn.lines.filter { it.kind == "say" && it.what.isNotBlank() }
                        if (lines.isEmpty()) item { Note("途中の文はありません") }
                        else lines.forEach { recordText(it.what) }
                    }
                }
            }
        }
    }
}

// A migrated record or interrupted answer may be tens of thousands of characters.
private const val PART = 1600

internal fun recordPart(text: String, index: Int): String {
    fun boundary(at: Int): Int {
        if (at >= text.length) return text.length
        if (at == 0) return 0
        for (i in at - 1 downTo at - 160) if (text[i] == '\n') return i + 1
        return if (text[at].isLowSurrogate()) at + 1 else at
    }
    return text.substring(boundary(index * PART), boundary((index + 1) * PART))
}

private fun LazyListScope.recordText(text: String) {
    items((text.length + PART - 1) / PART) { index ->
        Text(recordPart(text, index), style = MaterialTheme.typography.bodyMedium)
    }
}

@Composable
private fun LoadTurn(store: WorkStore, chat: String, runId: String, loaded: (DidTurn) -> Unit) {
    val online by store.online.collectAsStateWithLifecycle()
    val action = rememberAction(runId)
    fun load() = action.run {
        val turn = store.api.did(chat, runId = runId).turns.firstOrNull { it.runId == runId }
        if (turn == null) action.message = "作業の記録が見つかりません" else loaded(turn)
    }
    LaunchedEffect(runId, online) { if (online) load() }
    if (!online) Note("オフライン")
    else {
        if (action.message == null) LinearProgressIndicator(Modifier.fillMaxWidth())
        Notice(action.message?.let(::safeNotice), ::load)
    }
}

@Composable
internal fun FolderAnswer(store: WorkStore, enabled: Boolean, answer: (String) -> Unit) {
    var folder by rememberSaveable { mutableStateOf("") }
    val action = rememberAction(store)
    FolderField(store, folder) { folder = it; action.message = null }
    ActionStatus(action)
    Button({
        val requested = folder.trim()
        action.run {
            val checked = store.api.checkFolder(requested)
            if (requested == folder.trim()) answer(checked)
        }
    }, enabled = enabled && !action.busy && folder.isNotBlank()) { Text("ここで続ける") }
}

@Composable
internal fun WorkProgress(store: WorkStore, room: ChatDetail, online: Boolean, paused: Boolean) {
    if (paused) PauseNotice(store)
    room.membersFull.forEach { member ->
        if (member.state == "running") member.doing?.let { Note("${member.displayName}　${safeNotice(it)}") }
    }
    val waiting = room.membersFull.filter { it.state == "waiting" }
    waiting.forEach { member ->
        key(member.id) {
            val reason = member.error ?: room.error ?: "担当の空きを待っています。"
            Note(if (member.handle == "担当") safeNotice(reason) else "${member.displayName}　${safeNotice(reason)}")
            if (!paused) messageTime(member.waitsUntil).takeIf { it.isNotBlank() }?.let { Note("${it}に再試行します") }
            if (member.kind != "window") ChangeWorker(store, room.id, member, online)
        }
    }
    if (!paused && waiting.isEmpty() && room.asksOpen.isEmpty()) {
        when (room.status) {
            "queued" -> Note(room.error?.let(::safeNotice) ?: "担当待ち")
            "blocked", "failed" -> {
                Note(safeNotice(room.error?.takeIf { it.isNotBlank() } ?: room.line.ifBlank { "止まっています" }))
                val action = rememberAction(room.id)
                ActionStatus(action)
                TextButton({ action.run { store.api.again(room.id); store.refresh() } },
                    enabled = online && !action.busy) { Text("続ける") }
            }
        }
    }
}

@Composable
private fun ChangeWorker(store: WorkStore, chat: String, member: ChatMember, online: Boolean) {
    var edit by rememberSaveable { mutableStateOf(false) }
    var who by rememberSaveable(member.assignee) { mutableStateOf(member.assignee) }
    var model by rememberSaveable(member.wantedModel) { mutableStateOf(member.wantedModel) }
    val action = rememberAction(member.id)
    TextButton({ edit = !edit }, enabled = online && !action.busy) { Text(if (edit) "やめる" else "ほかの担当に替える") }
    if (edit) {
        WorkerPicker(store, who, model) { worker, selected -> who = worker; model = selected }
        ActionStatus(action)
        Button({
            action.run {
                store.api.member(chat, member.id, MemberPatch(assignee = who.orEmpty(), model = model))
                edit = false
                store.refresh()
            }
        }, enabled = online && !action.busy && (who == null && model == null ||
            who != member.assignee || model != member.wantedModel)) {
            Text(if (who == null && model == null) "自動で選び直す" else "交代する")
        }
    }
}

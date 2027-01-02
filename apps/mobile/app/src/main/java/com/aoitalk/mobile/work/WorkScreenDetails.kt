package com.aoitalk.mobile.work

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import com.aoitalk.mobile.chat.Note
import com.aoitalk.mobile.chat.dateTime
import com.aoitalk.mobile.chat.timeOf
import java.time.Duration

@Composable
internal fun WorkerPicker(store: WorkStore, who: String?, model: String?, choose: (String?, String?) -> Unit) {
    var choices by remember(store) { mutableStateOf<ChatChoices?>(null) }
    val action = rememberAction(store)
    LaunchedEffect(action.revision) { action.run { choices = store.api.choices() } }
    ActionStatus(action)
    if (action.message != null) TextButton({ action.refresh() }) { Text("再読み込み") }
    choices?.let { options ->
        for ((label, list) in listOf("担当" to options.members, "モデル" to options.models)) {
            Text(label, style = MaterialTheme.typography.labelLarge)
            Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                val worker = label == "担当"
                val value = if (worker) who else model
                FilterChip(value == null, { choose(if (worker) null else who, null) }, { Text("自動") })
                list.filter { !it.disabled || it.id == value }.forEach { option ->
                    FilterChip(option.id == value, { if (worker) choose(option.id, null) else choose(who, option.id) },
                        { Text(if (option.disabled) option.label.modelLabel(true) else
                            listOfNotNull(option.label, option.off?.let(::safeNotice), option.backAt?.let { workTime(it) + " から" }).joinToString("　")) },
                        enabled = !option.disabled && option.off == null)
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun Details(store: WorkStore, room: ChatDetail, focus: String?, close: () -> Unit, open: (String) -> Unit, show: (Made) -> Unit) {
    var title by remember(room.id) { mutableStateOf(room.title) }
    var text by remember { mutableStateOf("") }
    var replaces by remember { mutableStateOf<ChatDecision?>(null) }
    var selected by remember { mutableStateOf(focus) }
    val index = room.membersFull.indexOfFirst { it.id == focus }
    val scroll = rememberLazyListState(if (index < 0) 0 else 2 + room.decisions.size + index)
    var confirm by remember { mutableStateOf(false) }
    val online by store.online.collectAsStateWithLifecycle()
    val action = rememberAction(room.id)
    val enabled = online && !action.busy
    fun change(block: suspend WorkApi.() -> Unit) = action.run { store.api.block(); store.refresh() }
    ModalBottomSheet(close, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)) {
        Column(Modifier.imePadding().padding(horizontal = 16.dp)) {
            ActionStatus(action)
            LazyColumn(state = scroll, verticalArrangement = Arrangement.spacedBy(6.dp)) {
                item {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        OutlinedTextField(title, { title = it.take(255) }, Modifier.weight(1f), singleLine = true, label = { Text("題名") })
                        if (title != room.title) TextButton({ change { patch(room.id, ChatPatch(title = title)) } },
                            enabled = enabled && title.isNotBlank()) { Text("保存") }
                    }
                    Row(Modifier.horizontalScroll(rememberScrollState())) {
                        room.taskId?.let { TextButton({ close(); open("tasks/$it") }) { Text("タスク") } }
                        TextButton({ change { patch(room.id, ChatPatch(pinned = !room.pinned)) } }, enabled = enabled) {
                            Text(if (room.pinned) "ピンを外す" else "ピン留め")
                        }
                        if (room.status in listOf("done", "failed", "cancelled") || room.status == "blocked" && room.asksOpen.isEmpty()) {
                            TextButton({ change { again(room.id) } }, enabled = enabled) { Text("続ける") }
                        } else TextButton({ confirm = true }, enabled = enabled) { Text("全員を止める") }
                    }
                    room.error?.let { Text(safeNotice(it), color = MaterialTheme.colorScheme.error) }
                    listOfNotNull(room.folder, room.branch).forEach { Note(it) }
                    Heading("決まったこと　${room.decisions.size}")
                }
                items(room.decisions, key = { it.id }) { decision ->
                    Text(decision.text)
                    Row {
                        TextButton({ text = decision.text; replaces = decision }, enabled = enabled) { Text("差し替え") }
                        TextButton({ change { undecide(room.id, decision.id) } }, enabled = enabled) { Text("取り消す") }
                    }
                }
                item {
                    OutlinedTextField(text, { text = it.take(4000) }, Modifier.fillMaxWidth(), maxLines = 5,
                        label = { Text(if (replaces == null) "新しく決める" else "差し替える内容") })
                    if (text.isNotBlank() || replaces != null) {
                        Row {
                            TextButton({ change {
                                decide(room.id, DecisionIn(text, replaces?.refs.orEmpty(), replaces?.id))
                                text = ""; replaces = null
                            } }, enabled = enabled && text.isNotBlank()) { Text(if (replaces == null) "追加" else "差し替える") }
                            TextButton({ text = ""; replaces = null }) { Text("やめる") }
                        }
                    }
                    Heading("担当")
                }
                items(room.membersFull, key = { it.id }) { member ->
                    Row(Modifier.fillMaxWidth().clickable { selected = if (selected == member.id) null else member.id }
                        .padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Face(member.handle, memberMark(member.state, member.error), logo = member.logo, name = member.displayName)
                        Column(Modifier.weight(1f)) {
                            Text(member.displayName + if (member.lead) "　責任者" else "")
                            listOfNotNull(member.purpose.ifBlank { null }, member.doing, member.waitsUntil?.let { workTime(it) + " から" }).forEach { Note(it) }
                        }
                        memberMark(member.state, member.error).let { StateMark(it, statusLabel(it)) }
                    }
                    if (selected == member.id) MemberDetails(store, room.id, member, enabled, { close(); open("tasks/$it") }) { patch ->
                        change { member(room.id, member.id, patch) }
                    }
                }
                item { Heading("作った物　${room.made.size}") }
                items(room.made, key = { it.id }) { made ->
                    MadeChip(store.api, made) { close(); show(made) }
                    if (made.summary.isNotBlank()) Note(made.summary)
                }
            }
        }
    }
    if (confirm) AlertDialog({ confirm = false }, title = { Text("全員を止めますか？") },
        confirmButton = { TextButton({ confirm = false; change { stop(room.id) } }, enabled = enabled) { Text("止める") } },
        dismissButton = { TextButton({ confirm = false }) { Text("戻る") } })
}

@Composable
private fun MemberDetails(store: WorkStore, id: String, member: ChatMember, enabled: Boolean, task: (String) -> Unit, patch: (MemberPatch) -> Unit) {
    member.model?.takeIf { it.isNotBlank() && member.kind == "aoidots" }?.let { Note("モデル　$it") }
    member.chosenBy?.takeIf(String::isNotBlank)?.let { Note("選んだ理由　${safeNotice(it)}") }
    member.passedOver.forEach { Note("${it.name}　${safeNotice(it.reason)}") }
    listOfNotNull(member.error?.let(::safeNotice), member.folder, member.branch).forEach { Note(it) }
    var edit by remember { mutableStateOf(false) }
    var who by remember(member.assignee) { mutableStateOf(member.assignee) }
    var model by remember(member.wantedModel) { mutableStateOf(member.wantedModel) }
    var purpose by remember { mutableStateOf(member.purpose) }
    Row(Modifier.horizontalScroll(rememberScrollState())) {
        if (member.state == "stopped") TextButton({ patch(MemberPatch(state = "resting")) }, enabled = enabled) { Text("続ける") }
        else {
            if (member.state != "resting") TextButton({ patch(MemberPatch(state = "resting")) }, enabled = enabled) { Text("休ませる") }
            TextButton({ patch(MemberPatch(state = "stopped")) }, enabled = enabled) { Text("止める") }
        }
        TextButton({ edit = !edit }) { Text("替える") }
        if (!member.lead) TextButton({ patch(MemberPatch(lead = true)) }, enabled = enabled) { Text("責任者にする") }
    }
    if (edit) {
        WorkerPicker(store, who, model) { worker, value -> who = worker; model = value }
        OutlinedTextField(purpose, { purpose = it.take(1000) }, label = { Text("受け持ち") })
        val changed = who != member.assignee || model != member.wantedModel
        TextButton({
            patch(if (changed) MemberPatch(who.orEmpty(), model, purpose) else MemberPatch(purpose = purpose))
            edit = false
        }, enabled = enabled && (changed || purpose != member.purpose)) { Text("変更する") }
    }
    MemberHistory(store, id, member, task)
}

internal fun DidTurn.measurements(): String {
    val start = timeOf(startedAt)
    val end = timeOf(endedAt)
    val elapsed = if (start != null && end != null && end >= start) {
        val seconds = Duration.between(start, end).seconds
        when {
            seconds == 0L -> "1秒未満"
            seconds < 60 -> "${seconds}秒"
            else -> "${seconds / 60}分${seconds % 60}秒"
        }
    } else null
    return (listOfNotNull(elapsed) + usage).filter(String::isNotBlank).joinToString("　")
}

@Composable
private fun MemberHistory(store: WorkStore, id: String, member: ChatMember, task: (String) -> Unit) {
    val online by store.online.collectAsStateWithLifecycle()
    val action = rememberAction(member.id)
    var first by remember { mutableStateOf<DidList?>(null) }
    var turns by remember { mutableStateOf(emptyList<DidTurn>()) }
    var more by remember { mutableStateOf(false) }
    var cursor by remember { mutableStateOf<String?>(null) }
    fun load(before: String?) = action.run {
        cursor = before
        val page = store.api.did(id, member.id, before = before)
        if (before == null) first = page
        if (before != null || turns.isEmpty()) more = page.more && page.turns.isNotEmpty() && page.turns.last().runId != before
        turns = (if (before == null) page.turns + turns else turns + page.turns).distinctBy { it.runId }
    }
    LaunchedEffect(online, member.runId, member.turns) { if (online) load(null) }
    if (first == null && !online) Note("オフライン")
    first?.takeIf { it.hasReferences }?.let { page ->
        Heading("この仕事の資料と道具")
        if (page.skills.isNotEmpty()) Note("渡したスキル　" + page.skills.joinToString("、"))
        if (page.learned.isNotEmpty()) Note("残したスキル　" + page.learned.joinToString("、"))
        if (page.lentTools.isNotEmpty()) Note("貸した道具　" + page.lentTools.joinToString("、"))
        if (page.memories.isNotEmpty()) {
            Text("渡した記憶", style = MaterialTheme.typography.labelLarge)
            page.memories.forEach { memory ->
                var expanded by remember(memory) { mutableStateOf(false) }
                TextButton({ expanded = !expanded }) { Text(memory.label.ifBlank { "記憶を読む" }) }
                if (expanded) Note(memory.text)
            }
        }
        page.relatedTasks.forEach { (key, title) ->
            TextButton({ task(key) }) { Text("関連するタスク　$title") }
        }
    }
    if (turns.isNotEmpty()) Heading("担当がしたこと")
    turns.forEach { turn ->
        Text(listOfNotNull(dateTime(turn.startedAt), turn.model).joinToString("　"))
        turn.measurements().takeIf(String::isNotEmpty)?.let { Note(it) }
        turn.reason?.let { Note(safeNotice(it)) }
        val lines = turn.lines.filter { it.kind == "tool" || it.kind == "say" }
        if (lines.isNotEmpty()) {
            var expanded by remember(turn.runId) { mutableStateOf(false) }
            TextButton({ expanded = !expanded }) { Text(if (expanded) "記録を畳む" else "記録を開く") }
            if (expanded) lines.forEach { line ->
                val content = listOf(line.tool, line.what, line.result).filter(String::isNotBlank).joinToString("　")
                if (content.isNotBlank()) Note(if (line.ok) content else safeNotice(content))
            }
        }
    }
    ActionStatus(action)
    if (more || action.message != null) TextButton({
        load(if (action.message != null) cursor else turns.lastOrNull()?.runId)
    }, enabled = online && !action.busy) {
        Text(if (action.message != null) "再読み込み" else "前の記録")
    }
}

package com.aoitalk.mobile

import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.docs.ClipScreen
import com.aoitalk.mobile.work.*
import java.util.UUID
import org.json.JSONObject

internal class WorkLinks(val store: WorkStore?, val open: (String) -> Unit)
internal val LocalWorkLinks = compositionLocalOf<WorkLinks> { error("画面の移動先がありません") }

internal val taskSections = linkedMapOf("tasks" to "一覧", "calendar" to "カレンダー",
    "projects" to "プロジェクト", "reports" to "レポート")
internal val docSections = linkedMapOf("docs" to "項目", "memory" to "記憶", "clip" to "クリップ")

@Composable
internal fun WorkspaceSections(page: String, client: MobileClient, open: (String) -> Unit) {
    when (workspaceTab(page)) {
        "apps" -> WorkspaceSwitch(page, LocalWorkLinks.current.store != null, open)
        "tasks" -> SectionTabs(page, taskSections, open)
        "docs" -> {
            var clip by rememberSaveable { mutableStateOf(false) }
            SectionTabs(if (clip) "clip" else page, docSections) {
                if (it == "clip") clip = true else open(it)
            }
            if (clip) ClipScreen(client, null, { clip = false }) {
                clip = false
                open("docs/$it/personal")
            }
        }
    }
}

@Composable
internal fun SectionTabs(selected: String, tabs: Map<String, String>, open: (String) -> Unit) {
    val scroll = rememberScrollState()
    LaunchedEffect(selected, scroll.maxValue) {
        if (selected == tabs.keys.last()) scroll.scrollTo(scroll.maxValue)
    }
    Row(Modifier.fillMaxWidth().horizontalScroll(scroll).padding(horizontal = 8.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        tabs.forEach { (route, name) ->
            FilterChip(selected == route, { if (route != selected) open(route) }, { Text(name) })
        }
    }
}

internal fun workRef(kind: String, id: String, title: String, content: String?): Ref {
    val field = when (kind) {
        "task" -> "task_id"
        "doc" -> "node_id"
        else -> error("参照できない項目です")
    }
    return Ref(JSONObject().put("kind", kind).put(field, id)
        .put("label", title.ifBlank { "無題" }.take(300))
        .put("quote", listOfNotNull(title, content).distinct().joinToString("\n").take(8000)))
}

@Composable
internal fun AskAbout(ref: Ref, project: String?, close: () -> Unit) {
    val links = LocalWorkLinks.current
    val store = links.store ?: return
    val online by store.online.collectAsStateWithLifecycle()
    val action = rememberAction(store, ref.taskId, ref.nodeId)
    var text by rememberSaveable { mutableStateOf("") }
    var assignee by rememberSaveable { mutableStateOf("") }
    val request = rememberSaveable(text, assignee) { UUID.randomUUID().toString() }
    AlertDialog(onDismissRequest = { if (!action.busy) close() },
        title = { Text(ref.label, maxLines = 2, overflow = TextOverflow.Ellipsis) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                OutlinedTextField(text, { text = it }, Modifier.fillMaxWidth(), enabled = !action.busy,
                    label = { Text(if (ref.taskId != null) "追加の条件（任意）" else "直してほしいこと・質問") },
                    minLines = 3, maxLines = 6)
                if (!online) Notice("接続が戻ると送れます。")
                else if (!action.busy) Load(store, fetch = { store.api.choices() }) { choices ->
                    val available = choices.members.filter { it.id == assignee || !it.disabled && it.off == null }
                    OptionPicker("担当", assignee, listOf("" to "おまかせ") + available.map {
                        it.id to it.label.ifBlank { it.handle }.modelLabel(it.disabled)
                    }) { assignee = it }
                }
                ActionStatus(action)
            }
        },
        confirmButton = {
            TextButton({
                action.run {
                    val chat = store.api.start(ChatStart(text, request, taskId = ref.taskId,
                        projectId = project, refs = listOf(ref), assignee = assignee.ifBlank { null }))
                    store.refresh()
                    close()
                    links.open("work/${chat.id}")
                }
            }, enabled = online && !action.busy && (ref.taskId != null || text.isNotBlank())) {
                Text(if (action.busy) "送信中…" else "チャットで頼む")
            }
        },
        dismissButton = { TextButton(close, enabled = !action.busy) { Text("キャンセル") } })
}

@Composable
internal fun TaskChats(id: String, task: JSONObject, open: (String) -> Unit) {
    if (LocalWorkLinks.current.store == null) return
    var asking by rememberSaveable(id) { mutableStateOf(false) }
    OutlinedButton({ asking = true }) { Text("チャットで頼む") }
    if (asking) AskAbout(workRef("task", id, task.label("title"), task.stringOrNull("description")),
        task.stringOrNull("project_id")) { asking = false }
    RelatedChats(taskId = id, open = open)
}

internal suspend fun relatedRows(fetch: suspend (String?) -> ChatList): List<ChatRow> {
    val rows = linkedMapOf<String, ChatRow>()
    var before: String? = null
    do {
        val page = fetch(before)
        val size = rows.size
        page.chats.forEach { rows.putIfAbsent(it.id, it) }
        if (!page.more) return rows.values.toList()
        if (size == rows.size) throw ProtocolError()
        before = page.chats.last().id
    } while (true)
}

@Composable
internal fun RelatedChats(taskId: String? = null, projectId: String? = null, open: (String) -> Unit) {
    val store = LocalWorkLinks.current.store ?: return
    val online by store.online.collectAsStateWithLifecycle()
    val state by store.state.collectAsStateWithLifecycle()
    var count by rememberSaveable(taskId, projectId) { mutableIntStateOf(3) }
    var revision by remember(store, taskId, projectId) { mutableIntStateOf(0) }
    var known by remember(store, taskId, projectId) { mutableStateOf(emptySet<String>()) }
    LaunchedEffect(store, taskId, projectId) {
        store.changes.collect { event ->
            val row = event.chat
            val matches = row != null && (if (taskId != null) row.taskId == taskId else row.projectId == projectId)
            if (matches || (event.type in setOf("chat.message", "chat.gone", "chat.changed") && event.chatId?.let(known::contains) == true)) {
                revision++
            }
        }
    }
    Load(store, taskId, projectId, online, state.connected, revision, if (online) null else state.list, fetch = {
        if (!online) state.list?.chats.orEmpty().filter {
            if (taskId != null) it.taskId == taskId else it.projectId == projectId
        } else relatedRows { before ->
            store.api.chats(taskId = taskId, projectId = projectId, before = before, limit = 300)
        }
    }) { rows ->
        LaunchedEffect(rows) { known = rows.mapTo(mutableSetOf()) { it.id } }
        OfflineHint(!online)
        if (rows.isEmpty()) Notice(if (online) "関連するチャットはありません。" else "保存済みのチャットはありません。")
        rows.take(count).forEach { row ->
            val people = row.members.joinToString("、") { it.label.ifBlank { it.handle } }
            val hint = listOf(statusLabel(row.status, row.asks), people).filter(String::isNotBlank).joinToString(" · ")
            ItemRow(row.title, row.line, hint) { open(row.id) }
            if (taskId != null && online) key(row.id) {
                Load(store, row.id, row.updatedAt, revision, fetch = {
                    store.api.messages(row.id, limit = 1).messages
                }) { messages ->
                    messages.lastOrNull()?.text?.takeIf { it.isNotBlank() && it != row.line }?.let {
                        Text(it, style = MaterialTheme.typography.bodySmall, maxLines = 3, overflow = TextOverflow.Ellipsis)
                    }
                }
            }
        }
        if (rows.size > count) TextButton({ count += 10 }) { Text("さらに表示") }
    }
}

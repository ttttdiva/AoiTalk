package com.aoitalk.mobile.work

import android.content.Intent
import androidx.core.net.toUri
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.input.key.*
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import com.aoitalk.mobile.notifications.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.update
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import com.aoitalk.mobile.chat.Notice
import java.time.LocalDate
import java.time.YearMonth
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONObject

@Composable
private fun rememberReplyQueue(client: MobileClient): ReplyQueue? {
    val account by ChatJobs.active.collectAsStateWithLifecycle()
    val context = LocalContext.current.applicationContext
    return remember(client, account) {
        account?.takeIf { it.client === client }?.let { ChatReplies.queue(context, it) }
    }
}

@Composable
internal fun TodayScreen(store: WorkStore?, client: MobileClient, open: (String) -> Unit,
    queue: ReplyQueue? = rememberReplyQueue(client)) {
    if (store == null) {
        Agenda(client, open)
        return
    }
    val state by store.state.collectAsStateWithLifecycle()
    val online by store.online.collectAsStateWithLifecycle()
    val mine = queue?.let { box -> box.state.collectAsStateWithLifecycle().value.takeIf { it.owner == box.owner } }
        ?: ReplyState()
    val questions = remember(state.today, mine.answered) {
        state.asks.filterNot { ask -> mine.answered.any { it.id == ask.id && it.version > ask.version } }
    }
    val pull = rememberPullState()
    val project by client.projectId.collectAsStateWithLifecycle()
    val space by client.spaceId.collectAsStateWithLifecycle()
    val permission by client.permissionRevision.collectAsStateWithLifecycle()
    val version = LocalFilesState.current?.taskVersion ?: 0
    var day by remember { mutableStateOf(LocalDate.now()) }
    LaunchedEffect(client) {
        while (true) {
            val now = java.time.ZonedDateTime.now()
            day = now.toLocalDate()
            delay(java.time.Duration.between(now, day.plusDays(1).atStartOfDay(now.zone)).toMillis().coerceAtLeast(1))
            store.refresh()
        }
    }
    var reload by remember { mutableIntStateOf(0) }
    var agenda by remember(client, project, space, day, permission) { mutableStateOf<CalendarSnapshot?>(null) }
    var error by remember(client) { mutableStateOf<String?>(null) }
    var fetching by remember { mutableStateOf(false) }
    val cache = remember(client, reload) { CalendarSnapshotCache() }
    LaunchedEffect(cache, project, space, day, permission, online, version) {
        fetching = true
        error = null
        try {
            loadCalendarMonth(client, cache, YearMonth.from(day), mobilePeriodFilter(project, space), permission,
                version, online, null, onSnapshot = { agenda = it }, onCacheUpdated = {}, onFetchingChange = {},
                onFailure = { error = it }, onClear = { agenda = null })
        } catch (e: Exception) {
            if (e is CancellationException) throw e
            error = failureMessage(e)
        } finally {
            fetching = false
            if (!store.state.value.loading) pull.stop()
        }
    }
    LaunchedEffect(state.loading, fetching) { pull.loadBusy(state.loading || fetching) }
    val today = state.today
    var expanded by rememberSaveable { mutableStateOf(false) }
    val reports = today?.look.orEmpty()
    val visible = visibleReports(reports, expanded)
    val entries = agenda?.entries?.get(day).orEmpty()
    val undone = remember(store) { mutableStateMapOf<String, Made>() }
    var preview by remember(store) { mutableStateOf<Made?>(null) }
    val action = rememberAction(store)
    fun update(block: suspend () -> Unit) = action.run {
        try { block() } finally { store.refresh() }
    }
    fun refresh() {
        if (!pull.start()) return
        reload++
        store.refresh()
        if (queue?.owner != null) ChatJobs.refresh.update { it + 1 }
    }
    TodayLayout(store, open, action, pull, ::refresh) {
        LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (today == null && online || state.error != null || mine.notice != null) item {
                if (today == null && online && state.loading) Quiet("今日の内容を読み込んでいます")
                Notice(state.error?.let(::safeNotice), ::refresh)
                Notice(mine.notice?.let(::safeNotice), { queue?.state?.update { it.copy(notice = null) }; refresh() })
                if (today == null && online && !state.loading && state.error == null) {
                    TextButton(::refresh) { Text("今日の内容を読み直す") }
                }
            }
            if (today != null) {
                if (questions.isNotEmpty()) item { Section("返事がいる", questions.size) }
                items(questions, key = { "ask:${it.id}" }) { ask ->
                    Question(store, ask, mine, online, open, queue)
                }
                items(mine.answered.filter { reply -> questions.none { it.id == reply.id } }, key = { "answer:${it.id}" }) { ask ->
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f).clickable { open(if (ask.place == "desk") "dots" else "work/${ask.chatId}") }
                            .heightIn(min = 48.dp), verticalArrangement = Arrangement.Center) {
                            Text(safeNotice(ask.question), style = MaterialTheme.typography.bodySmall, maxLines = 1,
                                color = MaterialTheme.colorScheme.onSurfaceVariant, overflow = TextOverflow.Ellipsis)
                            Text("回答済み　" + ask.answer.orEmpty(), style = MaterialTheme.typography.bodyMedium, maxLines = 2,
                                color = MaterialTheme.aoiColors.success, overflow = TextOverflow.Ellipsis)
                        }
                        TextButton({
                            update {
                                try {
                                    val latest = store.api.ask(ask.id)
                                    if (!latest.canReopen || latest.version != ask.version) throw RequestError(409)
                                    val reopened = store.api.reopen(ask.id)
                                    store.receive(JSONObject().put("type", "chat.ask").put("ask", reopened.json))
                                } catch (e: RequestError) {
                                    if (e.status !in setOf(400, 404, 409, 422)) throw e
                                    action.refresh("担当が読んだため取り消せません")
                                }
                                queue?.state?.update { s -> s.copy(answered = s.answered - ask) }
                            }
                        }, enabled = online && !action.busy) { Text("取り消す") }
                    }
                }
                if (reports.isNotEmpty()) item { Section("見てほしい", reports.size + today.lookMore) }
                items(visible, key = { "look:${it.chatId}" }, contentType = { "report" }) { look ->
                    Report(store, look, online && !action.busy, { open("work/${look.chatId}") }, { preview = it },
                        seen = {
                            update {
                                if (look.made.isEmpty()) store.api.patch(look.chatId, ChatPatch(read = true))
                                else look.made.forEach { store.api.seen(it.id) }
                            }
                        }) { made ->
                        if (made.canUndo && made.id !in undone) TextButton({
                            update {
                                val result = store.api.undo(made.id)
                                if (result.undoState == "undone") undone[made.id] = result
                                else action.refresh(result.undoError ?: "取り消しの結果を確認しています")
                            }
                        }, enabled = online && !action.busy) { Text("${made.title} を取り消す") }
                    }
                }
                if (reports.size > REPORT_LIMIT) item {
                    TextButton({ expanded = !expanded }) {
                        Text(if (expanded) "折りたたむ" else "あと${reports.size - REPORT_LIMIT}件を表示")
                    }
                }
                if (today.lookMore > 0 && visible.size == reports.size) item {
                    TextButton({ open("work") }) { Text("残り${today.lookMore}件をチャットで見る") }
                }
                items(undone.values.toList(), key = { "undo:${it.id}" }) { made ->
                    TextButton({
                        update {
                            val result = store.api.redo(made.id)
                            if (result.undoError == null) undone.remove(made.id) else action.refresh(result.undoError)
                        }
                    }, enabled = online && !action.busy) { Text("${made.title} を元に戻す") }
                }
                if (today.paused) item { PauseNotice(store) }
                if (today.running.isNotEmpty()) item { Section("動いている", today.running.size) }
                items(today.running, key = { "work:${it.id}" }) { WorkRow(it, open) }
                if (today.queued.isNotEmpty()) item { Section("待っている", today.queued.size) }
                items(today.queued, key = { "work:${it.id}" }) { WorkRow(it, open, today.paused) }
                if (today.failed.isNotEmpty()) item { Section("止まっている", today.failed.size) }
                items(today.failed, key = { "work:${it.id}" }) { row ->
                    WorkRow(row, open)
                    TextButton({ update { store.api.again(row.id) } },
                        enabled = online && !action.busy) { Text("続ける") }
                }
            }
            if (entries.isNotEmpty() || error != null || fetching && agenda == null || online && agenda?.offline == true) item {
                if (entries.isNotEmpty()) Section("予定と期限", entries.size)
                Notice(error?.let(::safeNotice), ::refresh)
                if (fetching && agenda == null) Quiet("予定を読み込んでいます")
                if (online && agenda?.offline == true) Quiet("端末に保存した予定です")
            }
            items(entries) { row ->
                val time = if (row.optBoolean("all_day")) "終日" else row.label("start_at", "end_at", "due_at")
                    .takeIf { it.length >= 16 }?.substring(11, 16)
                Panel {
                    ItemText(row.label("title"), listOfNotNull(time, row.stringOrNull("project_name")).joinToString(" · ")) {
                        open("tasks/${row.label("task_id", "id")}")
                    }
                }
            }
            if (today != null) {
                if (today.diary.isNotEmpty()) item { Section("AoiDotsの日記", today.diary.size) }
                if (!fetching && error == null && state.error == null && entries.isEmpty() && questions.isEmpty() &&
                    mine.answered.isEmpty() && undone.isEmpty() && !today.paused && reports.isEmpty() &&
                    today.running.isEmpty() && today.queued.isEmpty() && today.failed.isEmpty() && today.diary.isEmpty()) {
                    item { Quiet("今日の予定やお知らせはありません") }
                }
                items(today.diary, key = { "day:${it.id}" }) { entry ->
                    DiaryRow(store, entry, online, action.busy) {
                        update {
                            val result = store.api.undoEntry(entry.id)
                            action.refresh(result.error ?: if (result.effects.any { it.changedSince })
                                "その後に変更された所は残しました" else "元に戻しました")
                        }
                    }
                }
            }
        }
    }
    preview?.let { MadePreview(store, it, { preview = null; store.refresh() }, open) }
}

@Composable
private fun TodayLayout(store: WorkStore, open: (String) -> Unit, action: Action, pull: PullState,
    refresh: () -> Unit, content: @Composable () -> Unit) {
    val start = rememberAction(store)
    Column(Modifier.fillMaxSize().imePadding()) {
        PullRefresh(pull, refresh, Modifier.fillMaxWidth().weight(1f)) { content() }
        val draft = rememberDraft("today")
        if (action.busy) Quiet("更新しています")
        Notice(action.message?.let(::safeNotice), { action.message = null }, "閉じる", error = false)
        if (start.busy) Quiet("チャットを始めています")
        Notice(start.message?.let(::safeNotice), { start.message = null }, "閉じる")
        WorkComposer(store, null, draft, start.busy, today = true) {
            start.run {
                val created = store.api.start(ChatStart(draft.field.text, draft.request,
                    refs = draft.refs, attachments = draft.files))
                draft.clear()
                store.refresh()
                open("work/${created.id}")
            }
        }
    }
}

private const val REPORT_LIMIT = 5

internal fun visibleReports(rows: List<Look>, expanded: Boolean) =
    if (expanded || rows.size <= REPORT_LIMIT) rows else rows.take(REPORT_LIMIT)

internal fun Look.needsPreview() = made.any {
    it.kind == "diff" || it.kind == "screen" || it.kind == "image" || it.mime?.startsWith("image/") == true ||
        it.canUndo || it.undoState != null
}

@Composable
private fun Report(store: WorkStore, look: Look, enabled: Boolean, open: () -> Unit, preview: (Made) -> Unit,
    seen: () -> Unit, undo: @Composable (Made) -> Unit) {
    val summary = remember(look) {
        workSummary(look.summary).ifBlank {
            look.made.firstOrNull()?.let { workSummary(it.summary).ifBlank { it.title } }.orEmpty()
        }
    }
    val detailed = look.needsPreview()
    @Composable fun Heading() {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            val target = Modifier.weight(1f).clickable(onClick = open).heightIn(min = 48.dp)
            if (detailed || LocalDensity.current.fontScale > 1.3f) {
                Column(target, verticalArrangement = Arrangement.Center) {
                    Text(look.title, style = MaterialTheme.typography.titleSmall, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    if (summary.isNotBlank()) Text(summary, style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 2, overflow = TextOverflow.Ellipsis)
                }
            } else Row(target, verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(look.title, Modifier.weight(.45f, fill = false), style = MaterialTheme.typography.bodyMedium,
                    fontWeight = FontWeight.Medium, maxLines = 1, overflow = TextOverflow.Ellipsis)
                if (summary.isNotBlank()) Text(summary, Modifier.weight(.55f), style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
            if (!detailed && look.made.isNotEmpty()) {
                var menu by remember { mutableStateOf(false) }
                Box {
                    TextButton({ if (look.made.size == 1) preview(look.made.first()) else menu = true }) { Text("開く") }
                    DropdownMenu(menu, { menu = false }) {
                        look.made.forEach { made ->
                            DropdownMenuItem({ Text(made.title) }, { menu = false; preview(made) })
                        }
                    }
                }
            }
            TextButton(seen, enabled = enabled) { Text("見た") }
        }
        look.unsure?.takeIf { it.isNotBlank() }?.let { Quiet("未確認　${safeNotice(it)}") }
    }
    if (detailed) Panel {
        Heading()
        look.made.forEach { made ->
            MadeChip(store.api, made) { preview(made) }
            undo(made)
        }
    } else {
        Heading()
        HorizontalDivider()
    }
}

@Composable
private fun Panel(collapse: (() -> Unit)? = null, content: @Composable ColumnScope.() -> Unit) {
    if (collapse != null) BackHandler(onBack = collapse)
    val keys = Modifier.onPreviewKeyEvent {
        if (collapse != null && it.type == KeyEventType.KeyUp && it.key == Key.Escape) {
            collapse()
            true
        } else false
    }
    Surface(keys, shape = MaterialTheme.shapes.medium, color = MaterialTheme.colorScheme.surfaceContainerLow) {
        Column(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp), content = content)
    }
}

@Composable
private fun Section(title: String, count: Int) {
    Text("$title  $count", Modifier.padding(top = 8.dp).semantics { heading() },
        style = MaterialTheme.typography.labelLarge)
}

@Composable
private fun Quiet(text: String) {
    Text(text, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
}

@Composable
private fun ItemText(title: String, detail: String = "", expanded: Boolean = false, click: () -> Unit) {
    Column(Modifier.fillMaxWidth().clickable(onClick = click).heightIn(min = 48.dp).padding(vertical = 8.dp),
        verticalArrangement = Arrangement.Center) {
        Text(title, style = MaterialTheme.typography.bodyMedium, maxLines = if (expanded) Int.MAX_VALUE else 3,
            overflow = TextOverflow.Ellipsis)
        if (detail.isNotBlank()) Quiet(detail)
    }
}

@Composable
private fun Question(store: WorkStore, ask: Ask, replies: ReplyState, online: Boolean, open: (String) -> Unit,
    queue: ReplyQueue?) {
    var expanded by rememberSaveable(ask.version) { mutableStateOf(false) }
    val action = rememberAction(ask.id, ask.version)
    val waiting = ask.id in replies.waiting
    val haptic = LocalHapticFeedback.current
    fun submit(answer: AskAnswer) = action.run {
        if (queue != null && queue.submit(ask, answer)) haptic.performHapticFeedback(HapticFeedbackType.Confirm)
        else action.refresh("返事の状況を確認してください")
    }
    val context = LocalContext.current
    Panel(if (expanded) ({ expanded = false }) else null) {
        ItemText(safeNotice(ask.question), ask.chatTitle, expanded) { expanded = !expanded }
        if (waiting) {
            Quiet(if (online && replies.sending == ask.id) "送っています" else "つながったら送ります")
            if (replies.sending != ask.id) TextButton({
                action.run {
                    if (queue == null || !queue.cancel(ask)) action.refresh("送信済みか確認中です")
                }
            }) { Text("送信を取り消す") }
        } else {
            if (ask.about.isNotBlank()) Quiet(safeNotice(ask.about))
            val url = ask.url
            if (expanded && url != null && (url.startsWith("https://") || url.startsWith("http://"))) TextButton({
                action.run { context.startActivity(Intent(Intent.ACTION_VIEW, url.toUri())) }
            }) { Text("ログイン画面を開く") }
            if (ask.inline()) {
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    ask.choices.forEach { choice ->
                        FilledTonalButton({ submit(AskAnswer(ask.version, choice.id)) },
                            enabled = !action.busy && queue != null,
                            colors = if (choice.recommended) ButtonDefaults.buttonColors() else ButtonDefaults.filledTonalButtonColors()) {
                            Text(listOf(choice.label, choice.detail, if (choice.recommended) "おすすめ" else "")
                                .filter(String::isNotBlank).joinToString("　"))
                        }
                    }
                }
                if (ask.folder != null) {
                    FolderAnswer(store, online && !action.busy && queue != null) { submit(AskAnswer(ask.version, text = it)) }
                } else if ((expanded || ask.choices.isEmpty()) && ask.canWrite()) {
                    val draft = rememberDraft("ask.${ask.id}.${ask.version}")
                    OutlinedTextField(draft.field, { if (it.text.length <= 20_000) draft.field = it }, Modifier.fillMaxWidth(),
                        label = { Text("返事を書く") }, maxLines = 5, enabled = draft.ready && !action.busy)
                    Button({ submit(AskAnswer(ask.version, text = draft.field.text)) },
                        enabled = draft.ready && !action.busy && queue != null && draft.field.text.isNotBlank()) { Text("返信") }
                }
            }
            if (expanded) TextButton({ open(when {
                !ask.inline() -> "operations"
                ask.place == "desk" -> "dots"
                else -> "work/${ask.chatId}"
            }) }) { Text(if (ask.inline()) "チャットを開く" else "業務で確認") }
        }
        ActionStatus(action)
    }
}

@Composable
private fun DiaryRow(store: WorkStore, entry: DiaryEntry, online: Boolean, busy: Boolean, undo: () -> Unit) {
    var expanded by rememberSaveable { mutableStateOf(false) }
    var detail by remember(entry) { mutableStateOf(entry) }
    val load = rememberAction(entry)
    fun read() = load.run { detail = store.api.entry(entry.id) }
    LaunchedEffect(expanded, online, entry) { if (expanded && online) read() }
    Panel(if (expanded) ({ expanded = false }) else null) {
        ItemText(entry.text, workTime(entry.at), expanded) { expanded = !expanded }
        if (expanded) {
            if (load.busy) LinearProgressIndicator(Modifier.fillMaxWidth())
            Notice(load.message, ::read)
            detail.effects.forEach {
                Quiet(it.label)
                Text("${it.before ?: "なし"} → ${it.after ?: "なし"}", style = MaterialTheme.typography.bodyMedium)
                if (it.changedSince) Quiet("この後に変更されています")
            }
            detail.error?.let { Quiet(safeNotice(it)) }
            if (detail.canUndo) TextButton(undo, enabled = online && !busy && !load.busy) { Text("元に戻す") }
        }
    }
}

@Composable
internal fun Agenda(client: MobileClient, open: (String) -> Unit) {
    val project by client.projectId.collectAsStateWithLifecycle()
    val space by client.spaceId.collectAsStateWithLifecycle()
    val permission by client.permissionRevision.collectAsStateWithLifecycle()
    val online by client.online.collectAsStateWithLifecycle()
    val day = LocalDate.now()
    val screens = LocalFilesState.current
    val cache = screens?.calendar ?: remember { CalendarSnapshotCache() }
    var entries by remember(client, project, space, permission, day) { mutableStateOf<List<JSONObject>?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var retry by remember { mutableIntStateOf(0) }
    LaunchedEffect(client, project, space, permission, online, day, retry) {
        loadCalendarMonth(client, cache, YearMonth.from(day), mobilePeriodFilter(project, space), permission,
            screens?.taskVersion ?: 0, online, null, onSnapshot = { entries = it.entries[day].orEmpty() },
            onCacheUpdated = {}, onFetchingChange = {}, onFailure = { error = it }, onClear = { entries = null })
    }
    Column {
        Notice(error, { retry++ })
        AgendaRows(entries?.map { row ->
            row.label("title") to row.label("task_id", "id")
        }, error) { open("tasks/$it") }
    }
}

@Composable
internal fun GuestToday(store: MemoryStore, open: (String) -> Unit) {
    val day = LocalDate.now()
    var retry by remember { mutableIntStateOf(0) }
    var error by remember { mutableStateOf<String?>(null) }
    var entries by remember(store, day) { mutableStateOf<List<Pair<String, String>>?>(null) }
    LaunchedEffect(store, day, retry) {
        error = null
        try {
            entries = withContext(Dispatchers.IO) {
                guestTaskLock.withLock {
                    store.load(GUEST_TASK_SLOT)?.rows("tasks").orEmpty().filter {
                        GuestSchedule.read(it).includes(day)
                    }.map { it.getString("title") to GuestSchedule.read(it).label() }
                }
            }
        } catch (e: Exception) {
            if (e is kotlinx.coroutines.CancellationException) throw e
            error = failureMessage(e)
        }
    }
    Column {
        Notice(error, { retry++ })
        AgendaRows(entries, error, showTime = true) { open("calendar") }
    }
}

@Composable
private fun AgendaRows(entries: List<Pair<String, String>>?, error: String?, showTime: Boolean = false, select: (String) -> Unit) {
    Heading("今日の予定と期限", Modifier.padding(16.dp))
    when {
        entries == null && error == null -> LinearProgressIndicator(Modifier.fillMaxWidth())
        entries?.isEmpty() == true -> GuestEmpty("今日の予定と期限はありません")
        else -> LazyColumn { items(entries.orEmpty()) { (title, value) ->
            ItemRow(title, if (showTime) value else null) { select(value) }
        } }
    }
}

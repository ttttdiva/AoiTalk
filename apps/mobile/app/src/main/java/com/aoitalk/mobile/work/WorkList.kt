package com.aoitalk.mobile.work

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.text.font.FontWeight
import com.aoitalk.mobile.chat.ChatModel
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import com.aoitalk.mobile.chat.SearchMatch
import com.aoitalk.mobile.chat.timeOf

internal data class WorkHost(val client: MobileClient, val model: ChatModel?, val store: WorkStore?, val voiceSample: String? = null)
internal val LocalWorkHost = staticCompositionLocalOf<WorkHost?> { null }

internal data class InboxRow(
    val route: String, val title: String, val line: String, val at: String,
    val pinned: Boolean = false, val unread: Boolean = false, val job: ChatRow? = null,
    val project: String? = job?.projectId, val deskQuestion: Boolean = false,
    val conversation: SearchMatch? = null, val unavailable: Boolean = job?.unavailable == true,
    val matched: Boolean = false,
) {
    constructor(row: ChatRow) : this("work/${row.id}", row.title, row.line, row.updatedAt, row.pinned, row.unread, row)
    val instant by lazy { timeOf(at) }
    val section get() = when {
        route == "dots" -> -1
        (job?.asks ?: 0) > 0 -> 0
        job?.status == "running" || conversation?.status == "working" -> 1
        else -> 2
    }
}

internal fun inbox(rows: List<InboxRow>, type: String, project: String?, query: String) =
    rows.filter { row ->
        (type.isEmpty() || row.route.substringBefore('/') == type) && (project == null || project == row.project) &&
            (query.isBlank() || row.matched || listOf(row.title, row.line, row.job?.projectName.orEmpty()).any { it.contains(query, true) } ||
                row.job?.members?.any { it.handle.contains(query, true) || it.label.contains(query, true) } == true)
    }.sortedWith(compareBy<InboxRow> { it.section }.thenByDescending { it.pinned }.thenByDescending { it.instant }.thenByDescending { it.at })

@Composable
internal fun WorkList(store: WorkStore, open: (String) -> Unit, selectedId: String? = null) {
    val host = LocalWorkHost.current
    val index = host?.model?.chat?.archive?.index?.collectAsStateWithLifecycle()?.value
    val desk = host?.model?.desk?.view?.collectAsStateWithLifecycle()?.value
    val state by store.state.collectAsStateWithLifecycle()
    val online by store.online.collectAsStateWithLifecycle()
    var query by rememberSaveable { mutableStateOf("") }
    var type by rememberSaveable { mutableStateOf("") }
    var project by rememberSaveable { mutableStateOf<String?>(null) }
    var filter by remember { mutableStateOf(false) }
    var start by rememberSaveable { mutableStateOf(false) }
    val jobs = workRows(store)
    val words = query.trim().takeUnless { type == "chat" }.orEmpty()
    val matches = workMatches(store, words, online)
    val chat = host?.model?.chat
    val archive = chat?.archive
    val screens = LocalFilesState.current
    val ordinary = chat?.outbox?.pending?.collectAsStateWithLifecycle()?.value.orEmpty()
    val pending by store.outbox.pending.collectAsStateWithLifecycle()
    val dotsPending = host?.model?.desk?.queue?.pending?.collectAsStateWithLifecycle()?.value.orEmpty()
    val waiting = remember(ordinary, pending, dotsPending) {
        buildSet {
            ordinary.forEach { add("chat/${it.session}") }
            pending.forEach { add("work/${it.session}") }
            if (dotsPending.isNotEmpty()) add("dots")
        }
    }
    LaunchedEffect(archive, online, query, index?.ready) {
        if (index?.ready == true) archive.refresh(query, allModes = true)
    }
    DisposableEffect(archive) {
        onDispose { if (archive?.index?.value?.query?.isNotEmpty() == true) archive.refresh("") }
    }
    val deskLine = desk?.doing ?: desk?.lines?.lastOrNull()?.text.orEmpty()
    val deskTime = desk?.lines?.lastOrNull()?.time.orEmpty()
    val deskQuestion = state.asks.any { it.place == "desk" }
    val conversations = remember(index?.threads, index?.matches, index?.query, query) {
        val hits = index?.matches.orEmpty().filter { index?.query == query.trim() }.associateBy { it.sessionId }
        val threads = index?.threads.orEmpty().associateBy { it.id }
        buildList {
            for (thread in threads.values) {
                val hit = hits[thread.id]
                val match = SearchMatch.from(thread, hit?.excerpt ?: thread.preview, hit?.messageId)
                add(InboxRow("chat/${thread.id}", thread.label, match.excerpt, thread.updated, thread.pinned, thread.unread,
                    project = thread.projectId, conversation = match, unavailable = thread.unavailable,
                    matched = hit != null || thread.character.contains(query.trim(), true)))
            }
            hits.values.filterNot { it.sessionId in threads }.forEach {
                add(InboxRow("chat/${it.sessionId}", it.title, it.excerpt, it.updated, it.pinned, it.unread,
                    project = it.projectId, conversation = it, matched = true))
            }
        }
    }
    val rows = remember(jobs, matches, conversations, desk != null, deskLine, deskTime, deskQuestion, query, type, project) {
        inbox(buildList {
            jobs.forEach { job ->
                val row = InboxRow(job)
                add(if (job.id in matches) row.copy(matched = true) else row)
            }
            if (desk != null) add(InboxRow("dots", "AoiDots", deskLine, deskTime, deskQuestion = deskQuestion))
            addAll(conversations)
        }, type, project, query.trim())
    }
    var create by remember { mutableStateOf(false) }
    var expanded by remember { mutableStateOf<String?>(null) }
    val action = rememberAction(store)
    Column(Modifier.fillMaxSize()) {
        Row(Modifier.padding(horizontal = 12.dp), verticalAlignment = Alignment.CenterVertically) {
            val colors = MaterialTheme.colorScheme
            BasicTextField(query, { query = it }, Modifier.weight(1f).heightIn(min = 48.dp)
                .semantics { contentDescription = "チャットを検索" },
                singleLine = true, cursorBrush = SolidColor(colors.primary),
                textStyle = MaterialTheme.typography.bodyMedium.copy(color = colors.onSurface),
                decorationBox = { input ->
                    Row(Modifier.padding(vertical = 5.dp).background(colors.surfaceContainerHigh, MaterialTheme.shapes.large)
                        .padding(horizontal = 12.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        CompositionLocalProvider(LocalContentColor provides colors.onSurfaceVariant) { Mark("search") }
                        Box(Modifier.weight(1f)) {
                            if (query.isEmpty()) Text(when (type) {
                                "work" -> "仕事を検索"
                                "chat" -> "会話を検索"
                                else -> project?.let { index?.projects?.get(it) } ?: "検索"
                            }, maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodyMedium, color = colors.onSurfaceVariant)
                            input()
                        }
                    }
                })
            Box {
                IconToggleButton(type.isNotEmpty() || project != null, { filter = true },
                    Modifier.semantics { contentDescription = "絞る" }) { Mark("filter") }
                DropdownMenu(filter, { filter = false }) {
                    for ((id, label) in listOf("" to "すべて", "work" to "仕事だけ", "chat" to "会話だけ")) {
                        DropdownMenuItem({ Text(label) }, { type = id; project = null; filter = false })
                    }
                    (index?.projects.orEmpty() + jobs.mapNotNull { row -> row.projectId?.let { it to (row.projectName ?: it) } }).forEach { (id, name) ->
                        DropdownMenuItem({ Text(name) }, { project = id; type = ""; filter = false })
                    }
                }
            }
            Box {
                FilledIconButton({ create = true }, Modifier.semantics { contentDescription = "新規作成" }) { Mark("plus") }
                DropdownMenu(create, { create = false }) {
                    DropdownMenuItem({ Text("新しく頼む") }, { create = false; start = true })
                    DropdownMenuItem({ Text("新しい会話") }, {
                        create = false
                        chat?.ensureDraft(forceNew = true)
                        open("chat")
                    }, enabled = index?.ready == true)
                }
            }
        }
        WorkNotice(store)
        com.aoitalk.mobile.chat.Notice(index?.error?.let(::safeNotice), { archive?.refresh(query, true, allModes = true) })
        if (state.today?.paused == true || jobs.any { it.paused }) PauseNotice(store)
        ActionStatus(action)
        if (index?.busy == true && query.isNotBlank()) LinearProgressIndicator(Modifier.fillMaxWidth())
        if (rows.isEmpty() && !state.loading && index?.busy != true && state.error == null) GuestEmpty(
            if (query.isNotBlank() || project != null || type.isNotEmpty()) "該当するチャットはありません"
            else if (!online) "端末に保存されたチャットはありません" else "チャットはまだありません")
        val sections = remember(rows) { rows.groupBy { it.section } }
        val heading: @Composable (Int) -> Unit = { section ->
            com.aoitalk.mobile.chat.Heading(listOf("返事がいる", "動いている", "最近")[section],
                Modifier.padding(start = 16.dp, top = 12.dp))
        }
        val entry: @Composable (InboxRow) -> Unit = { row ->
            val match = row.conversation
            val job = row.job
            InboxItem(row, {
                expanded = null
                if (match?.messageId != null) chat?.open(match.sessionId, match.messageId)
                open(row.route)
            }, if (job == null || !online) null else ({
                action.run { store.api.patch(job.id, ChatPatch(pinned = !job.pinned)); store.refresh() }
            }), selected = selectedId != null && job?.id == selectedId,
                waiting = row.route in waiting, paused = state.today?.paused == true,
                actions = match?.let { { expanded = if (expanded == row.route) null else row.route } })
            if (match != null && expanded == row.route) {
                DrawerActions(match, online, { expanded = null }, open) { session, page ->
                    if (session != null) chat?.open(session)
                    screens?.roomRequest = session to page
                    open("chat")
                }
            }
        }
        // Small inboxes fit in a couple of screens. Keep their icons and text laid out
        // during a fling, without retaining the full history for larger accounts.
        if (rows.size <= 20) {
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState())) {
                sections.forEach { (section, group) ->
                    if (section >= 0) heading(section)
                    group.forEach { row -> key(row.route) { entry(row) } }
                }
            }
        } else LazyColumn {
            sections.forEach { (section, group) ->
                if (section >= 0) item { heading(section) }
                items(group, key = { it.route }, contentType = { "chat" }) { row -> entry(row) }
            }
        }
    }
    if (start) NewWork(store, { start = false }, open)
}

@Composable
private fun workMatches(store: WorkStore, words: String, online: Boolean): Set<String> {
    if (words.isEmpty() || !online) return emptySet()
    var matches by remember(store, words) { mutableStateOf(emptySet<String>()) }
    var retry by remember { mutableIntStateOf(0) }
    var failed by remember(words) { mutableStateOf(false) }
    LaunchedEffect(store, words, retry) {
        failed = false
        kotlinx.coroutines.delay(300)
        try {
            val ids = mutableSetOf<String>()
            var before: String? = null
            do {
                val page = store.api.chats(q = words, before = before)
                page.chats.mapTo(ids) { it.id }
                val end = page.chats.lastOrNull()?.id
                if (!page.more || end == null || end == before) break
                before = end
            } while (true)
            matches = ids
        } catch (e: kotlinx.coroutines.CancellationException) { throw e }
        catch (_: Exception) { failed = true }
    }
    if (failed) com.aoitalk.mobile.chat.Notice("仕事の本文を検索できませんでした", { retry++ })
    return matches
}

@Composable
internal fun workRows(store: WorkStore, visible: Boolean = true, overview: OverviewCache? = null): List<ChatRow> {
    val state by store.state.collectAsStateWithLifecycle()
    val online by store.online.collectAsStateWithLifecycle()
    val extra: MutableState<List<ChatRow>> = overview?.extra ?: remember(store) { mutableStateOf(emptyList()) }
    val action = rememberAction(store, state.list, online)
    LaunchedEffect(state.list, online, visible, action.revision) {
        if (!visible) return@LaunchedEffect
        val list = state.list ?: return@LaunchedEffect
        var more = list.more
        if (!more) extra.value = emptyList()
        if (!more || !online) return@LaunchedEffect
        val collected = mutableListOf<ChatRow>()
        var cursor = list.chats.lastOrNull()?.id
        try {
            while (cursor != null && more) {
                val next = store.api.chats(before = cursor)
                collected.addAll(next.chats)
                if (overview == null) extra.value = collected.toList()
                val end = next.chats.lastOrNull()?.id
                more = next.more && cursor != end
                cursor = end
            }
            if (overview != null) extra.value = collected
        } catch (e: kotlinx.coroutines.CancellationException) { throw e }
        catch (e: Exception) { action.message = failureMessage(e) }
    }
    action.message?.let { com.aoitalk.mobile.chat.Notice(it, { action.refresh() }) }
    return remember(state.list, extra.value) { state.list?.let { (it.chats + extra.value).distinctBy { row -> row.id } }.orEmpty() }
}

@Composable
internal fun WorkRow(row: ChatRow, open: (String) -> Unit, paused: Boolean = false) {
    InboxItem(InboxRow(row), { open("work/${row.id}") }, null, paused = paused)
}

@Composable
internal fun Faces(faces: List<ChatFace>, status: String) {
    if (faces.isEmpty()) return
    var show by remember { mutableStateOf(false) }
    if (show) AlertDialog(onDismissRequest = { show = false }, title = { Text("担当") },
        text = {
            LazyColumn {
                items(faces) { person ->
                    Row(Modifier.padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Face(person.handle, person.state, Modifier.size(22.dp), person.logo, person.label.ifBlank { person.handle })
                        Text(person.label.ifBlank { person.handle }, Modifier.weight(1f))
                        StateMark(person.state, statusLabel(person.state))
                    }
                }
            }
        }, confirmButton = { TextButton({ show = false }) { Text("閉じる") } })
    Row(Modifier.clickable(onClickLabel = "担当全員を見る") { show = true }.semantics {
        contentDescription = "担当 ${faces.size}人"
    }, verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(2.dp)) {
        val large = androidx.compose.ui.platform.LocalDensity.current.fontScale > 1.4f
        val limit = if (large) 1 else 3
        repeat(minOf(limit, faces.size)) { index ->
            val face = faces[index]
            Face(face.handle, if (status == "failed") "failed" else face.state, Modifier.size(18.dp), face.logo,
                face.label.ifBlank { face.handle })
        }
        if (faces.size > limit) Text("+${faces.size - limit}", style = MaterialTheme.typography.labelMedium)
    }
}

@Composable
private fun InboxItem(row: InboxRow, open: () -> Unit, pin: (() -> Unit)?, selected: Boolean = false,
                      waiting: Boolean = false, paused: Boolean = false, actions: (() -> Unit)? = null) {
    var menu by remember { mutableStateOf(false) }
    Box {
        Row(Modifier.fillMaxWidth()
            .then(if (selected) Modifier.background(MaterialTheme.colorScheme.secondaryContainer) else Modifier)
            .combinedClickable(enabled = !row.unavailable, onClick = open,
                onLongClickLabel = "チャットの操作", onLongClick = actions ?: pin?.let { { menu = true } })
            .heightIn(min = 60.dp).semantics { if (row.unread) stateDescription = "未読" }
            .padding(horizontal = 12.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Box(Modifier.size(8.dp)) {
                if (row.unread) Box(Modifier.fillMaxSize().background(MaterialTheme.colorScheme.primary, androidx.compose.foundation.shape.CircleShape))
            }
            Column(Modifier.weight(1f)) {
                Text((if (row.pinned) "固定　" else "") + (if (waiting) "送信待ち　" else "") + row.title,
                    style = MaterialTheme.typography.bodyMedium, fontWeight = if (row.unread) FontWeight.Bold else FontWeight.Medium,
                    maxLines = 1, overflow = TextOverflow.Ellipsis)
                val failed = row.job?.status == "failed"
                val line = remember(row, paused) {
                    when {
                        row.unavailable -> "この会話は開けません"
                        row.job?.paused == true || paused && row.job?.status == "queued" -> "一時停止中"
                        row.job == null -> row.line
                        row.job.status == "blocked" && row.job.asks == 0 -> safeNotice(row.line.ifBlank { "止まっています" })
                        failed -> "失敗　" + safeNotice(row.line)
                        else -> workSummary(row.line).ifBlank { statusLabel(row.job.status, row.job.asks) }
                    }
                }
                if (line.isNotBlank()) Text(line,
                    color = if (failed) MaterialTheme.aoiColors.danger else MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.bodySmall,
                    maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
            Column(horizontalAlignment = Alignment.End) {
                Text(workTime(row.at), style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                if (row.conversation?.status == "needs_attention") Text("要確認", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.aoiColors.danger)
                if (row.deskQuestion) Text("返事がいる", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.primary)
                row.job?.let { if (it.asks > 0) Text("返事 ${it.asks}件", style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.primary)
                    else Faces(it.members, it.status) }
            }
        }
        if (menu && pin != null) DropdownMenu(true, { menu = false }) {
            DropdownMenuItem({ Text(if (row.pinned) "ピンを外す" else "ピン留め") }, { menu = false; pin() })
        }
    }
}

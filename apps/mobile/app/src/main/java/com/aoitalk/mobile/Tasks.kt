package com.aoitalk.mobile

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.drop
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.format.DateTimeFormatter
import java.util.UUID

internal val taskStates = listOf("open" to "オープン", "in_progress" to "進行中", "on_hold" to "保留",
    "blocked" to "ブロック中", "closed" to "完了", "cancelled" to "キャンセル")
private val priorities = listOf("urgent" to "緊急", "high" to "高", "medium" to "中", "low" to "低", "none" to "未設定")

internal fun taskStatus(row: JSONObject): String {
    val raw = row.label("effective_status", "status")
    if (raw == "todo") return "オープン"
    if (raw == "waiting_next_occurrence") return "次回待ち"
    return taskStates.firstOrNull { it.first == raw }?.second ?: raw
}

internal fun JSONObject.rows(key: String): List<JSONObject> = optJSONArray(key)?.objects().orEmpty()
internal fun JsonReply.rows(key: String): List<JSONObject> =
    if (value is JSONArray) value.objects() else obj().getJSONArray(key).objects()

private val dateFormat = DateTimeFormatter.ofPattern("uuuu-MM-dd HH:mm")
private fun wallClock(text: String): LocalDateTime? {
    if (text.isBlank()) return null
    return if (text.length == 10) LocalDate.parse(text).atStartOfDay()
    else LocalDateTime.parse(text.trim().replace(' ', 'T'))
}

internal fun dateLabel(text: String?) = text.orEmpty().replace('T', ' ').take(16)
internal fun dateOf(row: JSONObject): LocalDate? = runCatching {
    LocalDate.parse(row.label("start_at", "end_at").take(10))
}.getOrNull()

internal fun taskFields(
    title: String, description: String, status: String, priority: String,
    start: String, end: String, allDay: Boolean, projectId: String?, before: JSONObject?,
): JSONObject {
    val from = wallClock(start)
    val until = wallClock(end)
    require(title.trim().isNotEmpty() && (from == null || until == null || until > from || allDay && until == from))
    val fields = JSONObject().put("title", title.trim()).put("description", description)
        .put("status", status).put("priority", priority).put("all_day", allDay)
    if (projectId != null) fields.put("project_id", projectId)
    fun setDate(key: String, raw: String, time: LocalDateTime?) {
        if (before != null && dateLabel(before.stringOrNull(key)) == raw) return
        fields.put(key, time?.toString() ?: JSONObject.NULL)
    }
    setDate("start_at", start, from)
    setDate("end_at", end, until)
    if (before != null) {
        fields.keys().asSequence().toList().forEach {
            if (before.opt(it) == fields.opt(it) || (it == "description" &&
                    before.stringOrNull(it) == null && description.isEmpty())) fields.remove(it)
        }
    }
    return fields
}

/** Durable writes use the same revision and operation ID for status checks and retries. */
internal suspend fun SyncEngine.change(
    action: String, id: String, fields: JSONObject, before: String? = null,
): String {
    val operation = queue("tasks", action, id, fields, before)
    try {
        sync(pull = false)
    } catch (cancel: CancellationException) {
        throw cancel
    } catch (_: Exception) {
        // The persisted state below differentiates uncertain commits, conflicts and rejects.
    }
    val pending = state.value.pending.firstOrNull { it.id == operation } ?: return "反映しました。"
    return when (pending.state) {
        "conflict" -> "更新が競合しました。同期画面で確認してください。"
        "rejected" -> "変更は拒否されました。同期画面に入力内容を残しました。"
        "retry", "unknown" -> "反映を確認できません。同期画面で状態を確認してください。"
        else -> "端末に保存しました。接続後に送信します。"
    }
}

// The full list includes unbounded descriptions and metadata. The compact
// projection pages authorized rows before loading their display fields.
internal suspend fun taskPages(
    filters: Map<String, String>,
    read: suspend (Map<String, String>) -> JsonReply,
): JsonReply {
    val rows = LinkedHashMap<String, JSONObject>()
    var offset = 0
    var cached: Boolean? = null
    while (true) {
        val reply = read(filters + mapOf("projection" to "compact", "limit" to "100", "offset" to offset.toString()))
        if (cached != null && cached != reply.offline) throw IOException("Task page source changed")
        cached = reply.offline
        val page = reply.array()
        if (page.length() > 100) throw ProtocolError()
        val previous = rows.size
        for (i in 0 until page.length()) {
            val row = page.optJSONObject(i) ?: throw ProtocolError()
            val id = row.stringOrNull("id") ?: throw ProtocolError()
            if (filters["project_id"] != null && row.stringOrNull("project_id") != filters["project_id"]) throw ProtocolError()
            rows[id] = row
        }
        // MobileClient does not expose X-AoiTalk-Has-More. A final empty
        // page is valid for an exact multiple of 100.
        if (page.length() < 100) return JsonReply(JSONArray(rows.values), offline = reply.offline)
        if (rows.size == previous) throw ProtocolError()
        offset += page.length()
    }
}

internal suspend fun MobileClient.taskSummaries(filters: Map<String, String>, cache: Boolean): JsonReply =
    withContext(Dispatchers.IO) {
        val permission = permissionRevision.value
        taskPages(filters) { query ->
            val reply = get("/api/tasks", query, cache = cache)
            if (permissionRevision.value != permission) throw RequestError(409)
            reply
        }
    }

internal fun calendarEntries(tasks: List<JSONObject>, occurrences: List<JSONObject>): List<JSONObject> {
    val byId = tasks.filter { it.isNull("deleted_at") && it.isNull("archived_at") }.associateBy { it.text("id") }
    val recurring = occurrences.filter { it.opt("source_kind") != "task_schedule" }
        .mapNotNull { it.stringOrNull("task_id") }.toSet()
    val single = byId.values.filter { it.text("id") !in recurring && !isSeries(it) && dateOf(it) != null }
    val repeated = occurrences.mapNotNull { item ->
        val task = byId[item.stringOrNull("task_id")] ?: return@mapNotNull null
        if (dateOf(item) == null || !item.isNull("deleted_at") || item.opt("source_kind") == "recurrence_skip" ||
            item.opt("source_kind") == "task_schedule" && !isSeries(task)) return@mapNotNull null
        JSONObject(item.toString()).put("title", task.text("title")).put("occurrence", true)
            .put("priority", task.opt("priority"))
    }.distinctBy { it.text("id") }
    return (single + repeated).sortedBy { it.label("start_at", "end_at") }
}

internal fun visibleTaskRows(
    rows: List<JSONObject>, filters: TaskFilters, now: LocalDateTime,
): Pair<List<JSONObject>, Int> {
    val visible = rows.filter { filters.matches(it, now) }
    if (visible.isNotEmpty() || filters.future || rows.isEmpty()) return visible to 0
    val includeFuture = filters.copy(future = true)
    return visible to rows.count { includeFuture.matches(it, now) }
}

private val listFields = listOf(
    "title", "status", "effective_status", "priority", "project_id", "parent_task_id", "tags",
    "start_at", "end_at", "all_day", "effective_start_at", "effective_end_at", "effective_all_day",
    "updated_at", "recurrence", "recurrence_rule", "recurrence_rrule", "has_recurrence", "active_time_entry",
)

// Match the full description while it is in memory, then retain only the
// fields used for the list. A multi-megabyte document is never kept in a row.
internal fun offlineTaskSummary(
    id: String, row: JSONObject, project: Pair<String?, String?>?,
    filter: Map<String, String>, search: String,
): JSONObject? {
    val projectId = row.stringOrNull("project_id") ?: return null
    if (filter["project_id"]?.let { it != projectId } == true) return null
    val space = if (project == null) row.stringOrNull("space_id") else project.first
    if (filter["space_id"]?.let { it != space } == true) return null
    val name = project?.second ?: row.stringOrNull("project_name")
    val description = row.label("description", "description_excerpt")
    if (search.isNotBlank() && !row.label("title").contains(search, true) && !description.contains(search, true) &&
        name?.contains(search, true) != true) {
        val tags = row.optJSONArray("tags") ?: return null
        if ((0 until tags.length()).none { tags.optJSONObject(it)?.label("name")?.contains(search, true) == true }) return null
    }
    val summary = JSONObject().put("id", id).put("project_name", name).put("description_excerpt", description.take(240))
    for (field in listFields) if (row.has(field)) summary.put(field, row.opt(field))
    return summary
}

internal class TaskTabOptions {
    val query = mutableStateOf("")
    val filters = mutableStateOf(TaskFilters())
}

internal data class TaskResult(
    val entries: List<JSONObject>,
    val initialFilters: TaskFilters,
    val evaluatedAt: LocalDateTime,
    val initialRows: Pair<List<JSONObject>, Int>,
    val offline: Boolean,
    val undo: JSONObject?,
    val permission: Long,
)

@Composable
internal fun TaskScreen(client: MobileClient, sync: SyncEngine, calendar: Boolean, initialId: String?, onChat: (String) -> Unit, onSync: () -> Unit) {
    val activeProject by client.projectId.collectAsStateWithLifecycle()
    val activeSpace by client.spaceId.collectAsStateWithLifecycle()
    val permission by client.permissionRevision.collectAsStateWithLifecycle()
    val syncState by sync.state.collectAsStateWithLifecycle()
    val optimisticTasks by sync.optimisticTasks.collectAsStateWithLifecycle()
    val deletedTaskIds by sync.deletedTaskIds.collectAsStateWithLifecycle()
    val localFailures by sync.localSaveFailures.collectAsStateWithLifecycle()
    var selected by rememberSaveable(activeProject) { mutableStateOf(initialId) }
    var occurrence by remember { mutableStateOf<JSONObject?>(null) }
    var create by rememberSaveable(activeProject) { mutableStateOf(false) }
    var createDay by rememberSaveable(activeProject) { mutableStateOf<String?>(null) }
    val screens = LocalFilesState.current ?: remember(client) { WorkspaceScreenState() }
    val options = screens.taskOptions.state(listOf(activeProject, activeSpace, permission)) { TaskTabOptions() }
    var query by options.query
    var filters by options.filters
    var date by screens.calendar.date
    var finishParent by remember(activeProject, activeSpace) { mutableStateOf<JSONObject?>(null) }
    val action = rememberAction(activeProject)
    val pending = syncState.pending.filter { it.table == "tasks" && it.state in setOf("retry", "unknown", "conflict", "rejected") }
    val day = LocalDate.parse(date)
    val closeAndRefresh: (String) -> Unit = {
        selected = null
        occurrence = null
        create = false
        createDay = null
        screens.tasks.clear()
        screens.taskVersion++
        action.refresh(it)
    }
    if (create) {
        val initialCreateDay = createDay?.let { runCatching { LocalDate.parse(it) }.getOrNull() }
            ?: if (calendar) day else null
        EditTask(
            client,
            sync,
            activeProject,
            initialCreateDay,
            { create = false; createDay = null },
            closeAndRefresh,
        )
        return
    }
    selected?.let { id ->
        TaskDetail(
            client = client,
            sync = sync,
            id = id,
            occurrence = occurrence,
            close = { selected = null; occurrence = null },
            onDeleted = closeAndRefresh,
            onStructuralChange = { screens.taskVersion++ },
            onSync = onSync,
            onChat = onChat,
        )
        return
    }
    finishParent?.let { task ->
        Confirm("未完了のサブタスクも一緒に完了しますか？", "まとめて完了", { finishParent = null }) {
            finishParent = null
            val fields = JSONObject().put("status", "closed").put("close_incomplete_subtasks", true)
            sync.optimisticUpdateTask(task.text("id"), task, fields, JSONObject().put("status", "closed"), task.text("updated_at"))
        }
    }
    Box(Modifier.fillMaxSize()) {
        Column(Modifier.fillMaxSize()) {
            if (pending.isNotEmpty()) {
                TextButton(onSync) { Text("同期の確認が必要なタスク　" + pending.size + " 件") }
            }
            if (localFailures.isNotEmpty()) {
                TextButton({ occurrence = null; selected = localFailures.keys.first() }) {
                    Text("端末に保存できなかったタスクの変更　" + localFailures.size + " 件",
                        color = MaterialTheme.colorScheme.error)
                }
            }
            ActionStatus(action)
            if (calendar) {
                Month(
                    client,
                    sync,
                    day,
                    { date = it.toString() },
                    { tapped ->
                        if (!create) {
                            date = tapped.toString()
                            createDay = tapped.toString()
                            create = true
                        }
                    },
                ) { taskId, item ->
                    occurrence = item
                    selected = taskId
                }
                return@Column
            }
            TaskFilterBar(filters, { filters = it }, query, { query = it })
            val pull = rememberPullState()
            val filter = buildMap {
                if (activeProject != null) put("project_id", requireNotNull(activeProject))
                else if (activeSpace != null) put("space_id", requireNotNull(activeSpace))
            }
            val search = query.trim()
            val request = buildMap {
                putAll(filter)
                put("timing", "true")
                put("filter_fields", "true")
                if (filters.unfinished) put("unfinished", "true")
                if (search.isNotEmpty()) put("search", search)
            }
            TabLoad(client, screens.tasks, request to screens.taskVersion, action.revision, "タスクを読み込み中…",
                generation = syncState.lastSuccess to screens.taskVersion,
                onFetchingChange = pull::loadBusy, fetch = {
                val generation = client.permissionRevision.value
                if (search.isNotEmpty()) delay(220)
                val tasks = try {
                    withContext(Dispatchers.IO) {
                        taskPages(request) { page ->
                            val reply = client.get("/api/tasks", page, cache = true)
                            if (client.permissionRevision.value != generation) throw RequestError(409)
                            reply
                        }
                    }
                } catch (e: IOException) {
                    val snapshot = (client as? AuthenticatedClient)?.offlineTaskList(filter, search) ?: throw e
                    JsonReply(JSONArray(snapshot), offline = true)
                }
                val initialFilters = filters
                val now = LocalDateTime.now()
                val (data, rows) = withContext(Dispatchers.Default) {
                    val entries = tasks.array().objects()
                    entries to visibleTaskRows(entries, initialFilters, now)
                }
                if (client.permissionRevision.value != generation) throw RequestError(409)
                TaskResult(data, initialFilters, now, rows, tasks.offline, sync.undoTask(), generation)
            }) { result, currentList ->
                val entries = remember(result.entries, optimisticTasks, deletedTaskIds) {
                    applyTaskListOverlay(result.entries, optimisticTasks, deletedTaskIds)
                }
                val undo = result.undo.takeIf { currentList }
                val loadedPermission = result.permission
                if (loadedPermission != permission) {
                    TextButton({ action.refresh() }) { Text("表示範囲が変わりました。再取得") }
                    return@TabLoad
                }
                OfflineHint(result.offline)
                if (undo != null) {
                    TextButton({
                        action.run {
                            closeAndRefresh(sync.change("restore", undo.text("id"),
                                JSONObject().put("deletion_batch_id", undo.text("batch"))))
                        }
                    }, enabled = !action.busy) { Text("直前に削除したタスクを復元") }
                }
                val (visible, futureCount) = remember(result, entries, filters) {
                    val now = LocalDateTime.now()
                    if (entries === result.entries && filters == result.initialFilters && !filters.overdue &&
                        now.toLocalDate() == result.evaluatedAt.toLocalDate()
                    ) result.initialRows else visibleTaskRows(entries, filters, now)
                }
                val scroll = rememberTabListState(LocalFilesState.current?.taskScroll,
                    activeProject, activeSpace, permission, filters, search)
                PullRefresh(pull, onRefresh = {
                    if (pull.start()) action.refresh()
                }, modifier = Modifier.fillMaxSize()) {
                LazyColumn(Modifier.fillMaxSize(), state = scroll, contentPadding = PaddingValues(bottom = 84.dp)) {
                    if (visible.isEmpty()) item {
                        Column(Modifier.fillMaxWidth().padding(top = 64.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                            val empty = entries.isEmpty() && query.isBlank() && filters == TaskFilters()
                            Text(if (empty) "タスクがありません" else "条件に合うタスクがありません",
                                color = MaterialTheme.colorScheme.onSurfaceVariant)
                            if (futureCount > 0) TextButton({ filters = filters.copy(future = true) }) {
                                Text("未来のタスクを表示（" + futureCount + "件）")
                            }
                        }
                    }
                    items(visible, key = { it.text("id") }) { task ->
                        TaskSummaryRow(task, showProject = activeProject == null, showExcerpt = search.isNotEmpty(),
                            enabled = !action.busy, changeStatus = { next ->
                                action.run {
                                    val id = task.text("id")
                                    val project = client.get("/api/projects", cache = true).rows("projects")
                                        .singleOrNull { it.stringOrNull("id") == task.stringOrNull("project_id") }
                                    if (project == null || !granted(project, client.userId, client.role, "write"))
                                        throw RequestError(403)
                                    val current = client.get("/api/tasks/" + segment(id), mapOf("projection" to "panel"),
                                        cache = true).obj()
                                    if (current.text("id") != id || current.text("project_id") != task.text("project_id") ||
                                        isSeries(current) || client.permissionRevision.value != loadedPermission) throw RequestError(409)
                                    if (next == "closed" && current.rows("subtasks").any { it.label("status") !in setOf("done", "closed") }) {
                                        finishParent = current
                                    } else {
                                        sync.optimisticUpdateTask(
                                            taskId = id,
                                            baseTask = task,
                                            apiPatch = JSONObject().put("status", next),
                                            baseUpdatedAt = current.text("updated_at"),
                                        )
                                    }
                                }
                            }) {
                            occurrence = null
                            selected = task.text("id")
                        }
                    }
                }
                }
            }
        }
        if (!calendar) {
            val aoi = MaterialTheme.aoiColors
            FloatingActionButton(
                onClick = { create = true },
                modifier = Modifier.align(Alignment.BottomEnd).padding(end = 16.dp, bottom = 16.dp)
                    .semantics { contentDescription = "タスクを作成" },
                containerColor = aoi.actionContainer, contentColor = aoi.onActionContainer,
            ) { Text("＋", style = MaterialTheme.typography.headlineSmall) }
        }
    }
}

internal fun taskRangeLabel(start: String?, end: String?, allDay: Boolean): String? {
    val length = if (allDay) 10 else 16
    val from = dateLabel(start).take(length)
    val to = dateLabel(end).take(length)
    if (from.isBlank()) return if (to.isBlank()) null else "期限 $to"
    if (to.isBlank() || from == to) return from
    if (!allDay && from.length == 16 && to.length == 16 && from.take(10) == to.take(10)) {
        return from + "–" + to.takeLast(5)
    }
    return from + "〜" + if (from.take(5) == to.take(5)) to.drop(5) else to
}

@Composable
private fun TaskSummaryRow(
    task: JSONObject, showProject: Boolean, showExcerpt: Boolean, enabled: Boolean,
    changeStatus: (String) -> Unit, open: () -> Unit,
) {
    var menu by remember { mutableStateOf(false) }
    val colors = MaterialTheme.colorScheme
    val aoi = MaterialTheme.aoiColors
    val state = task.label("effective_status", "status")
    val done = state in setOf("closed", "cancelled", "done", "completed")
    val priorityKey = task.label("priority")
    val priorityBadge = when (priorityKey) {
        "urgent" -> Triple("緊急", aoi.dangerContainer, aoi.onDangerContainer)
        "high" -> Triple("高", aoi.warningContainer, aoi.onWarningContainer)
        else -> null
    }
    val tags = task.optJSONArray("tags")
    val title = task.label("title").ifBlank { "無題" }
    val start = task.taskListDate("start_at")
    val end = task.taskListDate("end_at")
    val info = buildList {
        if (state !in setOf("open", "todo")) add(taskStatus(task))
        taskRangeLabel(start, end, task.taskListAllDay())?.let { add(it) }
        if (showProject) task.stringOrNull("project_name")?.let { add(it) }
        if (!task.isNull("active_time_entry")) add("計測中")
    }
    Surface(color = colors.surface, shape = MaterialTheme.shapes.small,
        modifier = Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 2.dp)) {
        Row(Modifier.fillMaxWidth().clickable(enabled = enabled, onClick = open).heightIn(min = 46.dp).padding(end = 8.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Box {
                IconButton({
                    if (isSeries(task)) open() else menu = true
                }, Modifier.size(42.dp).semantics { contentDescription = title + "のステータスを選択" }, enabled = enabled) {
                    Text(when {
                        done -> "✓"
                        state == "in_progress" -> "◉"
                        state == "waiting_next_occurrence" -> "↻"
                        else -> "○"
                    }, modifier = Modifier.width(20.dp), color = taskStatusColor(state),
                        style = MaterialTheme.typography.titleLarge)
                }
                AoiDropdownMenu(
                    expanded = menu,
                    onDismissRequest = { menu = false },
                    entries = taskStatusMenuEntries(
                        currentStatus = state,
                        enabled = enabled,
                        onSelect = changeStatus,
                    ),
                )
            }
            Column(Modifier.weight(1f).padding(vertical = 5.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(title, Modifier.weight(1f), fontWeight = FontWeight.SemiBold,
                        style = MaterialTheme.typography.bodyMedium, maxLines = 1, overflow = TextOverflow.Ellipsis,
                        textDecoration = if (done) TextDecoration.LineThrough else TextDecoration.None)
                    if (priorityBadge != null && !done) {
                        val (label, bg, fg) = priorityBadge
                        Surface(shape = MaterialTheme.shapes.extraSmall, color = bg, contentColor = fg) {
                            Text(label, Modifier.padding(horizontal = 5.dp, vertical = 2.dp),
                                style = MaterialTheme.typography.labelSmall, fontWeight = FontWeight.SemiBold, maxLines = 1)
                        }
                    }
                    if (tags != null) {
                        repeat(minOf(tags.length(), 2)) { index ->
                            val tag = tags.optJSONObject(index) ?: return@repeat
                            val color = tag.stringOrNull("color")?.let {
                                runCatching { Color(android.graphics.Color.parseColor(it)) }.getOrNull()
                            } ?: colors.surfaceVariant
                            Surface(shape = MaterialTheme.shapes.extraSmall, color = color,
                                contentColor = if (color.luminance() > .18f) Color.Black else Color.White) {
                                Text(tag.label("name"), Modifier.widthIn(max = 70.dp).padding(horizontal = 5.dp, vertical = 2.dp),
                                    style = MaterialTheme.typography.labelSmall, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            }
                        }
                        if (tags.length() > 2) Text("+" + (tags.length() - 2), style = MaterialTheme.typography.labelSmall)
                    }
                }
                if (info.isNotEmpty()) Text(info.joinToString(" · "), color = colors.onSurfaceVariant, style = MaterialTheme.typography.labelMedium,
                    maxLines = 1, overflow = TextOverflow.Ellipsis)
                if (showExcerpt) task.label("description_excerpt", "description").takeIf { it.isNotBlank() }?.let {
                    Text(it, style = MaterialTheme.typography.bodySmall, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
            }
        }
    }
}

@Composable
private fun Month(
    client: MobileClient, sync: SyncEngine, day: LocalDate, select: (LocalDate) -> Unit,
    create: (LocalDate) -> Unit, open: (String, JSONObject?) -> Unit,
) {
    CalendarContent(client, sync, day, select, create) { row ->
        val occurrence = row.takeIf { it.optBoolean("occurrence") }
        val id = row.stringOrNull(if (occurrence == null) "id" else "task_id")
        if (id != null) open(id, occurrence)
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun EditTask(
    client: MobileClient, sync: SyncEngine, project: String?, day: LocalDate?,
    close: () -> Unit, changed: (String) -> Unit,
) {
    val state = rememberAction()
    val id = rememberSaveable { UUID.randomUUID().toString() }
    val draftKey = "task.edit.create:" + project + ":" + day
    var loading by remember(draftKey) { mutableStateOf(true) }
    var restored by remember(draftKey) { mutableStateOf(false) }
    var submitted by remember(draftKey) { mutableStateOf(false) }
    var extras by remember(draftKey) { mutableStateOf(TaskExtras()) }
    val tagAction = rememberAction(draftKey)
    val busy = state.busy || tagAction.busy
    var title by rememberSaveable { mutableStateOf("") }
    var content by rememberSaveable { mutableStateOf("") }
    var start by rememberSaveable { mutableStateOf(day?.atTime(9, 0)?.format(dateFormat).orEmpty()) }
    var end by rememberSaveable { mutableStateOf(day?.atTime(10, 0)?.format(dateFormat).orEmpty()) }
    var status by rememberSaveable { mutableStateOf("open") }
    var priority by rememberSaveable { mutableStateOf("medium") }
    var selected by rememberSaveable { mutableStateOf(project) }
    var allDay by rememberSaveable { mutableStateOf(false) }
    val persist = remember(draftKey) { kotlinx.coroutines.sync.Mutex() }
    LaunchedEffect(client, draftKey) {
        val saved = client.readLocal(draftKey)
        if (saved != null) {
            title = saved.text("title")
            content = saved.text("description")
            start = saved.text("start")
            end = saved.text("end")
            status = saved.text("status")
            priority = saved.text("priority")
            selected = saved.stringOrNull("project")
            allDay = saved.getBoolean("allDay")
            saved.optJSONObject("options")?.let { extras = TaskExtras.read(it) }
            restored = true
        }
        loading = false
        snapshotFlow {
            JSONObject().put("title", title).put("description", content).put("status", status)
                .put("priority", priority).put("start", start).put("end", end)
                .put("project", selected).put("allDay", allDay).put("options", extras.draft()).toString()
        }.drop(1).collect { json ->
            persist.withLock {
                if (!submitted) client.writeLocal(draftKey, JSONObject(json))
            }
        }
    }
    if (loading) {
        LinearProgressIndicator(Modifier.fillMaxWidth())
        return
    }
    val fields = runCatching {
        taskFields(title, content, status, priority, start, end, allDay, selected, null)
            .also { extras.fields(it, null) }
    }.getOrNull()
    fun back() { if (!busy) close() }
    fun discard() {
        if (!busy) state.run {
            persist.withLock { submitted = true; client.writeLocal(draftKey, null) }
            close()
        }
    }
    WorkspaceHeaderActions(listOf("端末の下書きを破棄" to ::discard), dirty = busy,
        overrideTitle = "タスクを作成", onBack = ::back)
    BackHandler { back() }
    val focus = remember { FocusRequester() }
    LaunchedEffect(id) { if (!restored) focus.requestFocus() }
    Column(Modifier.fillMaxSize().imePadding()) {
        Column(Modifier.weight(1f).fillMaxWidth().verticalScroll(rememberScrollState())
            .padding(horizontal = 18.dp, vertical = 14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text("新しいタスク", style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.SemiBold)
            if (restored) Notice("この端末の下書きを開きました。")
            OutlinedTextField(title, { title = it }, Modifier.fillMaxWidth().focusRequester(focus),
                label = { Text("タイトル") }, singleLine = true, enabled = !busy)
            TaskDateFields(
                start = start,
                end = end,
                allDay = allDay,
                enabled = !busy,
                onCommit = { ns, ne, nad -> start = ns; end = ne; allDay = nad },
            )
            FlowRow(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Load(client, fetch = {
                    val spaces = runCatching { client.get("/api/spaces", cache = true).rows("spaces") }.getOrDefault(emptyList())
                    val projects = client.get("/api/projects", cache = true).rows("projects").filter {
                        it.stringOrNull("id") != null && it.isNull("deleted_at") && it.opt("is_completed") != true &&
                            it.opt("is_participating") != false && granted(it, client.userId, client.role, "write")
                    }
                    spaces to projects
                }) { (spaces, rows) ->
                    val space by client.spaceId.collectAsStateWithLifecycle()
                    val available = rows.filter { space == null || it.stringOrNull("space_id") == space }
                    LaunchedEffect(available, project) {
                        if (!restored && selected == null && available.isNotEmpty())
                            selected = available.first().text("id")
                    }
                    TaskProjectChoice("案件", selected.orEmpty(), spaces, rows, !busy) {
                        if (selected != it) extras = extras.copy(tags = emptyList())
                        selected = it
                    }
                }
                TaskStatusChoice("状態", status, !busy) { status = it }
                TaskChoice("優先度", priority, priorities, !busy) { priority = it }
            }
            OutlinedTextField(content, { content = it }, Modifier.fillMaxWidth(), label = { Text("説明（Markdown可）") },
                minLines = 2, maxLines = 10, enabled = !busy)
            TaskOptions(client, selected, extras, busy, { extras = it }, tagAction)
            if (selected == null) Notice("作成先のプロジェクトを選択してください。")
            if (fields == null && title.isNotBlank()) Notice(if (extras.frequency.isNotBlank())
                "繰り返しにはStart Date・Due Dateと1以上の間隔を設定してください。" else "Start DateとDue Dateの順序を確認してください。")
            ActionStatus(state)
        }
        HorizontalDivider()
        Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp, Alignment.End)) {
            OutlinedButton(::back, enabled = !busy) { Text("キャンセル") }
            Button({
                state.run {
                    val outcome = sync.change("create", id, requireNotNull(fields))
                    persist.withLock {
                        submitted = true
                        client.writeLocal(draftKey, null)
                    }
                    changed(outcome)
                }
            }, enabled = !busy && selected != null && fields != null) { Text("作成") }
        }
    }
}

/** A row of [candidate] replaces [base] unless it is an older revision. */
internal fun selectNewerRow(base: JSONObject, candidate: JSONObject): JSONObject =
    if (isRowOlder(candidate.stringOrNull("updated_at"), base.stringOrNull("updated_at"))) base else candidate

/** Applies a server occurrence row, keeping the display fields it does not carry. */
internal fun adoptOccurrence(current: JSONObject, response: JSONObject): JSONObject {
    val next = JSONObject(current.toString())
    response.keys().forEach { next.put(it, response.opt(it)) }
    return next
}

internal fun occurrenceMatches(latest: JSONObject, task: JSONObject, selected: JSONObject): Boolean {
    val id = task.text("id")
    val row = latest.rows("occurrences").singleOrNull { it.stringOrNull("id") == selected.stringOrNull("id") }
        ?: return false
    return latest.stringOrNull("id") == id && latest.stringOrNull("project_id") == task.stringOrNull("project_id") &&
        row.stringOrNull("task_id") == id && selected.stringOrNull("task_id") == id &&
        row.stringOrNull("start_at") == selected.stringOrNull("start_at") &&
        selected.stringOrNull("updated_at") != null &&
        row.stringOrNull("updated_at") == selected.stringOrNull("updated_at") &&
        row.optString("source_kind") != "recurrence_skip"
}

/** Only the text the user changed. A truncated excerpt is never sent as the description. */
internal fun taskTextPatch(
    title: String, description: String, savedTitle: String, savedDescription: String, descriptionEditable: Boolean,
): JSONObject {
    val patch = JSONObject()
    val trimmed = title.trim()
    if (trimmed.isNotEmpty() && trimmed != savedTitle) patch.put("title", trimmed)
    if (descriptionEditable && description != savedDescription) patch.put("description", description)
    return patch
}

private suspend fun verifyOccurrence(client: MobileClient, task: JSONObject, selected: JSONObject) {
    val latest = client.get("/api/tasks/" + segment(task.text("id")), mapOf("projection" to "panel")).obj()
    if (!occurrenceMatches(latest, task, selected)) throw RequestError(409)
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun TaskDetail(
    client: MobileClient,
    sync: SyncEngine,
    id: String,
    occurrence: JSONObject?,
    close: () -> Unit,
    onDeleted: (String) -> Unit,
    onStructuralChange: () -> Unit,
    onSync: () -> Unit,
    onChat: (String) -> Unit,
) {
    val state = rememberAction(id)
    val path = "/api/tasks/" + segment(id)
    var confirmChildren by remember { mutableStateOf(false) }
    var showCancelOccurrence by remember { mutableStateOf(false) }
    var showTagPicker by remember { mutableStateOf(false) }
    var showAssigneePicker by remember { mutableStateOf(false) }
    var showReminderDialog by remember { mutableStateOf(false) }
    var showRecurrenceDialog by remember { mutableStateOf(false) }
    var discardEdits by remember { mutableStateOf(false) }
    var commentDraft by rememberSaveable(id) { mutableStateOf("") }
    var recurrenceData by remember(id) { mutableStateOf<JSONObject?>(null) }
    var recurrenceLoaded by remember(id) { mutableStateOf(false) }
    var recurrenceFailed by remember(id) { mutableStateOf(false) }
    var recurrenceAttempt by remember(id) { mutableStateOf(0) }
    val permission by client.permissionRevision.collectAsStateWithLifecycle()
    val online by client.online.collectAsStateWithLifecycle()
    val syncState by sync.state.collectAsStateWithLifecycle()
    val optimisticTasks by sync.optimisticTasks.collectAsStateWithLifecycle()
    val savedTasks by sync.savedTasks.collectAsStateWithLifecycle()
    val localFailures by sync.localSaveFailures.collectAsStateWithLifecycle()
    val occurrenceWrites by sync.occurrenceWrites.collectAsStateWithLifecycle()
    val optimisticOccurrences by sync.optimisticOccurrences.collectAsStateWithLifecycle()
    val occurrenceKey = occurrence?.stringOrNull("id")
    val occurrenceWrite = occurrenceKey?.let { occurrenceWrites[it] }
    // The revision of the occurrence moves with every write made here.
    val occurrenceRow = remember(occurrence, occurrenceWrite?.saved) {
        occurrence?.let { base ->
            occurrenceWrite?.saved?.let { selectNewerRow(base, adoptOccurrence(base, it)) } ?: base
        }
    }
    // Server row fetched in the background after a save, without reloading the screen.
    var fetched by remember(id, permission, state.revision) { mutableStateOf<JSONObject?>(null) }

    Load(client, id, permission, state.revision, fetch = {
        try {
            client.get(path, cache = true) to false
        } catch (unavailable: IOException) {
            val row = (client as? AuthenticatedClient)?.offlineTaskList(emptyMap(), "", id)?.singleOrNull()
                ?: throw unavailable
            JsonReply(row, offline = true) to true
        }
    }) { (reply, offlineSummary) ->
        val loadedRow = reply.obj()
        val rawTask = remember(loadedRow, fetched) { fetched?.let { selectNewerRow(loadedRow, it) } ?: loadedRow }
        val summaryOnly = offlineSummary && fetched == null
        // A row fetched after a save supersedes the offline copy that was opened.
        val offline = reply.offline && fetched == null
        val overlay = optimisticTasks[id]
        val failure = localFailures[id]
        val task = remember(rawTask, overlay, failure) {
            val merged = overlay?.let { mergeTaskOverlay(rawTask, it) } ?: rawTask
            // Text that could not be stored stays visible so it can be fixed or resent.
            failure?.takeIf { !it.delete }?.let { mergeTaskOverlay(merged, it.displayPatch) } ?: merged
        }
        val current = occurrenceRow?.let { row ->
            optimisticOccurrences[row.text("id")]?.let { mergeTaskOverlay(row, it) } ?: row
        } ?: task
        val series = occurrence != null || isSeries(task)
        val baseUpdatedAt = task.stringOrNull("updated_at").orEmpty()

        // Local editable state initialized from overlaid task (keeps edits across recompositions)
        var title by rememberSaveable(id) { mutableStateOf(task.label("title")) }
        var description by rememberSaveable(id, summaryOnly) {
            mutableStateOf(task.label("description", "description_excerpt"))
        }
        var lastSavedTitle by remember(id) { mutableStateOf(task.label("title")) }
        var lastSavedDescription by remember(id, summaryOnly) {
            mutableStateOf(task.label("description", "description_excerpt"))
        }
        var status by rememberSaveable(id, occurrenceKey) {
            mutableStateOf(current.label("status").let { if (it == "todo") "open" else it })
        }
        var priority by rememberSaveable(id) { mutableStateOf(task.label("priority").ifBlank { "none" }) }
        var projectId by rememberSaveable(id) { mutableStateOf(task.stringOrNull("project_id").orEmpty()) }
        var projectName by remember(id) { mutableStateOf(task.stringOrNull("project_name").orEmpty()) }
        var start by rememberSaveable(id, occurrenceKey) { mutableStateOf(dateLabel(current.stringOrNull("start_at"))) }
        var end by rememberSaveable(id, occurrenceKey) { mutableStateOf(dateLabel(current.stringOrNull("end_at"))) }
        var allDay by rememberSaveable(id, occurrenceKey) { mutableStateOf(current.optBoolean("all_day")) }
        var notificationsEnabled by rememberSaveable(id) { mutableStateOf(task.optBoolean("notifications_enabled", true)) }
        var reminderOffsets by remember(id) { mutableStateOf(task.offsetsOf("reminder_offsets")) }
        var tags by remember(id) { mutableStateOf(task.rows("tags")) }
        var assignees by remember(id) { mutableStateOf(task.rows("assignees")) }
        var comments by remember(id, rawTask) { mutableStateOf(task.rows("comments")) }
        var writableProjects by remember(id, permission) { mutableStateOf<List<JSONObject>>(emptyList()) }
        var writableSpaces by remember(id, permission) { mutableStateOf<List<JSONObject>>(emptyList()) }

        // A saved edit (here or of a subtask) or a full sync makes the loaded row outdated.
        val savedStamp = (listOf(id) + rawTask.rows("subtasks").mapNotNull { it.stringOrNull("id") })
            .mapNotNull { optimisticTasks[it]?.stringOrNull(OVERLAY_CONFIRMED_AT) }.joinToString()
        var savedRevision by remember(id) { mutableStateOf("") }
        val openedAt = remember(id) { syncState.lastSuccess }
        LaunchedEffect(savedStamp) { if (savedStamp.isNotEmpty()) savedRevision = savedStamp }
        LaunchedEffect(savedRevision, syncState.lastSuccess) {
            if (savedRevision.isEmpty() && syncState.lastSuccess == openedAt) return@LaunchedEffect
            try {
                val latest = client.get(path, cache = true)
                if (!latest.offline) fetched = latest.obj()
            } catch (cancel: CancellationException) {
                throw cancel
            } catch (_: Exception) {
                // The overlay keeps showing the saved values.
            }
        }

        // Follow newer server values. Text the user has not saved yet is left alone.
        LaunchedEffect(rawTask) {
            if (title == lastSavedTitle) {
                title = task.label("title")
                lastSavedTitle = title
            }
            if (description == lastSavedDescription) {
                description = task.label("description", "description_excerpt")
                lastSavedDescription = description
            }
            priority = task.label("priority").ifBlank { "none" }
            projectId = task.stringOrNull("project_id").orEmpty()
            projectName = task.stringOrNull("project_name").orEmpty()
            notificationsEnabled = task.optBoolean("notifications_enabled", true)
            reminderOffsets = task.offsetsOf("reminder_offsets")
            tags = task.rows("tags")
            assignees = task.rows("assignees")
        }
        // Status and dates also follow a failed occurrence write back to the previous values.
        LaunchedEffect(current.toString()) {
            status = current.label("status").let { if (it == "todo") "open" else it }
            start = dateLabel(current.stringOrNull("start_at"))
            end = dateLabel(current.stringOrNull("end_at"))
            allDay = current.optBoolean("all_day")
        }

        // Collapsible sections (old mobile UI style, zero horizontal scroll)
        var subtasksExpanded by rememberSaveable(id) { mutableStateOf(task.rows("subtasks").isNotEmpty()) }
        var commentsExpanded by rememberSaveable(id) { mutableStateOf(true) }
        var linksExpanded by rememberSaveable(id) { mutableStateOf(false) }
        var timeExpanded by rememberSaveable(id) { mutableStateOf(false) }
        var agentsExpanded by rememberSaveable(id) { mutableStateOf(false) }

        // Load recurrence info & writable projects in background (non-blocking)
        LaunchedEffect(id, state.revision, recurrenceAttempt) {
            recurrenceLoaded = false
            recurrenceFailed = false
            try {
                val res = client.get("$path/recurrence")
                recurrenceData = if (res.value == JSONObject.NULL) null else res.obj()
                recurrenceLoaded = true
            } catch (cancel: CancellationException) {
                throw cancel
            } catch (_: Exception) {
                recurrenceFailed = true
            }
            try {
                writableSpaces = runCatching { client.get("/api/spaces", cache = true).rows("spaces") }.getOrDefault(emptyList())
                writableProjects = client.get("/api/projects", cache = true).rows("projects").filter {
                    it.stringOrNull("id") != null && it.isNull("deleted_at") && it.opt("is_completed") != true &&
                        it.opt("is_participating") != false && granted(it, client.userId, client.role, "write")
                }
            } catch (cancel: CancellationException) {
                throw cancel
            } catch (_: Exception) {
                // The project chooser stays hidden.
            }
        }

        val currentRrule = recurrenceData?.stringOrNull("rrule")
            ?: task.stringOrNull("recurrence_rrule")
            ?: task.optJSONObject("recurrence")?.stringOrNull("rrule")
        val recLabel = recurrenceDisplayLabel(currentRrule)

        fun pushTaskPatch(apiPatch: JSONObject, displayPatch: JSONObject = apiPatch): Boolean {
            if (apiPatch.length() == 0 || baseUpdatedAt.isBlank()) return false
            sync.optimisticUpdateTask(
                taskId = id,
                baseTask = task,
                apiPatch = apiPatch,
                displayPatch = displayPatch,
                baseUpdatedAt = baseUpdatedAt,
            )
            return true
        }

        fun textPatch() = taskTextPatch(title, description, lastSavedTitle, lastSavedDescription, !summaryOnly)

        fun flushPendingText() {
            val patch = textPatch()
            if (!pushTaskPatch(patch)) return
            if (patch.has("title")) lastSavedTitle = patch.text("title")
            if (patch.has("description")) lastSavedDescription = patch.text("description")
        }

        /** Stops the dispose flush from resending text that is being thrown away. */
        fun forgetPendingText() {
            lastSavedTitle = title.trim()
            lastSavedDescription = description
        }

        // Debounced autosave for title & description
        LaunchedEffect(title, description) {
            if (textPatch().length() == 0) return@LaunchedEffect
            delay(550)
            flushPendingText()
        }

        val latestFlush by rememberUpdatedState(::flushPendingText)
        DisposableEffect(id) {
            onDispose { latestFlush() }
        }

        fun leave() {
            flushPendingText()
            close()
        }

        fun leaveForSync() {
            leave()
            onSync()
        }

        fun writeOccurrence(body: JSONObject, display: JSONObject) {
            val row = occurrenceRow ?: return
            val key = occurrenceKey ?: return
            val owner = task
            val rowId = row.text("id")
            sync.writeOccurrence(
                key = key,
                rowId = rowId,
                body = body,
                display = display,
                send = {
                    verifyOccurrence(client, owner, row)
                    adoptOccurrence(row,
                        client.send("PATCH", "/api/task-occurrences/" + segment(rowId), body).obj())
                },
                latest = {
                    client.get(path, mapOf("projection" to "panel")).obj().rows("occurrences")
                        .singleOrNull { it.stringOrNull("id") == rowId }?.let { adoptOccurrence(row, it) }
                },
                onSaved = onStructuralChange,
            )
        }

        fun applyStatus(next: String) {
            if (next == status) return
            if (occurrence != null) {
                writeOccurrence(JSONObject().put("status", next), JSONObject().put("status", next))
                return
            }
            if (next == "closed" && task.rows("subtasks").any { child ->
                    val shown = optimisticTasks[child.text("id")]?.let { mergeTaskOverlay(child, it) } ?: child
                    shown.label("status") !in setOf("done", "closed")
                }) {
                confirmChildren = true
                return
            }
            status = next
            pushTaskPatch(JSONObject().put("status", next))
        }

        fun commitDates(nextStart: String, nextEnd: String, nextAllDay: Boolean) {
            val startVal: Any = wallClock(nextStart)?.toString() ?: JSONObject.NULL
            val endVal: Any = wallClock(nextEnd)?.toString() ?: JSONObject.NULL
            val dates = JSONObject()
                .put("start_at", startVal)
                .put("end_at", endVal)
                .put("all_day", nextAllDay)
            if (occurrence != null) {
                val body = JSONObject(dates.toString())
                    .put("mode", "single")
                    .put("original_start_at", occurrenceRow?.label("original_start_at", "start_at"))
                writeOccurrence(body, dates)
            } else {
                start = nextStart
                end = nextEnd
                allDay = nextAllDay
                pushTaskPatch(dates)
            }
        }

        fun commitTags(nextTags: List<JSONObject>) {
            tags = nextTags
            val ids = JSONArray(nextTags.map { it.text("id") })
            val displayTags = JSONArray(nextTags)
            pushTaskPatch(
                apiPatch = JSONObject().put("tag_ids", ids),
                displayPatch = JSONObject().put("tags", displayTags),
            )
        }

        fun commitAssignees(nextAssignees: List<JSONObject>) {
            assignees = nextAssignees
            val ids = JSONArray(nextAssignees.mapNotNull { it.stringOrNull("user_id") })
            val displayAssignees = JSONArray(nextAssignees)
            pushTaskPatch(
                apiPatch = JSONObject().put("assignee_ids", ids),
                displayPatch = JSONObject().put("assignees", displayAssignees),
            )
        }

        // Confirmation dialogs (ONLY for destructive actions & incomplete subtasks)
        if (confirmChildren) Confirm("未完了のサブタスクも一緒に完了しますか？", "まとめて完了",
            { confirmChildren = false }) {
            confirmChildren = false
            if (occurrence == null) status = "closed"
            pushTaskPatch(
                apiPatch = JSONObject().put("status", "closed").put("close_incomplete_subtasks", true),
                displayPatch = JSONObject().put("status", "closed"),
            )
        }
        fun deleteTask() {
            forgetPendingText()
            sync.optimisticDeleteTask(id, baseUpdatedAt)
            onDeleted("タスクを削除しました。")
        }
        if (discardEdits) Confirm("この端末の未送信の変更を破棄して、最新の内容を取得しますか？", "破棄する",
            { discardEdits = false }) {
            discardEdits = false
            forgetPendingText()
            state.run {
                sync.discardTask(id)
                state.refresh()
            }
        }
        if (showCancelOccurrence && occurrenceRow != null) {
            CancelOccurrenceDialog(
                client = client,
                task = task,
                row = occurrenceRow,
                state = state,
                onDismiss = { showCancelOccurrence = false },
                onCancelled = { msg -> onDeleted(msg) },
            )
        }
        if (showTagPicker && projectId.isNotBlank()) {
            TaskTagPickerDialog(
                client = client,
                projectId = projectId,
                selectedTagIds = tags.map { it.text("id") },
                onToggleTag = { tagId, tagObj ->
                    val exists = tags.any { it.text("id") == tagId }
                    val next = if (exists) tags.filterNot { it.text("id") == tagId }
                        else tags + (tagObj ?: JSONObject().put("id", tagId).put("name", tagId))
                    commitTags(next)
                },
                onDismiss = { showTagPicker = false },
            )
        }
        if (!summaryOnly && showAssigneePicker && projectId.isNotBlank()) {
            TaskAssigneePickerDialog(
                client = client,
                projectId = projectId,
                selectedUserIds = assignees.mapNotNull { it.stringOrNull("user_id") },
                onToggleUser = { userId, userObj ->
                    val exists = assignees.any { it.stringOrNull("user_id") == userId }
                    val next = if (exists) assignees.filterNot { it.stringOrNull("user_id") == userId }
                        else assignees + (userObj ?: JSONObject().put("user_id", userId))
                    commitAssignees(next)
                },
                onDismiss = { showAssigneePicker = false },
            )
        }
        if (!summaryOnly && showReminderDialog) {
            TaskReminderDialog(
                notificationsEnabled = notificationsEnabled,
                offsets = reminderOffsets,
                onChange = { nextEnabled, nextOffsets ->
                    notificationsEnabled = nextEnabled
                    reminderOffsets = nextOffsets
                    pushTaskPatch(
                        JSONObject()
                            .put("notifications_enabled", nextEnabled)
                            .put("reminder_offsets", JSONArray(nextOffsets)),
                    )
                },
                onDismiss = { showReminderDialog = false },
            )
        }
        if (showRecurrenceDialog) {
            TaskRecurrenceDialog(
                initialConfig = parseRecurrenceConfig(recurrenceData, currentRrule),
                busy = state.busy,
                onDismiss = { showRecurrenceDialog = false },
                onSave = { nextConfig ->
                    showRecurrenceDialog = false
                    // Never overwrite a rule that has not been read.
                    if (recurrenceLoaded) state.run {
                        recurrenceData = saveRecurrenceRule(client, path, recurrenceData, nextConfig)
                        onStructuralChange()
                    }
                },
            )
        }

        // Non-blocking Back & Header (NEVER blocks on sync!)
        BackHandler { leave() }
        val overflowControls = buildList<Pair<String, () -> Unit>> {
            if (occurrence != null) {
                add((if (task.label("status") == "closed") "系列全体を再開" else "系列全体を完了") to {
                    val next = if (task.label("status") == "closed") "open" else "closed"
                    if (next == "closed" && task.rows("subtasks").any { it.label("status") !in setOf("done", "closed") }) {
                        confirmChildren = true
                    } else {
                        pushTaskPatch(JSONObject().put("status", next))
                    }
                })
                if (!offline && online && occurrenceRow != null && cancellable(occurrenceRow, id)) {
                    add("この回の繰り返し予定をスキップ" to { showCancelOccurrence = true })
                }
            }
            add("最新の状態を再取得" to { state.refresh() })
            add((if (series) "系列全体を削除" else "タスクを削除") to { deleteTask() })
        }
        WorkspaceHeaderActions(
            overflowControls,
            overrideTitle = "タスク詳細",
            subtitle = projectName.ifBlank { task.stringOrNull("project_name") },
            dirty = false,
            onBack = ::leave,
        )

        val syncStatus = taskSyncStatusOf(
            syncState.pending.filter { it.table == "tasks" && it.entity == id }, id in savedTasks, failure != null,
        )
        val hasLocalUnsavedText = textPatch().length() > 0
        val occurrenceBusy = occurrenceWrite?.busy == true
        val isDone = status in setOf("closed", "done", "completed")
        val colors = MaterialTheme.colorScheme

        Column(
            Modifier.fillMaxSize().imePadding().verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp, vertical = 10.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            OfflineHint(offline)
            if (summaryOnly) {
                TextButton({ state.refresh() }) { Text(if (online) "最新の詳細を取得" else "接続を再確認") }
            }
            // 最小限の非ブロッキング自動保存ステータス表示
            if (syncStatus != TaskSyncStatus.IDLE || hasLocalUnsavedText) {
                val saving = syncStatus == TaskSyncStatus.SAVING ||
                    hasLocalUnsavedText && syncStatus in setOf(TaskSyncStatus.IDLE, TaskSyncStatus.SAVED)
                val failed = syncStatus in setOf(TaskSyncStatus.RETRYABLE_ERROR, TaskSyncStatus.NEEDS_REVIEW,
                    TaskSyncStatus.LOCAL_ERROR)
                val statusText = when (syncStatus) {
                    TaskSyncStatus.LOCAL_ERROR -> failure?.message.orEmpty()
                    TaskSyncStatus.NEEDS_REVIEW -> "未反映：同期で要確認（競合・拒否など）"
                    TaskSyncStatus.RETRYABLE_ERROR -> "未送信（通信エラー）"
                    else -> if (saving) "保存中…" else "保存済み"
                }
                FlowRow(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalArrangement = Arrangement.Center,
                ) {
                    Text(
                        statusText,
                        Modifier.align(Alignment.CenterVertically),
                        style = MaterialTheme.typography.labelSmall,
                        color = when {
                            failed -> colors.error
                            saving -> colors.primary
                            else -> MaterialTheme.aoiColors.success
                        },
                    )
                    val padding = PaddingValues(horizontal = 8.dp, vertical = 0.dp)
                    when (syncStatus) {
                        TaskSyncStatus.RETRYABLE_ERROR -> TextButton(
                            onClick = { sync.retryBackground() },
                            enabled = !syncState.running,
                            contentPadding = padding,
                        ) { Text("再試行", style = MaterialTheme.typography.labelMedium) }
                        TaskSyncStatus.NEEDS_REVIEW -> {
                            TextButton(onClick = ::leaveForSync, contentPadding = padding) {
                                Text("同期画面で確認", style = MaterialTheme.typography.labelMedium)
                            }
                            TextButton(onClick = { discardEdits = true }, enabled = !state.busy,
                                contentPadding = padding) {
                                Text("破棄して最新を取得", style = MaterialTheme.typography.labelMedium)
                            }
                        }
                        TaskSyncStatus.LOCAL_ERROR -> {
                            TextButton(
                                onClick = {
                                    val deleting = failure?.delete == true
                                    if (deleting) forgetPendingText()
                                    sync.retryLocalSave(id)
                                    if (deleting) onDeleted("タスクを削除しました。")
                                },
                                contentPadding = padding,
                            ) { Text("再試行", style = MaterialTheme.typography.labelMedium) }
                            TextButton(
                                onClick = {
                                    forgetPendingText()
                                    sync.discardLocalSave(id)
                                    state.refresh()
                                },
                                contentPadding = padding,
                            ) { Text("破棄", style = MaterialTheme.typography.labelMedium) }
                        }
                        else -> {}
                    }
                }
            }
            occurrenceWrite?.error?.let { message ->
                Notice("この回の変更は保存できませんでした。$message")
                TextButton(
                    onClick = { writeOccurrence(occurrenceWrite.body, occurrenceWrite.display) },
                    enabled = !offline && online,
                ) { Text("この回の変更を再試行") }
            }
            if (occurrenceBusy) LinearProgressIndicator(Modifier.fillMaxWidth())

            // 項目1（完了チェックボックス）＋ 項目9（タップでそのまま編集できるタイトル）
            Row(
                Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.Top,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                IconButton(
                    onClick = { applyStatus(if (isDone) "open" else "closed") },
                    modifier = Modifier.padding(top = 6.dp).size(44.dp).semantics {
                        contentDescription = if (isDone) "完了を取り消す" else "タスクを完了"
                    },
                ) {
                    val aoi = MaterialTheme.aoiColors
                    Surface(
                        shape = MaterialTheme.shapes.small,
                        color = if (isDone) aoi.success else Color.Transparent,
                        border = BorderStroke(2.dp, if (isDone) aoi.success else colors.outline),
                        modifier = Modifier.size(26.dp),
                    ) {
                        Box(contentAlignment = Alignment.Center) {
                            if (isDone) {
                                Text("✓", color = aoi.onSuccess, fontWeight = FontWeight.Bold,
                                    style = MaterialTheme.typography.labelLarge)
                            }
                        }
                    }
                }
                TextField(
                    value = title,
                    onValueChange = { title = it },
                    modifier = Modifier.weight(1f).semantics { contentDescription = "タイトル" },
                    placeholder = {
                        Text(
                            "タスク名を入力",
                            style = MaterialTheme.typography.titleLarge.copy(fontWeight = FontWeight.SemiBold),
                            color = colors.onSurfaceVariant.copy(alpha = 0.6f),
                        )
                    },
                    textStyle = MaterialTheme.typography.titleLarge.copy(
                        fontWeight = FontWeight.SemiBold,
                        color = if (isDone) colors.onSurfaceVariant else colors.onSurface,
                        textDecoration = if (isDone) TextDecoration.LineThrough else TextDecoration.None,
                    ),
                    colors = TextFieldDefaults.colors(
                        focusedContainerColor = Color.Transparent,
                        unfocusedContainerColor = Color.Transparent,
                        errorContainerColor = Color.Transparent,
                        focusedIndicatorColor = colors.primary.copy(alpha = 0.6f),
                        unfocusedIndicatorColor = Color.Transparent,
                        errorIndicatorColor = colors.error,
                    ),
                    maxLines = 4,
                    isError = title.trim().isEmpty(),
                )
            }
            if (title.trim().isEmpty()) {
                Text("タイトルを入力してください", color = colors.error, style = MaterialTheme.typography.labelSmall)
            }

            // 所属スペース／案件（階層表示・長文対応）＋ 状態・優先度・担当者の折り返し行
            if (writableProjects.isNotEmpty() && !series) {
                TaskProjectChoice(
                    label = "案件",
                    value = projectId,
                    spaces = writableSpaces,
                    projects = writableProjects,
                    enabled = true,
                    fullWidth = true,
                ) { nextProjId ->
                    if (nextProjId != projectId) {
                        val nextProj = writableProjects.firstOrNull { it.text("id") == nextProjId }
                        val nextName = nextProj?.label("name").orEmpty()
                        projectId = nextProjId
                        projectName = nextName
                        tags = emptyList()
                        pushTaskPatch(
                            apiPatch = JSONObject().put("project_id", nextProjId).put("tag_ids", JSONArray()),
                            displayPatch = JSONObject().put("project_id", nextProjId)
                                .put("project_name", nextName).put("tags", JSONArray()),
                        )
                    }
                }
            }
            FlowRow(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                TaskStatusChoice(
                    label = if (occurrence == null) "状態" else "この回",
                    value = status,
                    enabled = occurrence == null || !offline && !occurrenceBusy,
                    select = ::applyStatus,
                )
                TaskChoice(
                    label = "優先度",
                    value = priority,
                    values = priorities,
                    enabled = true,
                ) { nextPriority ->
                    if (nextPriority != priority) {
                        priority = nextPriority
                        pushTaskPatch(JSONObject().put("priority", nextPriority))
                    }
                }
                if (!summaryOnly) {
                    val assigneeLabel = when {
                        assignees.isEmpty() -> "担当: なし"
                        assignees.size == 1 -> "担当: " + assignees.first().label("display_name", "username").ifBlank { "1人" }
                        else -> "担当: ${assignees.size}人"
                    }
                    Surface(
                        onClick = { showAssigneePicker = true },
                        enabled = projectId.isNotBlank(),
                        color = colors.surface,
                        shape = MaterialTheme.shapes.small,
                        border = BorderStroke(1.dp, colors.outlineVariant.copy(alpha = 0.7f)),
                        modifier = Modifier.widthIn(max = 220.dp).heightIn(min = 44.dp),
                    ) {
                        Row(
                            Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                        ) {
                            Text(
                                assigneeLabel,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                style = MaterialTheme.typography.bodySmall,
                                color = if (projectId.isNotBlank()) colors.onSurface else colors.onSurface.copy(alpha = 0.38f),
                            )
                            Text(
                                "▾",
                                style = MaterialTheme.typography.labelSmall,
                                color = colors.onSurfaceVariant,
                            )
                        }
                    }
                }
            }

            // 項目6（カレンダー＋時刻＋繰り返し統合UI）＋ 項目7（終日トグルをダイアログ内へ）
            TaskDateFields(
                start = start,
                end = end,
                allDay = allDay,
                enabled = occurrence == null || !offline && !occurrenceBusy,
                onCommit = ::commitDates,
                recurrenceLabel = recLabel,
                onOpenRecurrence = if (recurrenceLoaded && !offline && online)
                    ({ showRecurrenceDialog = true }) else null,
            )
            if (recurrenceFailed && !offline && online) {
                TextButton({ recurrenceAttempt++ }) { Text("繰り返し設定を読み込めませんでした。再読み込み") }
            }

            // タグ（表示・追加・選択・削除をその場で自動保存・横スクロールなし）
            Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text("タグ", style = MaterialTheme.typography.labelLarge, color = colors.onSurfaceVariant)
                FlowRow(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    tags.forEach { tag ->
                        val tagId = tag.text("id")
                        TaskTagChip(
                            name = tag.label("name").ifBlank { tagId },
                            colorHex = tag.stringOrNull("color"),
                            onRemove = { commitTags(tags.filterNot { it.text("id") == tagId }) },
                        )
                    }
                    AssistChip(
                        onClick = { showTagPicker = true },
                        enabled = projectId.isNotBlank(),
                        label = { Text("＋ タグを追加", style = MaterialTheme.typography.labelMedium) },
                    )
                }
            }

            // インライン編集可能な説明（自動保存）
            Surface(
                modifier = Modifier.fillMaxWidth(),
                shape = MaterialTheme.shapes.medium,
                color = colors.surface,
                border = BorderStroke(1.dp, colors.outlineVariant.copy(alpha = 0.7f)),
            ) {
                Column(Modifier.fillMaxWidth()) {
                    Text(
                        "説明（Markdown可）",
                        modifier = Modifier.padding(start = 14.dp, end = 14.dp, top = 12.dp, bottom = 2.dp),
                        style = MaterialTheme.typography.labelMedium,
                        color = colors.onSurfaceVariant,
                    )
                    TextField(
                        value = description,
                        onValueChange = { description = it },
                        modifier = Modifier.fillMaxWidth().semantics { contentDescription = "説明" },
                        placeholder = {
                            Text(
                                "詳細メモを入力",
                                style = MaterialTheme.typography.bodyMedium,
                                color = colors.onSurfaceVariant.copy(alpha = 0.6f),
                            )
                        },
                        colors = TextFieldDefaults.colors(
                            focusedContainerColor = Color.Transparent,
                            unfocusedContainerColor = Color.Transparent,
                            disabledContainerColor = Color.Transparent,
                            focusedIndicatorColor = Color.Transparent,
                            unfocusedIndicatorColor = Color.Transparent,
                        ),
                        minLines = 3,
                        maxLines = 12,
                        // The offline summary holds only an excerpt; editing it would truncate the description.
                        readOnly = summaryOnly,
                    )
                    if (summaryOnly) {
                        Text(
                            "一部のみ表示しています。最新の詳細を取得すると編集できます。",
                            modifier = Modifier.padding(start = 14.dp, end = 14.dp, bottom = 10.dp),
                            style = MaterialTheme.typography.labelSmall,
                            color = colors.onSurfaceVariant,
                        )
                    }
                }
            }

            TaskChats(id, task, onChat)

            // 通知・リマインダー設定行（タップでダイアログ→自動保存）
            if (!summaryOnly) {
                Surface(
                    onClick = { showReminderDialog = true },
                    modifier = Modifier.fillMaxWidth(),
                    shape = MaterialTheme.shapes.medium,
                    color = colors.surface,
                    border = BorderStroke(1.dp, colors.outlineVariant.copy(alpha = 0.7f)),
                ) {
                    Row(
                        Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 12.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Text("通知", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
                        Spacer(Modifier.weight(1f))
                        Text(
                            reminderSummaryLabel(notificationsEnabled, reminderOffsets),
                            style = MaterialTheme.typography.bodySmall,
                            color = colors.onSurfaceVariant,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Text("›", style = MaterialTheme.typography.titleMedium, color = colors.onSurfaceVariant)
                    }
                }
            }

            ActionStatus(state)

            if (!summaryOnly) {
                // 縦積み折りたたみセクション（横スクロールなし・旧モバイルUI準拠）
                TaskDetailSection(
                    title = "サブタスク",
                    count = task.rows("subtasks").size,
                    expanded = subtasksExpanded,
                    onToggle = { subtasksExpanded = !subtasksExpanded },
                ) {
                    TaskChildren(sync, task) { state.refresh() }
                }

                TaskDetailSection(
                    title = "コメント",
                    count = comments.size,
                    expanded = commentsExpanded,
                    onToggle = { commentsExpanded = !commentsExpanded },
                ) {
                    if (comments.isEmpty()) {
                        Text("コメントはありません", style = MaterialTheme.typography.bodySmall,
                            color = colors.onSurfaceVariant)
                    }
                    comments.forEach { comment ->
                        Surface(
                            modifier = Modifier.fillMaxWidth(),
                            shape = MaterialTheme.shapes.small,
                            color = colors.surfaceVariant.copy(alpha = 0.4f),
                        ) {
                            Column(Modifier.fillMaxWidth().padding(10.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                SelectionContainer {
                                    Text(comment.label("content"), style = MaterialTheme.typography.bodyMedium)
                                }
                                Text(
                                    dateLabel(comment.stringOrNull("created_at")),
                                    style = MaterialTheme.typography.labelSmall,
                                    color = colors.onSurfaceVariant,
                                )
                            }
                        }
                    }
                    TextFieldLine("コメントを入力", commentDraft, { commentDraft = it }, 2, !state.busy)
                    Button({
                        val bodyText = commentDraft.trim()
                        state.run {
                            val created = client.send("POST", "$path/comments", JSONObject().put("content", bodyText)).obj()
                            comments = comments + created
                            commentDraft = ""
                        }
                    }, enabled = !state.busy && commentDraft.isNotBlank() && !offline) { Text("投稿") }
                }

                TaskDetailSection(
                    title = "添付と参照",
                    expanded = linksExpanded,
                    onToggle = { linksExpanded = !linksExpanded },
                ) {
                    TaskLinks(client, task, path, state)
                }

                TaskDetailSection(
                    title = "作業時間",
                    expanded = timeExpanded,
                    onToggle = { timeExpanded = !timeExpanded },
                ) {
                    TimeLog(client, id, state)
                }

                TaskDetailSection(
                    title = "担当エージェント",
                    expanded = agentsExpanded,
                    onToggle = { agentsExpanded = !agentsExpanded },
                ) {
                    Assignment(client, path, id, state)
                }
            } else {
                Surface(
                    modifier = Modifier.fillMaxWidth(),
                    shape = MaterialTheme.shapes.medium,
                    color = colors.surfaceVariant.copy(alpha = 0.45f),
                    border = BorderStroke(1.dp, colors.outlineVariant.copy(alpha = 0.7f)),
                ) {
                    Text(
                        "オフライン簡易データで編集中です。オンライン復帰後に最新の詳細を取得すると担当者・通知・サブタスク・コメント等が表示されます。",
                        modifier = Modifier.padding(horizontal = 12.dp, vertical = 10.dp),
                        style = MaterialTheme.typography.bodySmall,
                        color = colors.onSurfaceVariant,
                    )
                }
            }

            Spacer(Modifier.height(24.dp))
        }
    }
}

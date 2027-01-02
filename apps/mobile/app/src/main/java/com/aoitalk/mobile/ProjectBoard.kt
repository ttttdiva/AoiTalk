package com.aoitalk.mobile

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneOffset
import java.time.temporal.ChronoUnit
import java.util.UUID
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import org.json.JSONObject

/** The scope id of projects that belong to no space. It matches the server's. */
internal const val NO_SPACE = "none"
private const val BOARD_REFRESH_MS = 60_000L

internal val conflictKinds = mapOf(
    "work_time" to "作業時間が重なる", "due_day" to "Due Dateが集中", "waiting" to "相手待ち", "linked" to "連携作業",
    "file" to "同じファイルを変更中", "repository" to "同じリポジトリを変更中", "material" to "同じ資料を使用中",
    "dependency" to "前後関係",
)

/** One answer of GET /api/project-board. Times in it are Tokyo wall times without an offset. */
internal class ProjectBoard(val value: JSONObject, val offline: Boolean, scope: String) {
    private val projects = value.getJSONArray("projects").objects().associateBy { it.text("id") }
    val spaces: List<JSONObject> = value.getJSONArray("spaces").objects()
    private val conflicts = value.getJSONArray("conflicts").objects()
    val hidden: List<JSONObject> = conflicts.filter { it.optBoolean("dismissed") }
    /** Conflicts inside the scope first, then those shared with another space. The position is the number. */
    val open: List<JSONObject> = conflicts.filter { !it.optBoolean("dismissed") }
        .let { rows -> if (scope.isEmpty()) rows else rows.sortedBy { it.optBoolean("cross_space") } }
    val now: String = value.text("generated_at").take(19)
    val today: String = now.take(10)
    fun project(id: String): JSONObject? = projects[id]
    fun number(row: JSONObject): Int = open.indexOf(row) + 1
    fun ofProject(id: String): List<JSONObject> = open.filter { row -> row.rows("members").any { it.stringOrNull("project_id") == id } }
    fun ofTask(id: String): List<JSONObject> = open.filter { row -> row.rows("members").any { it.stringOrNull("task_id") == id } }
}

internal suspend fun MobileClient.projectBoard(scope: String): ProjectBoard {
    val query = if (scope.isEmpty()) emptyMap() else mapOf("space_id" to scope)
    val reply = get("/api/project-board", query, cache = true)
    return try {
        ProjectBoard(reply.obj(), reply.offline, scope)
    } catch (_: org.json.JSONException) {
        throw ProtocolError()
    }
}

internal suspend fun MobileClient.saveProjectMetadata(id: String, key: String, value: String?) {
    val body = JSONObject().put("project_metadata", JSONObject().put(key, value ?: JSONObject.NULL))
    val reply = send("PATCH", "/api/projects/" + segment(id), body).obj()
    if (reply.opt("success") != true || reply.optJSONObject("project")?.stringOrNull("id") != id) throw ProtocolError()
}

/** The fingerprint hides a conflict until its content changes; null shows it again. */
internal suspend fun MobileClient.dismissConflicts(rows: List<JSONObject>, dismissed: Boolean) {
    val changes = JSONObject()
    rows.forEach { changes.put(it.text("key"), if (dismissed) it.text("fingerprint") else JSONObject.NULL) }
    send("PATCH", "/api/users/me/settings", JSONObject().put("project_board", JSONObject().put("dismissed", changes)))
}

/** The operation id makes a repeated send of the same text the same task. */
internal suspend fun MobileClient.addProjectTask(operation: String, project: String, title: String) {
    val payload = JSONObject().put("project_id", project).put("title", title).put("status", "open")
    val reply = send("PUT", "/api/tasks/operations/" + segment(operation),
        JSONObject().put("action", "create").put("payload", payload)).obj()
    if (reply.opt("committed") != true || reply.stringOrNull("operation_id") != operation) throw ProtocolError()
}

internal class When(val text: String, val late: Boolean = false)

private fun shortDay(day: String): String = LocalDate.parse(day.take(10)).let { "${it.monthValue}/${it.dayOfMonth}" }

internal fun taskWaits(task: JSONObject): Boolean = task.stringOrNull("status") in setOf("blocked", "on_hold")

internal fun taskWhen(task: JSONObject, now: String): When {
    task.stringOrNull("card")?.let { return When(if (it == "running") "実行中" else "統合待ち") }
    if (taskWaits(task)) return When(task.optInt("idle_days").let { if (it > 0) "${it}日動きなし" else "今日更新" })
    val start = task.stringOrNull("start_at")
    val end = task.stringOrNull("end_at") ?: return When(start?.let { shortDay(it) + "〜" }.orEmpty())
    val allDay = task.optBoolean("all_day")
    val late = if (allDay) end.take(10) < now.take(10) else LocalDateTime.parse(end) < LocalDateTime.parse(now)
    val timed = start?.takeIf { !allDay && !LocalDate.parse(end.take(10)).isAfter(LocalDate.parse(it.take(10)).plusDays(1)) }
    return When((if (late) "期限切れ " else "") + (timed?.let { shortDay(it) + " " + it.substring(11, 16) } ?: shortDay(end)), late)
}

internal fun updatedLabel(value: String?, today: String): String {
    val at = value?.let { raw ->
        runCatching { OffsetDateTime.parse(raw) }.getOrElse { runCatching { LocalDateTime.parse(raw).atOffset(ZoneOffset.UTC) }.getOrNull() }
    } ?: return "—"
    val day = at.withOffsetSameInstant(ZoneOffset.ofHours(9)).toLocalDate()
    val ago = ChronoUnit.DAYS.between(day, LocalDate.parse(today))
    return when {
        ago <= 0 -> "今日"
        ago == 1L -> "昨日"
        ago < 31 -> "${ago}日前"
        else -> "${day.monthValue}/${day.dayOfMonth}"
    }
}

/** Projects of the scope: conflicts to act on first, then the nearest date, then the newest change. */
internal fun boardProjects(
    rows: List<JSONObject>, board: ProjectBoard?, scope: String, search: String, completed: Boolean,
): List<JSONObject> {
    val term = search.trim()
    return rows.filter { row ->
        (scope.isEmpty() || (row.stringOrNull("space_id") ?: NO_SPACE) == scope) &&
            (completed || term.isNotEmpty() || !row.optBoolean("is_completed")) &&
            (term.isEmpty() || (listOf(row.stringOrNull("name"), row.stringOrNull("description"),
                board?.project(row.text("id"))?.optJSONObject("purpose")?.stringOrNull("text")) +
                board?.project(row.text("id"))?.rows("next").orEmpty().map { it.stringOrNull("title") })
                .any { it?.contains(term, true) == true })
    }.sortedWith(compareBy<JSONObject> { it.optBoolean("is_completed") }
        .thenBy { row -> board?.ofProject(row.text("id")).orEmpty().none { it.stringOrNull("level") == "act" } }
        .thenBy { row ->
            val view = board?.project(row.text("id"))
            (view?.rows("next").orEmpty().mapNotNull { it.stringOrNull("end_at")?.take(10) } +
                view?.rows("schedule").orEmpty().mapNotNull { it.stringOrNull("date") }).minOrNull() ?: "9999"
        }
        .thenByDescending { board?.project(it.text("id"))?.stringOrNull("updated_at") ?: it.stringOrNull("updated_at").orEmpty() })
}

/** Keeps the last board while a refresh runs or fails. */
internal class BoardState {
    var board by mutableStateOf<ProjectBoard?>(null)
    var failure by mutableStateOf<String?>(null)
    /** The space was deleted or is no longer readable. */
    var missing by mutableStateOf(false)
}

@Composable
internal fun rememberBoard(client: MobileClient, scope: String, vararg revision: Any?): BoardState {
    val permissions by client.permissionRevision.collectAsStateWithLifecycle()
    val state = remember(client, scope, permissions) { BoardState() }
    // A refused request also raises permissionRevision, so the answer outlives the state. Asking again would never end.
    val refused = remember(client, scope, *revision) { mutableStateOf(false) }
    LaunchedEffect(state, *revision) {
        while (!refused.value) {
            try {
                state.board = client.projectBoard(scope)
                state.failure = null
            } catch (cancel: CancellationException) {
                throw cancel
            } catch (error: Exception) {
                state.failure = failureMessage(error)
                if (error is RequestError && error.status in setOf(403, 404)) refused.value = true
            }
            if (!refused.value) delay(BOARD_REFRESH_MS)
        }
        state.failure = "スペースを表示できません。"
        state.missing = true
    }
    return state
}

@Composable
internal fun BoardNotice(state: BoardState) {
    val board = state.board
    when {
        board?.offline == true -> Notice("オフラインです。${shortDay(board.today)} ${board.now.substring(11, 16)} 時点の内容を表示しています。")
        state.failure != null -> Notice(if (board == null) state.failure else "更新できませんでした。前回の内容を表示しています。")
        board == null -> LinearProgressIndicator(Modifier.fillMaxWidth())
    }
}

@Composable
internal fun ScopeColorDot(row: JSONObject?) {
    val tint = workspaceColor(row)?.let(::Color) ?: MaterialTheme.colorScheme.outline
    Box(Modifier.size(10.dp).background(tint, CircleShape))
}

@Composable
private fun levelColor(row: JSONObject): Color =
    if (row.stringOrNull("level") == "act") MaterialTheme.aoiColors.danger else MaterialTheme.aoiColors.warning

@Composable
private fun ConflictNumber(number: Int, row: JSONObject) {
    val color = levelColor(row)
    val act = row.stringOrNull("level") == "act"
    Box(Modifier.size(20.dp).then(if (act) Modifier.background(color, CircleShape) else Modifier.border(1.5.dp, color, CircleShape))
        .semantics { contentDescription = "バッティング$number" }, contentAlignment = Alignment.Center) {
        Text(number.toString(), style = MaterialTheme.typography.labelSmall, fontWeight = FontWeight.Bold,
            color = if (act) MaterialTheme.aoiColors.onDanger else color)
    }
}

@Composable
internal fun ConflictList(
    client: MobileClient, board: ProjectBoard, rows: List<JSONObject>, projects: Map<String, JSONObject>, scope: String,
    saved: () -> Unit, open: (String) -> Unit,
) {
    val action = rememberAction(client, scope)
    var all by rememberSaveable(scope) { mutableStateOf(false) }
    val editable = !board.offline && !action.busy
    val acts = rows.count { it.stringOrNull("level") == "act" }
    Row(horizontalArrangement = Arrangement.spacedBy(10.dp), verticalAlignment = Alignment.CenterVertically) {
        Text("バッティング", style = MaterialTheme.typography.titleSmall)
        if (rows.isNotEmpty()) Text("要対応 $acts　注意 ${rows.size - acts}", style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
    if (rows.isEmpty()) Text("バッティングはありません", style = MaterialTheme.typography.bodyMedium,
        color = MaterialTheme.colorScheme.onSurfaceVariant)
    (if (all) rows else rows.take(3)).forEach { row ->
        key(row.text("key")) {
            var expanded by rememberSaveable { mutableStateOf(false) }
            var menu by remember { mutableStateOf(false) }
            Row(Modifier.fillMaxWidth().clickable { expanded = !expanded }.padding(vertical = 8.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                ConflictNumber(board.number(row), row)
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    Text(row.text("summary"), style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(if (row.stringOrNull("level") == "act") "要対応" else "注意", color = levelColor(row),
                            style = MaterialTheme.typography.labelMedium)
                        Text(conflictKinds[row.stringOrNull("kind")].orEmpty() +
                            (if (row.optBoolean("cross_space") && scope.isNotEmpty()) "　ほかのスペースと" else ""),
                            style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    if (expanded) row.rows("members").forEach { member ->
                        Text(listOfNotNull(projects[member.stringOrNull("project_id")]?.stringOrNull("name"),
                            member.stringOrNull("title"), member.stringOrNull("note")).joinToString("　"),
                            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
                Box {
                    IconButton({ menu = true }, Modifier.size(40.dp).semantics {
                        contentDescription = "バッティング${board.number(row)}の操作"
                    }) { Mark("more") }
                    DropdownMenu(menu, { menu = false }) {
                        DropdownMenuItem({ Text("問題なしにする") }, enabled = editable, onClick = {
                            menu = false
                            action.run { client.dismissConflicts(listOf(row), true); saved() }
                        })
                        row.rows("members").mapNotNull { projects[it.stringOrNull("project_id")] }.distinctBy { it.text("id") }.forEach { project ->
                            DropdownMenuItem({ Text(project.text("name") + " を開く") }, onClick = { menu = false; open(project.text("id")) })
                        }
                    }
                }
            }
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
        }
    }
    if (!all && rows.size > 3) TextButton({ all = true }) { Text("ほか ${rows.size - 3}件を表示") }
    if (board.hidden.isNotEmpty()) TextButton({
        action.run { client.dismissConflicts(board.hidden, false); saved() }
    }, enabled = editable) { Text("問題なしにした ${board.hidden.size}件を戻す") }
    Notice(action.message)
}

/** An unloaded board does not mean an unwritten purpose. */
internal fun purposeMissing(known: Boolean, failed: Boolean): String =
    if (known) "目的は未記入です" else if (failed) "目的を確認できませんでした" else "読み込み中…"

/** The purpose is edited where it is shown, in the same box and text style. */
@Composable
internal fun PurposeLine(client: MobileClient, project: JSONObject, state: BoardState, saved: () -> Unit) {
    val board = state.board
    val id = project.text("id")
    val known = board?.project(id)?.optJSONObject("purpose")
    val value = known?.stringOrNull("text") ?: project.optJSONObject("metadata")?.stringOrNull("purpose").orEmpty()
    val manual = known?.stringOrNull("source") == "manual"
    val action = rememberAction(client, id)
    val focus = LocalFocusManager.current
    var draft by rememberSaveable(id) { mutableStateOf<String?>(null) }
    val editable = known != null && !board.offline && granted(project, client.userId, client.role, "manage_settings")
    val style = MaterialTheme.typography.bodyMedium.copy(
        color = if (draft == null && !manual) MaterialTheme.colorScheme.onSurfaceVariant else MaterialTheme.colorScheme.onSurface)
    val latest by rememberUpdatedState(value)
    fun typed() = draft?.replace(Regex("\\s*\\n\\s*"), " ")?.trim()
    // The draft stays visible until the refreshed board carries the same text.
    LaunchedEffect(value) { if (typed() == value) draft = null }
    fun save() {
        if (typed() == latest) draft = null
        if (draft == null) return
        action.run {
            var sent: String? = null
            // Text typed while a save was running is sent after it.
            while (true) {
                val text = typed()?.takeIf { it != sent } ?: break
                client.saveProjectMetadata(id, "purpose", text.ifEmpty { null })
                sent = text
            }
            saved()
        }
    }
    val text = draft ?: value
    if (!editable) Text(text.ifEmpty { purposeMissing(known != null, state.failure != null) }, Modifier.padding(vertical = 4.dp), style = style)
    else BasicTextField(text, { if (it.length <= 120) draft = it }, Modifier.fillMaxWidth()
        .semantics { contentDescription = project.text("name") + "の目的" }
        .onPreviewKeyEvent { event ->
            (event.key == Key.Enter || event.key == Key.NumPadEnter).also { if (it && event.type == KeyEventType.KeyDown) focus.clearFocus() }
        }
        .onFocusChanged { if (!it.isFocused) save() }.padding(vertical = 4.dp),
        textStyle = style, cursorBrush = SolidColor(MaterialTheme.colorScheme.primary),
        keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done), keyboardActions = KeyboardActions { focus.clearFocus() },
        decorationBox = { field ->
            Box {
                if (text.isEmpty()) Text("目的が未記入です。1文で書く", style = style, color = MaterialTheme.colorScheme.onSurfaceVariant)
                field()
            }
        })
    action.message?.let { failure ->
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(failure, Modifier.weight(1f), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.aoiColors.danger)
            TextButton(::save) { Text("再試行") }
        }
    }
}

@Composable
internal fun NextTasks(
    client: MobileClient, project: JSONObject, board: ProjectBoard, openTask: (String) -> Unit, saved: () -> Unit, moved: () -> Unit,
) {
    val id = project.text("id")
    val view = board.project(id) ?: return
    val next = view.rows("next")
    val action = rememberAction(client, id)
    var title by rememberSaveable(id) { mutableStateOf("") }
    var operation by rememberSaveable(id) { mutableStateOf<Pair<String, String>?>(null) }
    val joined = project.opt("is_participating") != false
    if (project.optBoolean("is_completed")) return
    if (next.isEmpty()) {
        Text("次にやることが決まっていません", style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.aoiColors.warning)
        if (joined && !board.offline && granted(project, client.userId, client.role, "write")) OutlinedTextField(
            title, { title = it.take(255) }, Modifier.fillMaxWidth(), singleLine = true, enabled = !action.busy,
            placeholder = { Text("次にやることを書く（タスクになります）") },
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done), keyboardActions = KeyboardActions {
                val name = title.trim()
                if (name.isNotEmpty()) action.run {
                    val send = operation?.takeIf { it.first == name } ?: (name to UUID.randomUUID().toString())
                    operation = send
                    client.addProjectTask(send.second, id, name)
                    operation = null
                    title = ""
                    saved()
                    // The server gives a project without a space one together with its first task.
                    if (project.stringOrNull("space_id") == null) moved()
                }
            })
    }
    next.forEachIndexed { index, task ->
        val taskId = task.text("task_id")
        val time = taskWhen(task, board.now)
        Row(Modifier.fillMaxWidth().heightIn(min = 40.dp).clickable(enabled = joined) { openTask(taskId) },
            horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(when {
                task.stringOrNull("card") != null -> "▶"
                taskWaits(task) -> "❚❚"
                task.stringOrNull("status") in setOf("in_progress", "review") -> "●"
                else -> "○"
            }, Modifier.width(20.dp), style = MaterialTheme.typography.labelMedium,
                color = if (taskWaits(task)) MaterialTheme.aoiColors.warning else MaterialTheme.colorScheme.primary)
            board.ofTask(taskId).forEach { ConflictNumber(board.number(it), it) }
            Text(task.text("title"), Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium, maxLines = 2,
                overflow = TextOverflow.Ellipsis, fontWeight = if (index == 0) FontWeight.SemiBold else null)
            Text(time.text, style = MaterialTheme.typography.labelMedium,
                color = if (time.late) MaterialTheme.aoiColors.danger else MaterialTheme.colorScheme.onSurfaceVariant)
            if (index == 0 && !board.offline && granted(project, client.userId, client.role, "manage_settings"))
                FocusPicker(client, id, view, action, saved)
        }
    }
    Notice(action.message)
}

@Composable
private fun FocusPicker(client: MobileClient, id: String, view: JSONObject, action: Action, saved: () -> Unit) {
    var menu by remember { mutableStateOf(false) }
    val chosen = view.rows("next").firstOrNull()?.takeIf { view.stringOrNull("focus_source") == "manual" }?.text("task_id")
    fun choose(task: String?) {
        menu = false
        action.run { client.saveProjectMetadata(id, "focus_task_id", task); saved() }
    }
    Box {
        TextButton({ menu = true }, Modifier.semantics { contentDescription = "直近を選び直す" }, enabled = !action.busy,
            contentPadding = PaddingValues(0.dp)) { Text("▾") }
        DropdownMenu(menu, { menu = false }) {
            DropdownMenuItem({ Text((if (chosen == null) "✓ " else "") + "自動で選ぶ") }, { choose(null) })
            Load(client, id, fetch = {
                client.get("/api/tasks", mapOf("project_id" to id, "unfinished" to "true", "projection" to "compact", "limit" to "100")).rows("tasks")
            }) { tasks ->
                tasks.forEach { task ->
                    DropdownMenuItem({ Text((if (task.text("id") == chosen) "✓ " else "") + task.text("title")) }, { choose(task.text("id")) })
                }
            }
        }
    }
}

/** One project of the board: name, progress, purpose and what comes next. */
@Composable
internal fun BoardProject(
    client: MobileClient, project: JSONObject, state: BoardState, status: String?,
    open: () -> Unit, openTask: (String) -> Unit, saved: () -> Unit,
) {
    val board = state.board
    val view = board?.project(project.text("id"))
    Column(Modifier.fillMaxWidth().padding(vertical = 10.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(Modifier.fillMaxWidth().clickable(onClick = open).heightIn(min = 40.dp), verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            ScopeColorDot(project)
            Text(project.text("name"), Modifier.weight(1f), style = MaterialTheme.typography.titleMedium, maxLines = 2,
                overflow = TextOverflow.Ellipsis)
            if (!status.isNullOrBlank()) Text(status, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.primary)
        }
        view?.optJSONObject("progress")?.let { progress ->
            val total = progress.optInt("total")
            val done = progress.optInt("done")
            LinearProgressIndicator({ if (total > 0) done.toFloat() / total else 0f },
                Modifier.fillMaxWidth().height(3.dp).background(Color.Transparent, RoundedCornerShape(2.dp)))
            Text((if (total > 0) "完了 $done/$total" else "タスクなし") + "　更新 " +
                updatedLabel(view.stringOrNull("updated_at"), board.today),
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        PurposeLine(client, project, state, saved)
        if (board != null) NextTasks(client, project, board, openTask, saved, open)
    }
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
}

package com.aoitalk.mobile

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import org.json.JSONObject
import java.time.LocalDate
import java.time.LocalDateTime

private val statuses = listOf("all" to "すべて", "open" to "オープン", "in_progress" to "進行中",
    "on_hold" to "保留", "review" to "レビュー", "closed" to "完了済み",
    "waiting_next_occurrence" to "次回待ち", "including" to "完了・次回待ちも表示")
private val boundaries = listOf("beforeOrOn" to "以前", "afterOrOn" to "以降", "before" to "より前",
    "after" to "より後", "on" to "当日", "set" to "設定あり", "unset" to "未設定")
private val dates = listOf("yesterday" to "昨日", "today" to "今日", "tomorrow" to "明日", "custom" to "日付指定")
internal val closedStates = setOf("closed", "cancelled", "done", "completed", "canceled")

// List fields describe the effective occurrence. Do not change the source
// dates used when editing a recurrence template or rendering the calendar.
internal fun JSONObject.taskListDate(field: String): String? =
    stringOrNull("effective_$field") ?: stringOrNull(field)

internal fun JSONObject.taskListAllDay(): Boolean =
    opt("effective_all_day") as? Boolean ?: optBoolean("all_day")

internal data class TaskDateRule(
    val field: String = "end_at", val op: String = "beforeOrOn", val value: String = "today",
) {
    fun boundary(day: LocalDate): LocalDate? = when (value) {
        "today" -> day
        "tomorrow" -> day.plusDays(1)
        "yesterday" -> day.minusDays(1)
        else -> runCatching { LocalDate.parse(value) }.getOrNull()
    }
    fun matches(row: JSONObject, day: LocalDate): Boolean {
        val raw = row.taskListDate(field)
        if (op == "set") return raw != null
        if (op == "unset") return raw == null
        val actual = raw?.let { runCatching { LocalDate.parse(it.take(10)) }.getOrNull() } ?: return false
        val target = boundary(day) ?: return false
        return when (op) {
            "beforeOrOn" -> actual <= target
            "afterOrOn" -> actual >= target
            "before" -> actual < target
            "after" -> actual > target
            else -> actual == target
        }
    }
}

internal data class TaskFilters(
    val status: String = "all", val future: Boolean = false, val overdue: Boolean = false,
    val any: Boolean = false, val rules: List<TaskDateRule> = emptyList(),
) {
    val unfinished get() = status !in setOf("closed", "waiting_next_occurrence", "including")
    fun matches(row: JSONObject, now: LocalDateTime): Boolean {
        val actual = row.label("effective_status", "status")
        val today = now.toLocalDate()
        val include = when (status) {
            "all" -> actual !in closedStates && actual != "waiting_next_occurrence"
            "including" -> true
            "open" -> actual == "todo" || actual == "open"
            "closed" -> actual in closedStates
            else -> actual == status
        }
        if (!include) return false
        val start = row.taskListDate("start_at")?.take(10)
        if (!future && start != null && start > today.toString()) return false
        if (overdue) {
            val due = row.taskListDate("end_at") ?: return false
            if (actual in closedStates) return false
            val expired = runCatching {
                if (row.taskListAllDay() || due.length == 10) LocalDate.parse(due.take(10)) < today
                else LocalDateTime.parse(due.take(19)) < now
            }.getOrDefault(false)
            if (!expired) return false
        }
        return if (any && rules.isNotEmpty()) rules.any { it.matches(row, today) }
            else rules.all { it.matches(row, today) }
    }
}

@Composable
private fun TaskGlyph(kind: String) {
    val color = LocalContentColor.current
    Canvas(Modifier.size(19.dp)) {
        val unit = size.width / 24f
        fun line(x: Int, y: Int, a: Int, b: Int) =
            drawLine(color, Offset(x * unit, y * unit), Offset(a * unit, b * unit), 2 * unit, StrokeCap.Round)
        when (kind) {
            "search" -> {
                drawCircle(color, 6.5f * unit, Offset(10 * unit, 10 * unit), style = Stroke(2 * unit))
                line(15, 15, 21, 21)
            }
            "filter" -> { line(3, 6, 21, 6); line(7, 12, 17, 12); line(10, 18, 14, 18) }
            else -> {
                line(3, 5, 21, 5); line(3, 9, 21, 9); line(3, 5, 3, 20); line(21, 5, 21, 20)
                line(3, 20, 21, 20); line(7, 3, 7, 7); line(17, 3, 17, 7)
                if (kind == "dates") { line(8, 13, 16, 13); line(11, 16, 13, 16) }
            }
        }
    }
}

@Composable
internal fun TaskFilterBar(
    filters: TaskFilters, set: (TaskFilters) -> Unit,
    query: String, search: (String) -> Unit,
) {
    var expanded by rememberSaveable { mutableStateOf(false) }
    var menu by remember { mutableStateOf(false) }
    var conditions by rememberSaveable { mutableStateOf(false) }
    val colors = MaterialTheme.colorScheme
    CurrentHeader.current?.let { header ->
        val counts = TaskCountRequest(filters, query.trim())
        SideEffect { header.taskCounts = counts }
    }
    BackHandler(expanded || conditions) { expanded = false; conditions = false }
    if (expanded) {
        val focus = remember { FocusRequester() }
        LaunchedEffect(Unit) { focus.requestFocus() }
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            OutlinedTextField(query, search, Modifier.weight(1f).focusRequester(focus), singleLine = true,
                placeholder = { Text("タイトル・説明・タグを検索", maxLines = 1) },
                trailingIcon = { if (query.isNotEmpty()) TextButton({ search("") }) { Text("クリア") } })
            TextButton({ expanded = false }) { Text("閉じる") }
        }
        return
    }
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceEvenly,
        verticalAlignment = Alignment.CenterVertically) {
        IconButton({ expanded = true; conditions = false }, Modifier.size(40.dp).semantics {
            contentDescription = if (query.isBlank()) "タスクを検索" else "検索中　$query"
        }) {
            CompositionLocalProvider(LocalContentColor provides if (query.isBlank()) colors.onSurface else colors.primary) {
                TaskGlyph("search")
            }
        }
        Box {
            Row(Modifier.widthIn(max = 104.dp).heightIn(min = 44.dp).clickable(role = Role.Button) { menu = true },
                verticalAlignment = Alignment.CenterVertically) {
                TaskGlyph("filter")
                Text("状態: " + statuses.first { it.first == filters.status }.second,
                    style = MaterialTheme.typography.labelMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
            AoiDropdownMenu(
                expanded = menu,
                onDismissRequest = { menu = false },
                entries = statuses.map { (key, text) ->
                    val statusDot = when (key) {
                        "open", "in_progress", "on_hold", "closed" -> taskStatusColor(key)
                        "review" -> MaterialTheme.aoiColors.info
                        "waiting_next_occurrence" -> MaterialTheme.colorScheme.outline
                        else -> null
                    }
                    AoiMenuEntry(
                        label = text,
                        selected = filters.status == key,
                        leadingDotColor = statusDot,
                        leadingDotSize = 9.dp,
                        onClick = { set(filters.copy(status = key)) },
                    )
                },
            )
        }
        TextButton({ set(filters.copy(future = !filters.future)) }, Modifier.semantics { contentDescription = "未来を表示" },
            contentPadding = PaddingValues(horizontal = 4.dp),
            colors = ButtonDefaults.textButtonColors(contentColor = if (filters.future) colors.primary else colors.onSurfaceVariant)) {
            TaskGlyph("future")
            Text(" 未来", style = MaterialTheme.typography.labelMedium)
        }
        IconButton({ conditions = !conditions }, Modifier.size(40.dp).semantics { contentDescription = "日付・Due Dateの条件" }) {
            CompositionLocalProvider(LocalContentColor provides if (conditions || filters.overdue || filters.rules.isNotEmpty())
                colors.primary else colors.onSurfaceVariant) { TaskGlyph("dates") }
        }
    }
    if (conditions) {
        Column(Modifier.fillMaxWidth().heightIn(max = 240.dp).verticalScroll(rememberScrollState())) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Checkbox(filters.overdue, { set(filters.copy(overdue = it)) })
                Text("期限超過のみ", style = MaterialTheme.typography.bodySmall, modifier = Modifier.weight(1f))
                if (filters.rules.size > 1) TextButton({ set(filters.copy(any = !filters.any)) }) {
                    Text(if (filters.any) "OR" else "AND")
                }
                TextButton({ set(filters.copy(overdue = false, rules = emptyList(), any = false)) }) { Text("解除") }
            }
            filters.rules.forEachIndexed { i, rule ->
                fun replace(next: TaskDateRule) = set(filters.copy(rules = filters.rules.toMutableList().apply { this[i] = next }))
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    OptionPicker("", rule.field, listOf("start_at" to "Start Date", "end_at" to "Due Date")) { replace(rule.copy(field = it)) }
                    OptionPicker("", rule.op, boundaries) { replace(rule.copy(op = it)) }
                    TextButton({ set(filters.copy(rules = filters.rules.filterIndexed { index, _ -> index != i })) }) { Text("削除") }
                }
                if (rule.op != "set" && rule.op != "unset") {
                    val preset = dates.firstOrNull { it.first == rule.value }?.first ?: "custom"
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        OptionPicker("", preset, dates) { replace(rule.copy(value = if (it == "custom") LocalDate.now().toString() else it)) }
                        if (preset == "custom") OutlinedTextField(rule.value, { replace(rule.copy(value = it)) },
                            Modifier.weight(1f), singleLine = true, isError = rule.boundary(LocalDate.now()) == null,
                            label = { Text("YYYY-MM-DD") })
                    }
                }
            }
            Row {
                TextButton({ set(filters.copy(rules = filters.rules + TaskDateRule())) }) { Text("＋ 条件を追加") }
                TextButton({ conditions = false }) { Text("閉じる") }
            }
        }
    }
    HorizontalDivider()
}

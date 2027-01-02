package com.aoitalk.mobile

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import org.json.JSONObject
import java.time.Instant
import java.time.LocalDate
import java.time.YearMonth
import java.util.Locale
import java.util.UUID

private val dimensions = listOf("by_task" to "タスク別", "by_day" to "日別", "by_user" to "利用者別", "by_project" to "プロジェクト別")
private data class WorkReport(
    val report: JSONObject, val entries: List<JSONObject>, val scheduled: List<JSONObject>,
    val writers: Set<String>, val revision: Long, val received: Instant,
)

private data class TimelineItem(val scheduled: Boolean, val row: JSONObject, val whenText: String)

private fun timeWindow(row: JSONObject): String {
    val start = timerInput(timerInstant(row.stringOrNull("started_at")))
    val end = timerInput(timerInstant(row.stringOrNull("ended_at")))
    return start + " 〜 " + when {
        row.isNull("ended_at") -> "計測中"
        start.take(10) == end.take(10) -> end.takeLast(5)
        else -> end
    }
}

@Composable
internal fun ReportsScreen(client: MobileClient, initialFinance: Boolean = false, openTask: (String) -> Unit = {},
                           openDocs: (String) -> Unit = {}) {
    val project by client.projectId.collectAsStateWithLifecycle()
    val space by client.spaceId.collectAsStateWithLifecycle()
    val online by client.online.collectAsStateWithLifecycle()
    val permission by client.permissionRevision.collectAsStateWithLifecycle()
    val filter = mobilePeriodFilter(project, space)
    var finance by rememberSaveable(client.scope, initialFinance) { mutableStateOf(initialFinance) }
    var timeline by rememberSaveable(client.scope) { mutableStateOf(false) }
    var range by rememberSaveable(client.scope) { mutableStateOf("7d") }
    var timelineDays by rememberSaveable(client.scope) { mutableIntStateOf(7) }
    var showFrames by rememberSaveable(client.scope) { mutableStateOf(false) }
    var month by rememberSaveable(client.scope) { mutableStateOf(YearMonth.now().toString()) }
    var customFrom by rememberSaveable(client.scope) { mutableStateOf(LocalDate.now().minusDays(6).toString()) }
    var customTo by rememberSaveable(client.scope) { mutableStateOf(LocalDate.now().toString()) }
    var revision by remember(client.scope) { mutableIntStateOf(0) }
    var manual by remember(filter, permission) { mutableStateOf(false) }
    var editing by remember(filter, permission) { mutableStateOf<JSONObject?>(null) }
    var deleting by remember(filter, permission) { mutableStateOf<JSONObject?>(null) }
    val action = rememberAction(client.scope, filter, permission)
    var now by remember { mutableStateOf(Instant.now()) }
    val today = now.atZone(java.time.ZoneId.systemDefault()).toLocalDate()
    LaunchedEffect(client.scope) {
        while (true) { delay(60_000); now = Instant.now() }
    }
    if (finance) {
        if (!initialFinance) {
            BackHandler { finance = false }
            WorkspaceHeaderActions(emptyList(), overrideTitle = "家計簿", onBack = { finance = false })
        }
        Column(Modifier.fillMaxSize()) { Finance(client, openDocs) }
        return
    }
    if (manual || editing != null) {
        val existing = editing
        var dirty by remember { mutableStateOf(false) }
        var confirm by remember { mutableStateOf(false) }
        fun close() { manual = false; editing = null }
        fun leave() {
            if (!action.busy) {
                if (dirty) confirm = true else close()
            }
        }
        WorkspaceHeaderActions(emptyList(), overrideTitle = if (manual) "手動時間を追加" else "時間記録を編集",
            dirty = dirty || action.busy, onBack = ::leave)
        BackHandler { leave() }
        if (confirm) Confirm("入力中の時間記録を破棄しますか？", "破棄", { confirm = false }, ::close)
        Sheet {
            ActionStatus(action)
            ReportEdit(client, filter, existing, action, online, permission, close = ::close, changed = { dirty = it })
        }
        return
    }
    val otherPage: (() -> Unit)? = if (timeline) ({ timeline = false }) else null
    BackHandler(enabled = timeline) { timeline = false }
    WorkspaceHeaderActions(
        buildList {
            if (online) add("手動時間を追加" to { manual = true })
            add("集計を更新" to { action.refresh() })
            add("月別に表示" to { timeline = false; range = "month"; revision++ })
            add("家計簿" to { finance = true })
        },
        overrideTitle = if (timeline) "タイムライン" else null, onBack = otherPage, dirty = action.busy,
    )
    PeriodSettings(client, "reports_view", revision, {
        JSONObject().put("range", range).put("timeline_days", timelineDays).put("show_schedule_frames", showFrames)
            .put("custom_from", customFrom).put("custom_to", customTo)
    }) { settings ->
        settings.stringOrNull("range")?.takeIf { it in listOf("7d","30d","custom","month") }?.let { range = it }
        timelineDays = if (settings.optInt("timeline_days") == 30) 30 else 7
        showFrames = settings.optBoolean("show_schedule_frames")
        settings.stringOrNull("custom_from")?.takeIf { runCatching { LocalDate.parse(it) }.isSuccess }?.let { customFrom = it }
        settings.stringOrNull("custom_to")?.takeIf { runCatching { LocalDate.parse(it) }.isSuccess }?.let { customTo = it }
    }
    val period = if (timeline) "${timelineDays}d" else range
    val yearMonth = YearMonth.parse(month)
    val interval = runCatching {
        when (period) {
            "custom" -> LocalDate.parse(customFrom) to LocalDate.parse(customTo)
            "month" -> yearMonth.atDay(1) to yearMonth.atEndOfMonth()
            else -> today.minusDays(if (period == "30d") 29L else 6L) to today
        }.also { require(!it.second.isBefore(it.first)) }
    }.getOrNull()
    Column(Modifier.fillMaxSize().padding(horizontal = 6.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(top = 8.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
            for (n in listOf(7, 30)) {
                ReportChip("${n}日", period == "${n}d") {
                    if (timeline) timelineDays = n else range = "${n}d"
                    revision++
                }
            }
            if (!timeline) {
                ReportChip("期間指定", period == "custom") {
                    range = if (range == "custom") "7d" else "custom"
                    revision++
                }
                TextButton({ timeline = true }, contentPadding = PaddingValues(horizontal = 6.dp)) { Text("タイムライン") }
            }
        }
        if (timeline) Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text("予定時間の枠を表示", Modifier.weight(1f), style = MaterialTheme.typography.bodySmall)
            Switch(showFrames, { showFrames = it; revision++ }, Modifier.semantics { contentDescription = "予定時間の枠を表示" })
        }
        if (period == "custom") Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedTextField(customFrom, { customFrom = it; revision++ }, Modifier.weight(1f), label = { Text("開始日") }, singleLine = true)
            OutlinedTextField(customTo, { customTo = it; revision++ }, Modifier.weight(1f), label = { Text("終了日") }, singleLine = true)
        }
        if (period == "month") Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            TextButton({ month = yearMonth.minusMonths(1).toString() }) { Text("前月") }
            TextButton({ month = YearMonth.now().toString() }) { Text("$month　今月") }
            TextButton({ month = yearMonth.plusMonths(1).toString() }) { Text("翌月") }
        }
        ActionStatus(action)
        if (interval == null) {
            Notice("開始日と終了日を YYYY-MM-DD の順に指定してください。")
            return@Column
        }
        val (first, last) = interval
        val query = filter + reportBounds(first, last)
        val frames = timeline && showFrames
        Load(client.scope, query, action.revision, frames, fetch = {
            val generation = client.permissionRevision.value
            val raw = client.get("/api/reports/time", query).obj()
            val entries = client.get("/api/time-entries", query).array().objects().filter { row ->
                periodRowMatches(row, filter) && row.stringOrNull("id") != null
            }
            val scheduled = if (frames) client.taskSummaries(filter + mapOf(
                "schedule_from" to first.atStartOfDay().toString(),
                "schedule_to" to last.atTime(23,59,59).toString(), "filter_fields" to "true",
            ), cache = false).array().objects().filter { row ->
                val from = row.label("effective_start_at", "start_at").take(10)
                val to = row.label("effective_end_at", "end_at").take(10)
                from.isNotBlank() && to.isNotBlank() && from <= last.toString() && to >= first.toString()
            } else emptyList()
            val writers = if (entries.isNotEmpty()) try { client.periodWriters() }
                catch (cancel: CancellationException) { throw cancel } catch (_: Exception) { emptySet() } else emptySet()
            if (generation != client.permissionRevision.value) throw RequestError(409)
            WorkReport(raw, entries, scheduled, writers, generation, Instant.now())
        }) { loaded ->
            if (loaded.revision != permission) {
                TextButton({ action.refresh() }) { Text("権限が変わりました。再取得") }
                return@Load
            }
            val total = loaded.report.getJSONObject("summary")
            val count = total.optInt("entry_count")
            val active = total.optInt("active_entries")
            val extra = if (last >= today) durationSecondsSince(loaded.received, now) * active else 0L
            val seconds = total.optLong("total_seconds") + extra
            fun writable(row: JSONObject) = online && row.label("user_id") == client.userId &&
                row.stringOrNull("project_id") in loaded.writers && row.label("source") != "remote"
            deleting?.let { row ->
                if (writable(row)) Confirm("「" + row.label("task_title") + "」の時間記録を削除しますか？", "削除", { deleting = null }) {
                    if (action.busy) return@Confirm
                    action.run {
                        if (permission != loaded.revision || !writable(row)) throw RequestError(409)
                        client.send("DELETE", "/api/time-entries/" + segment(row.text("id")))
                        deleting = null
                        action.refresh("時間記録を削除しました。")
                    }
                }
            }
            LazyColumn(Modifier.fillMaxSize(), verticalArrangement = Arrangement.spacedBy(10.dp),
                contentPadding = PaddingValues(bottom = 24.dp)) {
                if (!timeline) {
                    item {
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            SummaryValue("合計時間", workDuration(seconds))
                            SummaryValue("記録数", count.toString())
                            SummaryValue("計測中", active.toString())
                        }
                    }
                    for ((key, title) in dimensions) {
                        val rows = loaded.report.rows(key)
                        if (rows.isNotEmpty()) {
                            item(key) { ReportSectionTitle(title) }
                            items(rows, key = { key + ":" + it.text("key") }) { bucket ->
                                BucketLine(bucket, if (key == "by_task") ({ openTask(bucket.text("key")) }) else null)
                            }
                        }
                    }
                    item { ReportSectionTitle("最近の時間記録", if (loaded.entries.isEmpty()) "時間記録はありません。" else null) }
                    items(loaded.entries, key = { "entry:" + it.text("id") }) { row ->
                        EntryCard(row, now, writable(row), { openTask(row.text("task_id")) },
                            { editing = row }, { deleting = row })
                    }
                } else {
                    item {
                        ReportSectionTitle("集計", "記録数　" + count + "件\n作業時間　" +
                            String.format(Locale.getDefault(), "%.2f 時間", seconds / 3600.0))
                    }
                    val lines = loaded.entries.map { TimelineItem(false, it, timerInput(timerInstant(it.stringOrNull("started_at")))) } +
                        loaded.scheduled.map { TimelineItem(true, it, dateLabel(it.label("effective_start_at", "start_at"))) }
                    if (lines.isEmpty()) item { ReportSectionTitle("タイムラインに記録はありません。") }
                    items(lines.sortedByDescending { it.whenText }, key = { it.scheduled.toString() + ":" + it.row.text("id") }) { line ->
                        if (line.scheduled) ScheduleCard(line.row) { openTask(line.row.text("id")) }
                        else EntryCard(line.row, now, writable(line.row), { openTask(line.row.text("task_id")) },
                            { editing = line.row }, { deleting = line.row }, true)
                    }
                    item { OutlinedButton({ timeline = false }, Modifier.fillMaxWidth()) { Text("レポートへ戻る") } }
                }
            }
        }
    }
}

private fun durationSecondsSince(first: Instant, last: Instant) = (last.epochSecond - first.epochSecond).coerceAtLeast(0L)

@Composable
private fun ReportChip(title: String, selected: Boolean, click: () -> Unit) {
    val colors = MaterialTheme.colorScheme
    Surface(onClick = click, shape = MaterialTheme.shapes.small,
        color = if (selected) colors.primaryContainer else colors.surfaceVariant,
        contentColor = if (selected) colors.onPrimaryContainer else colors.onSurfaceVariant) {
        Box(Modifier.defaultMinSize(minWidth = 60.dp, minHeight = 44.dp).padding(horizontal = 10.dp),
            contentAlignment = Alignment.Center) { Text((if (selected) "✓ " else "") + title, style = MaterialTheme.typography.labelLarge) }
    }
}

@Composable
private fun RowScope.SummaryValue(label: String, value: String) {
    Surface(Modifier.weight(1f), shape = MaterialTheme.shapes.medium) {
        Column(Modifier.padding(8.dp).heightIn(min = 54.dp), verticalArrangement = Arrangement.Center,
            horizontalAlignment = Alignment.CenterHorizontally) {
            Text(value, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
            Text(label, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

@Composable
private fun ReportSectionTitle(title: String, detail: String? = null) {
    Surface(Modifier.fillMaxWidth(), shape = MaterialTheme.shapes.medium) {
        Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(title, style = MaterialTheme.typography.labelLarge, color = MaterialTheme.colorScheme.primary)
            if (detail != null) Text(detail, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

@Composable
private fun BucketLine(row: JSONObject, open: (() -> Unit)?) {
    Row(Modifier.fillMaxWidth().then(if (open != null) Modifier.clickable(onClick = open) else Modifier)
        .heightIn(min = 44.dp).padding(horizontal = 10.dp), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text(row.label("label"), style = MaterialTheme.typography.bodyMedium, maxLines = 2, overflow = TextOverflow.Ellipsis)
            row.stringOrNull("project_name")?.takeIf { it != row.label("label") }?.let {
                Text(it, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
        Text(row.optInt("entries").toString() + "件　" + workDuration(row.optLong("seconds")), style = MaterialTheme.typography.labelMedium)
    }
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
}

@Composable
private fun EntryCard(
    row: JSONObject, now: Instant, writable: Boolean, open: () -> Unit,
    edit: () -> Unit, remove: () -> Unit, timeline: Boolean = false,
) {
    Surface(Modifier.fillMaxWidth(), shape = MaterialTheme.shapes.medium) {
        Column(Modifier.padding(horizontal = 12.dp, vertical = 6.dp)) {
            Row(Modifier.fillMaxWidth().clickable(onClick = open).heightIn(min = 48.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(row.label("task_title").ifBlank { "無題のタスク" }, style = MaterialTheme.typography.titleSmall,
                        maxLines = 2, overflow = TextOverflow.Ellipsis)
                    Text(row.label("project_name"), style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                if (timeline) Text("実績　", style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.primary)
                Text(workDuration(elapsedSeconds(row, now)), style = MaterialTheme.typography.labelMedium)
            }
            Text(timeWindow(row), style = MaterialTheme.typography.bodySmall)
            row.stringOrNull("note")?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
            if (writable) Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                TextButton(edit, Modifier.semantics { contentDescription = "時間記録を編集" }) { Text("編集") }
                TextButton(remove, Modifier.semantics { contentDescription = "時間記録を削除" }) {
                    Text("削除", color = MaterialTheme.colorScheme.error)
                }
            }
        }
    }
}

@Composable
private fun ScheduleCard(row: JSONObject, open: () -> Unit) {
    val start = dateLabel(row.label("effective_start_at", "start_at"))
    val end = dateLabel(row.label("effective_end_at", "end_at"))
    Surface(onClick = open, modifier = Modifier.fillMaxWidth(), shape = MaterialTheme.shapes.medium,
        color = MaterialTheme.colorScheme.secondaryContainer) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text("予定　" + row.label("title"), style = MaterialTheme.typography.titleSmall)
            Text(row.label("project_name"), style = MaterialTheme.typography.labelSmall)
            Text("$start 〜 $end", style = MaterialTheme.typography.bodySmall)
        }
    }
}

@Composable
private fun ReportEdit(
    client: MobileClient, filter: Map<String,String>, entry: JSONObject?, action: Action,
    online: Boolean, revision: Long, close: () -> Unit, changed: (Boolean) -> Unit,
) {
    val existing = entry?.stringOrNull("task_id")
    var query by rememberSaveable { mutableStateOf("") }
    var selected by rememberSaveable { mutableStateOf<String?>(existing) }
    if (entry != null) Text(entry.label("task_title"), style = MaterialTheme.typography.titleMedium)
    Load(client.scope, filter, revision, fetch = {
        val allowed = client.periodWriters()
        val tasks = if (entry == null) client.taskSummaries(filter, cache = false).array().objects().filter {
            it.stringOrNull("project_id") in allowed
        } else emptyList()
        allowed to tasks
    }) { (writers, tasks) ->
        if (entry == null) {
            TextFieldLine("タスク名または ID を検索", query, { query = it; selected = null }, enabled = !action.busy)
            val matches = tasks.filter { it.label("title").contains(query, true) || it.label("id") == query }
            matches.take(6).forEach { candidate ->
                TextButton({ selected = candidate.text("id") }, Modifier.fillMaxWidth(), enabled = !action.busy) {
                    Text((if (selected == candidate.text("id")) "✓ " else "") + candidate.label("title") +
                        "　" + candidate.label("project_name"), maxLines = 2, overflow = TextOverflow.Ellipsis)
                }
            }
            if (matches.isEmpty()) Notice("記録できるタスクはありません。")
        }
        val target = selected
        val allowed = if (entry == null) tasks.any { it.label("id") == target }
            else entry.label("user_id") == client.userId && entry.stringOrNull("project_id") in writers
        MobileTimeFields(entry, action.busy, online && allowed, close, changedState = changed, save = { values ->
            if (target != null && allowed) action.run {
                if (client.permissionRevision.value != revision || mobilePeriodFilter(client.projectId.value, client.spaceId.value) != filter) {
                    throw RequestError(409)
                }
                if (entry == null) client.send("POST", "/api/time-entries/log", values.put("task_id", target).put("source", "mobile"))
                else client.send("PATCH", "/api/time-entries/" + segment(entry.text("id")), values)
                action.refresh("時間記録を保存しました。")
                close()
            }
        })
    }
}

private const val FINANCE = "/api/personal-finance"

@Composable
private fun Finance(client: MobileClient, openDocs: (String) -> Unit) {
    var editing by remember { mutableStateOf<JSONObject?>(null) }
    val action = rememberAction()
    var tab by rememberSaveable { mutableStateOf("household") }
    val imports = tab == "imports"
    var uploading by remember { mutableStateOf(false) }
    var batch by remember { mutableStateOf<String?>(null) }
    if (uploading) {
        com.aoitalk.mobile.finance.ImportCsv(client, { uploaded ->
            uploading = false
            tab = "imports"
            batch = uploaded
        }, { uploading = false })
        return
    }
    batch?.let { id ->
        com.aoitalk.mobile.finance.ImportReview(client, id) {
            batch = null
            action.refresh()
        }
        return
    }
    editing?.let { item ->
        FinanceForm(client, item, { editing = null }, { editing = null; action.refresh("保存しました。") })
        return
    }
    Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        for ((key, name) in listOf("household" to "家計簿", "entries" to "取込明細", "imports" to "取込履歴"))
            FilterChip(tab == key, { tab = key }, label = { Text(name) })
        TextButton({ editing = JSONObject() }) { Text("手入力") }
        TextButton({ uploading = true }) { Text("CSV 取込") }
    }
    ActionStatus(action)
    if (tab == "household") {
        com.aoitalk.mobile.finance.Household(client, openDocs)
        return
    }
    Load(imports, action.revision, fetch = {
        val query = if (imports) "imports" else "entries"
        client.get("$FINANCE/$query", mapOf("limit" to if (imports) "50" else "1000"))
            .rows(if (imports) "batches" else "entries")
    }) { rows ->
        LazyColumn {
            if (rows.isEmpty()) item { Notice("該当する明細はありません。") }
            items(rows) { row ->
                if (imports) ItemRow(row.label("file_name"), row.optInt("registered_count").toString() +
                    " / " + row.optInt("row_count") + " 件を登録", dateLabel(row.stringOrNull("created_at"))) {
                        batch = row.text("batch_ref")
                    }
                else ItemRow(row.label("description", "category", "account_alias"),
                    row.label("occurred_on") + "　" + row.label("account_alias"), amountLabel(row)) { editing = row }
            }
        }
    }
}

private fun amountLabel(item: JSONObject): String {
    val kind = when (item.label("kind")) { "income" -> "入金"; "expense" -> "出金"; else -> item.label("kind") }
    val unit = item.label("currency")
    val amount = java.math.BigDecimal.valueOf(item.getLong("amount_minor"))
    val fraction = runCatching { java.util.Currency.getInstance(unit).defaultFractionDigits }.getOrDefault(0)
    return "$kind　" + amount.movePointLeft(fraction.coerceAtLeast(0)).toPlainString() + " $unit"
}

@Composable
private fun FinanceForm(client: MobileClient, item: JSONObject, close: () -> Unit, saved: () -> Unit) {
    val state = rememberAction()
    val ref = item.stringOrNull("row_ref")
    val url = "$FINANCE/entries" + if (ref == null) "" else "/" + segment(ref) + "/correction"
    var kind by remember { mutableStateOf(item.stringOrNull("kind") ?: "expense") }
    var amount by remember { mutableStateOf(item.optLong("amount_minor").takeIf { it != 0L }?.toString().orEmpty()) }
    var date by remember { mutableStateOf(item.stringOrNull("occurred_on") ?: LocalDate.now().toString()) }
    var category by remember { mutableStateOf(item.label("category")) }
    var account by remember { mutableStateOf(item.label("account_alias")) }
    var memo by remember { mutableStateOf(item.label("memo")) }
    var description by remember { mutableStateOf(item.label("description")) }
    var preview by remember { mutableStateOf<JSONObject?>(null) }
    val currency = item.stringOrNull("currency") ?: "JPY"
    val row = JSONObject().put("kind", kind).put("occurred_on", date).put("amount_minor", amount.toLongOrNull())
        .put("currency", currency).put("category", category).put("account_alias", account)
        .put("description", description).put("memo", memo)
    BackHandler { if (!state.busy) { if (preview != null) preview = null else close() } }
    Sheet {
        ToolRow(if (ref == null) "新しい明細" else "明細の訂正", "戻る", close)
        ActionStatus(state)
        if (preview == null) {
            OptionPicker("区分", kind, listOf("expense" to "出金", "income" to "入金")) { kind = it }
            TextFieldLine("日付　YYYY-MM-DD", date, { date = it })
            TextFieldLine(if (currency == "JPY") "金額（円）" else "最小通貨単位（$currency）", amount, { amount = it })
            TextFieldLine("口座名", account, { account = it })
            TextFieldLine("分類", category, { category = it })
            TextFieldLine("説明", description, { description = it })
            TextFieldLine("メモ", memo, { memo = it }, 2)
            Button({
                state.run {
                    preview = client.send("POST", "$url/preview", JSONObject().put("row", row)).obj()
                }
            }, enabled = !state.busy && account.isNotBlank() && category.isNotBlank() &&
                (amount.toLongOrNull() ?: 0) > 0 && runCatching { LocalDate.parse(date) }.isSuccess) {
                Text("登録内容を確認")
            }
            if (ref != null) {
                Load(ref, fetch = { client.get("$FINANCE/entries/" + segment(ref) + "/sources").rows("sources") }) { sources ->
                    sources.forEach { source -> ItemRow(source.label("kind"), source.label("mime_type"),
                        if (source.optBoolean("current")) "現在の出典" else "過去の出典") }
                }
            }
        } else {
            val approved = requireNotNull(preview)
            val shown = approved.getJSONObject("row")
            val key = remember(approved) { "mob-" + UUID.randomUUID().toString() }
            Heading(amountLabel(shown))
            listOf("occurred_on", "account_alias", "category", "description", "memo").forEach { field ->
                shown.stringOrNull(field)?.let { Text(it) }
            }
            Button({
                state.run {
                    val command = JSONObject().put("row", row).put("confirmed_digest", approved.text("confirmed_digest"))
                        .put("idempotency_key", key).put("owner_confirmed", true)
                    client.send("POST", url, command).obj()
                    saved()
                }
            }, enabled = !state.busy) { Text("内容を確認して保存") }
            TextButton({ preview = null }, enabled = !state.busy) { Text("入力に戻る") }
        }
    }
}

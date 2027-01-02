package com.aoitalk.mobile

import androidx.activity.compose.BackHandler
import androidx.compose.animation.animateContentSize
import androidx.compose.foundation.clickable
import androidx.compose.foundation.background
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.LocalSaveableStateRegistry
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.time.LocalDate
import java.time.LocalTime
import java.time.YearMonth
import java.util.UUID

internal const val GUEST_TASK_SLOT = "guest:tasks:v1"
internal val guestTaskLock = Mutex()

internal data class GuestTask(
    val id: String,
    val title: String,
    val memo: String = "",
    val schedule: GuestSchedule = GuestSchedule(),
    val done: Boolean = false,
    val alerts: GuestAlerts = GuestAlerts(),
)

// The original, including its old dates and alert policy, is retained for conflict checks.
internal class GuestTaskEdit(val row: GuestTask, val existing: Boolean) {
    val title = mutableStateOf(row.title)
    val memo = mutableStateOf(row.memo)
    val start = mutableStateOf(row.schedule.from)
    val end = mutableStateOf(row.schedule.to)
    val allDay = mutableStateOf(row.schedule.allDay)
    val done = mutableStateOf(row.done)
    val alerts = mutableStateOf(row.alerts)
    val dateInputs = GuestFormMemory()
    val original get() = row.takeIf { existing }
}

internal class GuestTaskEditor : ViewModel() {
    val tasks = mutableStateOf<List<GuestTask>?>(null)
    val error = mutableStateOf<String?>(null)
    val saving = mutableStateOf(false)
    val day = mutableStateOf(LocalDate.now())
    val alarmError = mutableStateOf(false)
    var edit by mutableStateOf<GuestTaskEdit?>(null)
        private set

    fun open(task: GuestTask, existing: Boolean) { edit = GuestTaskEdit(task, existing) }
    fun close() { edit = null }
}

// The two guest views share one encrypted document. Re-read it under the lock so
// a second view cannot overwrite an edit made while its form was open.
private suspend fun guestTasksData(
    store: MemoryStore,
    change: ((List<GuestTask>) -> List<GuestTask>)? = null,
): List<GuestTask> = withContext(Dispatchers.IO) {
    guestTaskLock.withLock {
        val entries = store.load(GUEST_TASK_SLOT)?.getJSONArray("tasks") ?: JSONArray()
        val current = List(entries.length()) { i ->
            val row = entries.getJSONObject(i)
            GuestTask(row.getString("id"), row.getString("title"), row.getString("memo"),
                GuestSchedule.read(row), row.getBoolean("done"), GuestAlerts.read(row))
        }
        if (change == null) return@withLock current
        val updated = change(current)
        val saved = JSONArray()
        updated.forEach { row ->
            saved.put(row.alerts.put(row.schedule.put(JSONObject().put("id", row.id).put("title", row.title)
                .put("memo", row.memo).put("done", row.done))))
        }
        synchronized(GuestReminders) { store.store(GUEST_TASK_SLOT, JSONObject().put("tasks", saved)) }
        updated
    }
}

@Composable
internal fun GuestTasks(store: MemoryStore, calendar: Boolean) {
    val model = viewModel<GuestTaskEditor>(key = if (calendar) "guest:calendar" else "guest:tasks") { GuestTaskEditor() }
    var tasks by model.tasks
    var error by model.error
    var saving by model.saving
    var day by model.day
    var alarmError by model.alarmError
    var retry by remember { mutableIntStateOf(0) }
    LaunchedEffect(store, calendar, retry) {
        if (saving || model.edit != null && tasks != null) return@LaunchedEffect
        try {
            error = null
            tasks = guestTasksData(store)
            alarmError = withContext(Dispatchers.IO) { runCatching { GuestReminders.refresh(store) }.isFailure }
        } catch (cancel: CancellationException) {
            throw cancel
        } catch (_: Exception) {
            error = "端末内のタスクを読み込めませんでした。"
        }
    }
    fun save(before: GuestTask?, after: GuestTask?) {
        if (saving || tasks == null) return
        saving = true
        error = null
        model.viewModelScope.launch {
            try {
                tasks = guestTasksData(store) { rows ->
                    if (before == null) {
                        val created = requireNotNull(after)
                        check(rows.none { it.id == created.id })
                        listOf(created) + rows
                    }
                    else {
                        check(rows.singleOrNull { it.id == before.id } == before)
                        rows.mapNotNull { if (it.id == before.id) after else it }
                    }
                }
                alarmError = withContext(Dispatchers.IO) { runCatching { GuestReminders.refresh(store) }.isFailure }
                if (calendar && after != null && !after.schedule.includes(day)) {
                    day = after.schedule.start ?: after.schedule.due ?: day
                }
                model.close()
            } catch (cancel: CancellationException) {
                throw cancel
            } catch (_: Exception) {
                error = "保存できませんでした。端末の空き容量や別の画面での変更を確認してください。"
            } finally {
                saving = false
            }
        }
    }
    fun close() {
        if (!saving) {
            model.close()
            error = null
        }
    }
    val editing = model.edit
    if (editing != null) {
        CompositionLocalProvider(LocalSaveableStateRegistry provides null) {
            GuestTaskForm(editing, saving, error, ::close,
                { save(editing.original, it) }, { save(editing.original, null) })
        }
        return
    }
    var query by remember { mutableStateOf("") }
    var searching by remember { mutableStateOf(false) }
    var status by remember { mutableStateOf("すべて") }
    var future by remember { mutableStateOf(false) }
    var showDone by remember { mutableStateOf(false) }
    val rows = tasks.orEmpty()
    fun create() {
        if (!saving && tasks != null) {
            model.open(GuestTask(UUID.randomUUID().toString(), "", schedule = if (calendar) {
                GuestSchedule(day, day, LocalTime.of(9, 0), LocalTime.of(10, 0))
            } else GuestSchedule()), existing = false)
        }
    }
    WorkspaceHeaderActions(
        items = if (calendar) listOf("タスクを追加" to ::create) else emptyList(),
        today = if (calendar) ({ day = LocalDate.now() }) else null,
        dirty = saving,
    )
    BackHandler(!calendar && searching) { searching = false; query = "" }
    val filtered = rows.filter { task ->
        if (calendar) showDone || !task.done
        else (status == "すべて" || (status == "完了") == task.done) &&
            (!future || (task.schedule.due ?: task.schedule.start)?.isBefore(LocalDate.now()) == false) &&
            (task.title.contains(query.trim(), true) || task.memo.contains(query.trim(), true))
    }
    val visible = if (calendar) filtered.filter { it.schedule.includes(day) } else filtered
    Box(Modifier.fillMaxSize()) {
    LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = if (calendar) 16.dp else 84.dp)) {
        item {
            if (!calendar) {
                Row(Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surface)
                    .horizontalScroll(rememberScrollState()).padding(horizontal = 8.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text("ローカル", Modifier.background(MaterialTheme.colorScheme.surfaceVariant, MaterialTheme.shapes.medium)
                        .padding(horizontal = 12.dp, vertical = 8.dp), fontSize = 13.sp)
                    TextButton({ searching = !searching; if (!searching) query = "" }) { Text(if (searching) "閉じる" else "検索") }
                    var menu by remember { mutableStateOf(false) }
                    Box {
                        TextButton({ menu = true }) { Text("状態: " + status) }
                        DropdownMenu(menu, { menu = false }) {
                            listOf("すべて","未完了","完了").forEach { label ->
                                DropdownMenuItem({ Text(label) }, onClick = { status = label; menu = false })
                            }
                        }
                    }
                    FilterChip(future, { future = !future }, { Text("今日以降") })
                }
                Reveal(searching) {
                    OutlinedTextField(query, { query = it }, Modifier.fillMaxWidth().padding(horizontal = 12.dp),
                        label = { Text("タイトルとメモを検索") }, singleLine = true)
                }
            } else {
                Row(Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surface).padding(horizontal = 16.dp),
                    verticalAlignment = Alignment.CenterVertically) {
                    Text("完了", style = MaterialTheme.typography.labelMedium)
                    Spacer(Modifier.width(12.dp))
                    Switch(showDone, { showDone = it }, Modifier.semantics { contentDescription = "完了したタスクも表示" })
                }
                GuestMonth(day, filtered) { day = it }
                val dayHoliday = JapaneseHolidays.holidayName(day)
                Row(
                    Modifier.padding(horizontal = 16.dp, vertical = 10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(
                        day.monthValue.toString() + "月" + day.dayOfMonth + "日・" + visible.size + "件",
                        style = MaterialTheme.typography.titleSmall,
                    )
                    if (dayHoliday != null) {
                        Surface(
                            color = MaterialTheme.aoiColors.sundayAccent.copy(alpha = 0.14f),
                            shape = MaterialTheme.shapes.small,
                        ) {
                            Text(
                                dayHoliday,
                                Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
                                color = MaterialTheme.aoiColors.sundayAccent,
                                style = MaterialTheme.typography.labelSmall,
                                fontWeight = FontWeight.SemiBold,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                    }
                }
            }
            if (tasks == null && error == null) LinearProgressIndicator(Modifier.fillMaxWidth())
            if (alarmError) {
                Notice("タスクの通知を予約できませんでした。")
                TextButton({ retry++ }) { Text("通知を再設定") }
            }
            error?.let {
                Text(it, color = MaterialTheme.colorScheme.error)
                TextButton(onClick = { retry++ }) { Text("再読み込み") }
            }
            if (tasks != null && visible.isEmpty()) {
                if (calendar) TextButton({ create() }, Modifier.fillMaxWidth()) { Text("＋ この日にタスクを追加") }
                else GuestEmpty(if (rows.isEmpty()) "タスクがありません" else "条件に合うタスクはありません")
            }
        }
        items(visible.sortedBy { it.done }, key = { it.id }) { row ->
            Surface(Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 3.dp),
                color = MaterialTheme.colorScheme.surface, shape = RoundedCornerShape(8.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    IconToggleButton(checked = row.done, onCheckedChange = { save(row, row.copy(done = it)) },
                        modifier = Modifier.semantics { contentDescription = row.title + " の完了" }, enabled = !saving) {
                        val color = if (row.done) MaterialTheme.aoiColors.success else MaterialTheme.colorScheme.onSurfaceVariant
                        Surface(shape = CircleShape, border = BorderStroke(2.dp, color), modifier = Modifier.size(20.dp)) {
                            if (row.done) Box(contentAlignment = Alignment.Center) { Text("✓", color = color, fontSize = 12.sp) }
                        }
                    }
                    Column(Modifier.weight(1f).clickable(enabled = !saving) { model.open(row, existing = true) }
                        .heightIn(min = 48.dp).padding(vertical = 8.dp, horizontal = 4.dp), verticalArrangement = Arrangement.Center) {
                        Text(row.title, style = MaterialTheme.typography.bodyMedium,
                            textDecoration = if (row.done) TextDecoration.LineThrough else TextDecoration.None)
                        if (row.memo.isNotBlank()) Text(row.memo, maxLines = 2, overflow = TextOverflow.Ellipsis,
                            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        val schedule = row.schedule
                        if (schedule.start != null || schedule.due != null) {
                            Text(schedule.label(), style = MaterialTheme.typography.labelMedium,
                                color = if (!row.done && schedule.due?.isBefore(LocalDate.now()) == true) MaterialTheme.colorScheme.error
                                    else MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                    }
                }
            }
        }
    }
    if (!calendar && tasks != null && !saving) GuestCreate("タスクを追加", ::create)
    }
}

@Composable
private fun GuestMonth(day: LocalDate, rows: List<GuestTask>, select: (LocalDate) -> Unit) {
    val month = YearMonth.from(day)
    val today = LocalDate.now()
    val colors = MaterialTheme.colorScheme
    val aoi = MaterialTheme.aoiColors
    val pagerState = rememberPagerState(
        initialPage = monthToPage(month),
        pageCount = { CALENDAR_PAGER_PAGE_COUNT },
    )
    val latestDay by rememberUpdatedState(day)
    val latestSelect by rememberUpdatedState(select)

    LaunchedEffect(pagerState) {
        snapshotFlow { pagerState.settledPage }
            .distinctUntilChanged()
            .collect { settled ->
                val settledMonth = pageToMonth(settled)
                if (YearMonth.from(latestDay) != settledMonth) {
                    latestSelect(shiftDayToMonth(latestDay, settledMonth))
                }
            }
    }

    val targetPage = monthToPage(month)
    LaunchedEffect(targetPage) {
        if (pagerState.currentPage != targetPage && !pagerState.isScrollInProgress) {
            if (kotlin.math.abs(pagerState.currentPage - targetPage) <= 2) {
                pagerState.animateScrollToPage(targetPage)
            } else {
                pagerState.scrollToPage(targetPage)
            }
        }
    }

    val visibleMonth = pageToMonth(pagerState.currentPage)
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
        IconButton({ select(day.minusMonths(1)) }, Modifier.semantics { contentDescription = "前月" }) { Text("◀", color = colors.primary) }
        Text(visibleMonth.monthValue.toString() + "月 " + visibleMonth.year, fontWeight = FontWeight.SemiBold)
        IconButton({ select(day.plusMonths(1)) }, Modifier.semantics { contentDescription = "翌月" }) { Text("▶", color = colors.primary) }
    }
    Row(Modifier.fillMaxWidth()) {
        "日月火水木金土".forEachIndexed { idx, label ->
            Box(Modifier.weight(1f), contentAlignment = Alignment.Center) {
                Text(
                    label.toString(),
                    color = when (idx) {
                        0 -> aoi.sundayAccent
                        6 -> aoi.saturdayAccent
                        else -> colors.onSurfaceVariant
                    },
                )
            }
        }
    }
    HorizontalPager(
        state = pagerState,
        verticalAlignment = Alignment.Top,
        modifier = Modifier.fillMaxWidth().animateContentSize(),
    ) { page ->
        val pageMonth = pageToMonth(page)
        val offset = pageMonth.atDay(1).dayOfWeek.value % 7
        val counts = remember(pageMonth, rows) {
            val first = pageMonth.atDay(1).minusDays(offset.toLong())
            (0L..41L).associate { index ->
                val date = first.plusDays(index)
                date to rows.count { it.schedule.includes(date) }
            }
        }
        Column(Modifier.fillMaxWidth()) {
            repeat(6) { week ->
                Row(Modifier.fillMaxWidth()) {
                    repeat(7) { d ->
                        val current = pageMonth.atDay(1).plusDays((week * 7 + d - offset).toLong())
                        val count = counts[current] ?: 0
                        val holiday = JapaneseHolidays.holidayName(current)
                        val isSelected = current == day
                        val isToday = current == today
                        val outside = current.month != pageMonth.month
                        val description = buildString {
                            append(current)
                            if (holiday != null) {
                                append("　")
                                append(holiday)
                            }
                            append("　")
                            append(count)
                            append("件")
                        }
                        Surface(
                            modifier = Modifier.weight(1f),
                            shape = MaterialTheme.shapes.small,
                            color = if (isSelected) aoi.selectedDayContainer else colors.background,
                            border = when {
                                isToday && isSelected -> BorderStroke(1.5.dp, aoi.todayAccent)
                                isSelected -> BorderStroke(1.dp, colors.primary)
                                isToday -> BorderStroke(1.dp, aoi.todayAccent)
                                else -> null
                            },
                        ) {
                            Column(
                                Modifier.height(58.dp).clickable { select(current) }.semantics {
                                    contentDescription = description
                                }.padding(horizontal = 2.dp, vertical = 2.dp),
                                horizontalAlignment = Alignment.CenterHorizontally,
                                verticalArrangement = Arrangement.Center,
                            ) {
                                Text(
                                    current.dayOfMonth.toString(),
                                    fontWeight = if (count > 0 || isSelected || isToday) FontWeight.Bold else FontWeight.Normal,
                                    color = when {
                                        isSelected -> aoi.onSelectedDayContainer
                                        isToday -> aoi.todayAccent
                                        outside && holiday != null -> aoi.sundayAccent.copy(alpha = 0.6f)
                                        outside -> colors.outline
                                        holiday != null -> aoi.sundayAccent
                                        count > 0 -> colors.primary
                                        d == 0 -> aoi.sundayAccent
                                        d == 6 -> aoi.saturdayAccent
                                        else -> colors.onSurface
                                    },
                                )
                                if (holiday != null) {
                                    Text(
                                        holiday,
                                        color = when {
                                            isSelected -> aoi.onSelectedDayContainer
                                            outside -> aoi.sundayAccent.copy(alpha = 0.6f)
                                            else -> aoi.sundayAccent
                                        },
                                        fontSize = 8.sp,
                                        lineHeight = 10.sp,
                                        fontWeight = FontWeight.Medium,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                }
                                if (count > 0) {
                                    Text(
                                        "•",
                                        fontSize = 10.sp,
                                        lineHeight = 10.sp,
                                        color = if (isSelected) aoi.onSelectedDayContainer else colors.primary,
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    HorizontalDivider()
}

@Composable
private fun GuestTaskForm(
    edit: GuestTaskEdit, saving: Boolean, error: String?,
    cancel: () -> Unit, submit: (GuestTask) -> Unit, remove: () -> Unit,
) {
    val row = edit.row
    val existing = edit.existing
    var title by edit.title
    var memo by edit.memo
    var start by edit.start
    var end by edit.end
    var allDay by edit.allDay
    var editingDate by remember(row.id) { mutableStateOf(false) }
    var done by edit.done
    var alerts by edit.alerts
    val dirty = title != row.title || memo != row.memo || done != row.done || start != row.schedule.from ||
        end != row.schedule.to || allDay != row.schedule.allDay || editingDate || alerts != row.alerts
    var discard by remember(row.id) { mutableStateOf(false) }
    fun back() { if (!saving) { if (dirty) discard = true else cancel() } }
    WorkspaceHeaderActions(emptyList(), dirty = dirty || saving,
        overrideTitle = if (existing) "タスクを編集" else "タスクを作成", onBack = ::back)
    BackHandler { back() }
    if (discard) AlertDialog(onDismissRequest = { discard = false }, title = { Text("変更を破棄しますか？") },
        confirmButton = { TextButton({ discard = false; cancel() }) { Text("破棄") } },
        dismissButton = { TextButton({ discard = false }) { Text("編集を続ける") } })
    val schedule = if (start == row.schedule.from && end == row.schedule.to && allDay == row.schedule.allDay)
        row.schedule else GuestSchedule.parse(start, end, allDay)
    val valid = schedule?.valid() == true
    Column(Modifier.fillMaxSize().imePadding().verticalScroll(rememberScrollState()).padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp)) {
        if (!existing) Heading("新しいタスク")
        OutlinedTextField(title, { title = it }, Modifier.fillMaxWidth(), enabled = !saving,
            label = { Text("タイトル") }, singleLine = true)
        edit.dateInputs.Content {
        TaskDateFields(start, end, allDay, !saving, onCommit = { ns, ne, nad ->
            start = ns
            end = ne
            allDay = nad
        })
        }
        if (!valid) Notice("Start DateとDue Dateの順序を確認してください。")
        FilterChip(selected = done, onClick = { done = !done }, enabled = !saving,
            label = { Text(if (done) "状態: 完了" else "状態: オープン") })
        OutlinedTextField(memo, { memo = it }, Modifier.fillMaxWidth(), enabled = !saving, label = { Text("説明") }, minLines = 2)
        GuestReminderFields(alerts, schedule, !saving, done) { alerts = it }
        error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp, Alignment.End)) {
            OutlinedButton(::back, enabled = !saving) { Text("キャンセル") }
            val aoi = MaterialTheme.aoiColors
            Button({ submit(row.copy(title = title.trim(), memo = memo, schedule = requireNotNull(schedule), done = done, alerts = alerts)) },
                enabled = !saving && !editingDate && valid && title.isNotBlank(),
                colors = ButtonDefaults.buttonColors(containerColor = aoi.actionContainer, contentColor = aoi.onActionContainer)) {
                Text(if (saving) "保存中…" else if (existing) "端末に保存" else "端末に作成")
            }
        }
        if (existing) {
            TextButton(remove, enabled = !saving) { Text("タスクを削除", color = MaterialTheme.colorScheme.error) }
        }
    }
}

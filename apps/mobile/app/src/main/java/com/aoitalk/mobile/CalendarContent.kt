package com.aoitalk.mobile

import androidx.activity.compose.BackHandler
import androidx.compose.animation.animateContentSize
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.border
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.selection.toggleable
import androidx.compose.ui.semantics.Role
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.draw.scale
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.time.LocalDate
import java.time.YearMonth
import java.time.format.DateTimeFormatter
import java.util.Locale

internal class CalendarOptions {
    val closed = mutableStateOf(false)
    val hideRecurring = mutableStateOf(false)
}

internal data class CalendarSnapshot(
    val month: YearMonth,
    val entries: Map<LocalDate, List<JSONObject>>, val offline: Boolean, val permission: Long,
    val fetchedAt: Long, val actionRevision: Int,
) {
    fun isFresh(access: Long, version: Int, online: Boolean, lastSync: Long?, now: Long): Boolean =
        permission == access && actionRevision == version && !(online && offline) &&
            (lastSync ?: 0L) <= fetchedAt && now - fetchedAt in 0L until CALENDAR_FRESH_MS
}

/**
 * Session-level month cache. The calendar composition is disposed when a task
 * detail or another tab replaces it, and the selected month changes on every
 * swipe, so `remember` alone discarded the loaded month and showed the
 * loading indicator again on each move. Snapshots live here instead, keyed by
 * account scope + project/space filter + month, and are revalidated silently
 * in the background (stale-while-revalidate) instead of blanking the grid.
 */
internal class CalendarSnapshotCache {
    val date = mutableStateOf(LocalDate.now().toString())
    private val maxEntries = 36
    private val entries = object : LinkedHashMap<String, CalendarSnapshot>(16, 0.75f, true) {
        override fun removeEldestEntry(
            eldest: MutableMap.MutableEntry<String, CalendarSnapshot>,
        ): Boolean = size > maxEntries
    }

    @Synchronized fun get(key: String): CalendarSnapshot? = entries[key]

    @Synchronized fun remove(key: String) { entries.remove(key) }

    @Synchronized fun put(key: String, value: CalendarSnapshot) {
        entries[key] = value
    }
}

private fun calendarCacheKey(scope: String, filter: Map<String, String>, month: YearMonth): String =
    scope + "|" + filter.toSortedMap().entries.joinToString(",") { it.key + "=" + it.value } + "|" + month

/** How long a cached month is shown as-is before a silent background revalidation. */
private const val CALENDAR_FRESH_MS = 30_000L

internal val CALENDAR_PAGER_BASE_MONTH: YearMonth = YearMonth.of(1900, 1)
internal const val CALENDAR_PAGER_PAGE_COUNT: Int = 2400 // 1900-01 .. 2099-12

internal fun monthToPage(month: YearMonth): Int {
    val diff = (month.year - CALENDAR_PAGER_BASE_MONTH.year) * 12 +
        (month.monthValue - CALENDAR_PAGER_BASE_MONTH.monthValue)
    return diff.coerceIn(0, CALENDAR_PAGER_PAGE_COUNT - 1)
}

internal fun pageToMonth(page: Int): YearMonth =
    CALENDAR_PAGER_BASE_MONTH.plusMonths(page.coerceIn(0, CALENDAR_PAGER_PAGE_COUNT - 1).toLong())

internal fun shiftDayToMonth(currentDay: LocalDate, targetMonth: YearMonth): LocalDate {
    val clamped = currentDay.dayOfMonth.coerceAtMost(targetMonth.lengthOfMonth())
    return targetMonth.atDay(clamped)
}

internal fun monthIndex(month: YearMonth, rows: List<JSONObject>): Map<LocalDate,List<JSONObject>> {
    val start = month.atDay(1).let { it.minusDays((it.dayOfWeek.value % 7).toLong()) }
    val last = start.plusDays(41)
    val result = mutableMapOf<LocalDate, MutableList<JSONObject>>()
    for (row in rows) {
        val initial = dateOf(row) ?: continue
        var at = maxOf(initial, start)
        while (at <= last && calendarIncludes(row, at)) {
            result.getOrPut(at) { mutableListOf() }.add(row)
            at = at.plusDays(1)
        }
    }
    return result
}

private suspend fun buildCalendarEntries(
    month: YearMonth,
    tasks: JsonReply,
    occurrences: JsonReply,
): Map<LocalDate, List<JSONObject>> = withContext(Dispatchers.Default) {
    val all = tasks.array().objects()
    val byId = all.associateBy { it.text("id") }
    val resolved = occurrences.array().objects().mapNotNull { item ->
        val parent = byId[item.stringOrNull("task_id")] ?: return@mapNotNull null
        if (item.stringOrNull("project_id") != null && item.stringOrNull("project_id") != parent.stringOrNull("project_id")) {
            return@mapNotNull null
        }
        val copy = JSONObject(item.toString())
        for (key in listOf("project_id", "project_color", "project_name", "tags")) {
            if (copy.isNull(key) && !parent.isNull(key)) copy.put(key, parent.opt(key))
        }
        copy
    }
    monthIndex(month, calendarEntries(all, resolved))
}

/**
 * Local-only task read from persisted HTTP cache or local SQLite snapshots.
 * Never touches the network and never waits on a running sync.
 */
internal suspend fun MobileClient.localCalendarTasks(filter: Map<String, String>): JsonReply? {
    val cachedPages = try {
        var hitAny = false
        val reply = taskPages(filter) { query ->
            val hit = cachedGet("/api/tasks", query) ?: throw IOException("cache miss")
            hitAny = true
            hit
        }
        if (hitAny) reply else null
    } catch (cancel: CancellationException) {
        throw cancel
    } catch (_: Exception) {
        null
    }
    if (cachedPages != null) return cachedPages
    val local = try {
        localRows("tasks", 1000).filter { periodRowMatches(it, filter) }
    } catch (cancel: CancellationException) {
        throw cancel
    } catch (_: Exception) {
        emptyList()
    }
    return if (local.isNotEmpty()) JsonReply(JSONArray(local), offline = true) else null
}

/**
 * Local-only occurrence read for a month from persisted HTTP cache or local SQLite snapshots.
 * Never touches the network and never waits on a running sync.
 */
internal suspend fun MobileClient.localCalendarOccurrences(
    month: YearMonth,
    filter: Map<String, String>,
): JsonReply? {
    val query = filter + mapOf(
        "start_from" to month.atDay(1).minusDays(6).toString(),
        "end_to" to month.plusMonths(1).atDay(1).plusDays(7).toString(),
    )
    val cached = try {
        cachedGet("/api/task-occurrences", query)
    } catch (cancel: CancellationException) {
        throw cancel
    } catch (_: Exception) {
        null
    }
    if (cached != null) return cached
    val local = try {
        localRows("task_occurrences", 1000)
    } catch (cancel: CancellationException) {
        throw cancel
    } catch (_: Exception) {
        emptyList()
    }
    return if (local.isNotEmpty()) JsonReply(JSONArray(local), offline = true) else null
}

/**
 * Build a local-first month snapshot immediately from SQLite/cache without
 * waiting for network or sync. Always returns a renderable snapshot (empty map
 * if no local rows exist yet) so the calendar never blocks on loading.
 */
internal suspend fun MobileClient.localCalendarSnapshot(
    month: YearMonth,
    filter: Map<String, String>,
    actionRevision: Int,
    cachedTasks: JsonReply?,
): CalendarSnapshot {
    val revision = permissionRevision.value
    val tasks = cachedTasks ?: JsonReply(JSONArray(), offline = true)
    val occurrences = localCalendarOccurrences(month, filter) ?: JsonReply(JSONArray(), offline = true)
    val entries = if (tasks.array().length() == 0) emptyMap()
        else buildCalendarEntries(month, tasks, occurrences)
    return CalendarSnapshot(
        month = month,
        entries = entries,
        offline = true,
        permission = revision,
        fetchedAt = 0L,
        actionRevision = actionRevision,
    )
}

/** Task rows are identical for every month; fetch once and share across snapshots. */
private suspend fun MobileClient.calendarTasks(filter: Map<String, String>): JsonReply = try {
    taskSummaries(filter, cache = true)
} catch (error: IOException) {
    val local = localRows("tasks", 1000).filter { periodRowMatches(it, filter) }
    if (local.isEmpty()) throw error
    JsonReply(JSONArray(local), offline = true)
}

private suspend fun MobileClient.calendarSnapshot(
    month: YearMonth, filter: Map<String, String>, actionRevision: Int, tasks: JsonReply,
): CalendarSnapshot {
    val revision = permissionRevision.value
    val occurrences = try {
        get("/api/task-occurrences", filter + mapOf(
            "start_from" to month.atDay(1).minusDays(6).toString(),
            "end_to" to month.plusMonths(1).atDay(1).plusDays(7).toString(),
        ), cache = true)
    } catch (error: IOException) {
        val local = localRows("task_occurrences", 1000)
        if (local.isEmpty() && tasks.array().objects().any(::isSeries)) throw error
        JsonReply(JSONArray(local), offline = true)
    }
    val entries = buildCalendarEntries(month, tasks, occurrences)
    if (revision != permissionRevision.value) throw RequestError(409)
    return CalendarSnapshot(
        month, entries, tasks.offline || occurrences.offline, revision,
        System.currentTimeMillis(), actionRevision,
    )
}

private fun isAuthOrPermissionError(error: Throwable): Boolean =
    error is RequestError && error.status in setOf(401, 403, 409)

/**
 * Local-first calendar loader:
 * 1. Immediately serves cached or local SQLite snapshots for the active month
 *    and its adjacent pager months without waiting on network or sync.
 * 2. Revalidates in the background when stale, updating the UI upon completion.
 * 3. Preserves the local display if background sync/network is slow, offline,
 *    or fails with any non-auth error.
 */
internal suspend fun loadCalendarMonth(
    client: MobileClient,
    cache: CalendarSnapshotCache,
    month: YearMonth,
    filter: Map<String, String>,
    permission: Long,
    version: Int,
    online: Boolean,
    lastSync: Long?,
    now: () -> Long = System::currentTimeMillis,
    onSnapshot: (CalendarSnapshot) -> Unit,
    onCacheUpdated: () -> Unit,
    onFetchingChange: (Boolean) -> Unit,
    onFailure: (String?) -> Unit,
    onClear: () -> Unit,
) {
    val key = calendarCacheKey(client.scope, filter, month)
    var cached = cache.get(key)?.takeIf { it.permission == permission }

    // Phase 1: Immediate local-first load (no network, no sync wait)
    val neighbours = listOf(month.minusMonths(1), month.plusMonths(1))
    val missingLocal = cached == null || neighbours.any { n ->
        cache.get(calendarCacheKey(client.scope, filter, n))?.permission != permission
    }
    if (missingLocal) {
        val localTasks = client.localCalendarTasks(filter)
        if (localTasks != null || !online) {
            if (cached == null) {
                val localSnap = client.localCalendarSnapshot(month, filter, version, localTasks)
                if (client.permissionRevision.value == permission) {
                    cache.put(key, localSnap)
                    cached = localSnap
                    onSnapshot(localSnap)
                    onCacheUpdated()
                }
            }
            for (neighbour in neighbours) {
                val nKey = calendarCacheKey(client.scope, filter, neighbour)
                if (cache.get(nKey)?.permission == permission) continue
                val nLocal = client.localCalendarSnapshot(neighbour, filter, version, localTasks)
                if (client.permissionRevision.value == permission) {
                    cache.put(nKey, nLocal)
                    onCacheUpdated()
                }
            }
        }
    }

    // Phase 2: Non-blocking background revalidation
    val currentTime = now()
    val revalidate = cached?.isFresh(permission, version, online, lastSync, currentTime) != true
    var sharedTasks: JsonReply? = null
    suspend fun tasks(): JsonReply {
        val rows = sharedTasks ?: client.calendarTasks(filter).also { sharedTasks = it }
        if (client.permissionRevision.value != permission) throw RequestError(409)
        return rows
    }
    if (revalidate) {
        onFetchingChange(true)
        try {
            val snapshot = client.calendarSnapshot(month, filter, version, tasks())
            cache.put(key, snapshot)
            onSnapshot(snapshot)
            onFailure(null)
            onCacheUpdated()
        } catch (cancel: CancellationException) {
            throw cancel
        } catch (error: Exception) {
            if (isAuthOrPermissionError(error)) {
                onFailure(failureMessage(error))
                onClear()
                cache.remove(key)
            } else if (cached == null) {
                onFailure(failureMessage(error))
            }
            // Keep local snapshot displayed on slow/offline/transient/server errors.
            return
        } finally {
            onFetchingChange(false)
        }
    }
    for (neighbour in neighbours) {
        val neighbourKey = calendarCacheKey(client.scope, filter, neighbour)
        val neighbourCached = cache.get(neighbourKey)
        if (neighbourCached?.isFresh(permission, version, online, lastSync, currentTime) == true) continue
        try {
            cache.put(
                neighbourKey,
                client.calendarSnapshot(neighbour, filter, version, tasks()),
            )
            onCacheUpdated()
        } catch (cancel: CancellationException) {
            throw cancel
        } catch (_: Exception) {
            // Prefetch is best-effort; local snapshot stays visible.
        }
    }
}

private val dayHeading = DateTimeFormatter.ofPattern("M月d日 (E)", Locale.JAPANESE)

@Composable
internal fun CalendarContent(
    client: MobileClient, sync: SyncEngine, day: LocalDate, select: (LocalDate) -> Unit,
    create: (LocalDate) -> Unit, open: (JSONObject) -> Unit,
) {
    val project by client.projectId.collectAsStateWithLifecycle()
    val space by client.spaceId.collectAsStateWithLifecycle()
    val permission by client.permissionRevision.collectAsStateWithLifecycle()
    val syncState by sync.state.collectAsStateWithLifecycle()
    val optimisticTasks by sync.optimisticTasks.collectAsStateWithLifecycle()
    val deletedTaskIds by sync.deletedTaskIds.collectAsStateWithLifecycle()
    val optimisticOccurrences by sync.optimisticOccurrences.collectAsStateWithLifecycle()
    val filter = mobilePeriodFilter(project, space)
    val month = YearMonth.from(day)
    val screens = LocalFilesState.current ?: remember(client) { WorkspaceScreenState() }
    val cache = screens.calendar
    val options = screens.calendarOptions.state(client.scope) { CalendarOptions() }
    var showClosed by options.closed
    var hideRecurring by options.hideRecurring
    val version = screens.taskVersion
    val action = rememberAction(client.scope, filter)
    val online by client.online.collectAsStateWithLifecycle()
    var moving by remember(client.scope, filter, permission) { mutableStateOf<JSONObject?>(null) }
    var cancelling by remember(client.scope, filter, permission, day) { mutableStateOf<JSONObject?>(null) }
    var undo by remember(client.scope, filter, permission) { mutableStateOf<Pair<String, String>?>(null) }
    var revision by remember(client.scope) { mutableIntStateOf(0) }
    var writers by remember(client.scope, permission) { mutableStateOf(emptySet<String>()) }
    var result by remember(client.scope, filter, permission, month) { mutableStateOf<CalendarSnapshot?>(null) }
    var failure by remember(client.scope, filter, permission, month) { mutableStateOf<String?>(null) }
    var fetching by remember(client.scope, filter, permission, month) { mutableStateOf(false) }
    var cacheVersion by remember(client.scope, filter, permission) { mutableIntStateOf(0) }
    // Show the cached month immediately on swipe / return from a task; the
    // effect below loads local SQLite data first and then revalidates silently
    // in the background when stale.
    val shown = result?.takeIf { it.month == month }
        ?: cache.get(calendarCacheKey(client.scope, filter, month))
    val active = shown?.takeIf { it.permission == permission }
    val loading = active == null && fetching
    val targetDate: (LocalDate) -> Unit = { next -> select(next); revision++ }
    val busy = action.busy || moving != null
    var lastCreateTriggerMs by remember { mutableLongStateOf(0L) }
    val createForDate: (LocalDate) -> Unit = { tapped ->
        val nowMs = System.currentTimeMillis()
        if (!busy && nowMs - lastCreateTriggerMs >= 600L) {
            lastCreateTriggerMs = nowMs
            select(tapped)
            create(tapped)
        }
    }
    fun refresh(message: String? = null) {
        screens.taskVersion++
        action.refresh(message)
    }
    WorkspaceHeaderActions(
        listOf("選択日のタスクを作成" to { createForDate(day) }, "予定を再取得" to { refresh() }),
        today = { targetDate(LocalDate.now()) }, dirty = false,
    )
    LaunchedEffect(client.scope, filter, permission, online, action.revision) {
        val originalPermission = client.permissionRevision.value
        val allowed = try { client.periodWriters() } catch (cancel: CancellationException) {
            throw cancel
        } catch (_: Exception) { emptySet() }
        if (originalPermission == client.permissionRevision.value) writers = allowed
    }
    LaunchedEffect(client, version, filter, permission, month, syncState.lastSuccess, online) {
        loadCalendarMonth(
            client = client,
            cache = cache,
            month = month,
            filter = filter,
            permission = permission,
            version = version,
            online = online,
            lastSync = syncState.lastSuccess,
            onSnapshot = { snapshot -> result = snapshot },
            onCacheUpdated = { cacheVersion++ },
            onFetchingChange = { fetching = it },
            onFailure = { failure = it },
            onClear = { result = null },
        )
    }
    val overlaid = remember(active, month, filter, optimisticTasks, deletedTaskIds, optimisticOccurrences) {
        active?.let {
            applyCalendarOverlay(month, it.entries, optimisticTasks, deletedTaskIds, optimisticOccurrences, filter)
        }.orEmpty()
    }
    val byDay = remember(overlaid, showClosed, hideRecurring) {
        overlaid.mapValues { (_, rows) ->
            rows.filter {
                (showClosed || it.label("status") !in setOf("closed", "done", "completed", "cancelled")) &&
                    (!hideRecurring || !it.optBoolean("occurrence"))
            }
        }
    }
    val entriesForMonth: (YearMonth) -> Map<LocalDate, List<JSONObject>> = { targetMonth ->
        if (targetMonth == month) {
            byDay
        } else {
            @Suppress("UNUSED_VARIABLE")
            val rev = cacheVersion
            val snap = cache.get(calendarCacheKey(client.scope, filter, targetMonth))
                ?.takeIf { it.permission == permission }
            if (snap == null) {
                emptyMap()
            } else {
                applyCalendarOverlay(
                    targetMonth, snap.entries, optimisticTasks, deletedTaskIds, optimisticOccurrences, filter,
                ).mapValues { (_, rows) ->
                    rows.filter {
                        (showClosed || it.label("status") !in setOf("closed", "done", "completed", "cancelled")) &&
                            (!hideRecurring || !it.optBoolean("occurrence"))
                    }
                }
            }
        }
    }
    val entries = byDay[day].orEmpty()
    val readOnly: (JSONObject) -> Boolean = { row ->
        active == null || loading || row.stringOrNull("project_id") !in writers ||
            row.optBoolean("occurrence") && (active.offline || !online) ||
            !row.optBoolean("occurrence") && row.stringOrNull("updated_at") == null
    }
    fun change(row: JSONObject, fields: JSONObject, allowUndo: Boolean = false) {
        if (readOnly(row)) return
        if (!row.optBoolean("occurrence")) {
            val taskId = row.text("id")
            val updatedAt = row.stringOrNull("updated_at") ?: return
            val prevStatus = row.label("status")
            sync.optimisticUpdateTask(
                taskId = taskId,
                baseTask = row,
                apiPatch = fields,
                baseUpdatedAt = updatedAt,
            )
            moving = null
            undo = if (allowUndo) taskId to prevStatus else null
            return
        }
        if (action.busy) return
        val requestedPermission = permission
        action.run {
            if (client.permissionRevision.value != requestedPermission ||
                mobilePeriodFilter(client.projectId.value, client.spaceId.value) != filter) throw RequestError(409)
            sync.optimisticUpdateOccurrence(row.text("id"), fields)
            client.send("PATCH", "/api/task-occurrences/" + segment(row.text("id")), fields)
            moving = null
            undo = if (allowUndo) row.text("id") to row.text("status") else null
            refresh("予定を変更しました。")
        }
    }
    BackHandler(moving != null || cancelling != null) { if (!action.busy) { moving = null; cancelling = null } }
    Column(Modifier.fillMaxSize()) {
        PeriodSettings(client, "calendar_view", revision, {
            JSONObject().put("show_closed", showClosed).put("hide_recurring", hideRecurring).put("selected_date", day.toString())
        }) { stored ->
            showClosed = stored.optBoolean("show_closed")
            hideRecurring = stored.optBoolean("hide_recurring")
        }
        Row(Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surface).padding(horizontal = 16.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            CalendarToggle("完了", showClosed) { showClosed = it; revision++ }
            CalendarToggle("繰り返し非表示", hideRecurring) { hideRecurring = it; revision++ }
        }
        ActionStatus(action)
        if (loading) LinearProgressIndicator(Modifier.fillMaxWidth())
        if (active == null && (failure != null || shown != null)) {
            Notice(failure ?: "権限が更新されました。予定を再取得してください。")
            TextButton({ refresh() }) { Text("再試行") }
        }
        OfflineHint(active?.offline == true)
        moving?.let { row ->
            Text(row.label("title"), style = MaterialTheme.typography.labelLarge)
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("移動先　" + day.format(dayHeading), Modifier.weight(1f))
                TextButton({ moving = null }, enabled = !action.busy) { Text("取消") }
                Button({ change(row, calendarMove(row, day)) },
                    enabled = !action.busy && dateOf(row) != day && !readOnly(row)) { Text("移動") }
            }
        }
        undo?.let { (id, previous) ->
            val row = overlaid[day]?.firstOrNull { it.label("id") == id && it.label("status") == "closed" }
            if (row != null) TextButton({ change(row, JSONObject().put("status", previous)) },
                enabled = !busy && !readOnly(row)) { Text("完了を取り消す") }
        }
        // The month grid and the day heading stay fixed; only the day's
        // task list below them scrolls, so a day with few tasks fits on
        // one screen without scrolling the calendar away.
        CalendarGrid(day, entriesForMonth, targetDate, createForDate)
        val selectedHoliday = JapaneseHolidays.holidayName(day)
        val aoi = MaterialTheme.aoiColors
        Row(
            Modifier.fillMaxWidth().padding(vertical = 6.dp, horizontal = 16.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                day.format(dayHeading) + " • " + when {
                    active != null -> entries.size.toString() + "件"
                    loading -> "読み込み中…"
                    failure != null -> "取得失敗"
                    else -> "未取得"
                },
                style = MaterialTheme.typography.labelLarge,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            if (selectedHoliday != null) {
                Surface(
                    color = aoi.dangerContainer,
                    contentColor = aoi.onDangerContainer,
                    shape = MaterialTheme.shapes.extraSmall,
                ) {
                    Text(
                        selectedHoliday,
                        Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
                        style = MaterialTheme.typography.labelSmall,
                        fontWeight = FontWeight.Medium,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
        }
        LazyColumn(Modifier.weight(1f), state = rememberTabListState(screens.calendarScroll, filter, permission, day)) {
            if (active != null && entries.isEmpty() && !loading) item {
                Box(Modifier.fillMaxWidth().padding(vertical = 12.dp), contentAlignment = Alignment.Center) {
                    Text("この日のタスクはありません", color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
            items(entries, key = { it.text("id") }) { row ->
                val checked = row.label("status") in setOf("closed", "done", "completed")
                val canCancel = cancellable(row, row.label("task_id")) && !readOnly(row)
                val title = row.label("title")
                Surface(Modifier.fillMaxWidth().padding(start = 8.dp, end = 8.dp, bottom = 6.dp), shape = MaterialTheme.shapes.small) {
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        Box(Modifier.size(4.dp, 52.dp).background(calendarColor(row)))
                        Checkbox(checked, { value ->
                            change(row, JSONObject().put("status", if (value) "closed" else "open"), value)
                        }, enabled = !busy && !readOnly(row), modifier = Modifier.semantics { contentDescription = title + "を完了" })
                        Column(Modifier.weight(1f).combinedClickable(
                            enabled = !busy, onClick = { open(row) },
                            onLongClick = if (canCancel) ({ cancelling = row }) else null,
                        ).padding(vertical = 8.dp)) {
                            Text(title, style = MaterialTheme.typography.titleSmall, maxLines = 2, overflow = TextOverflow.Ellipsis,
                                textDecoration = if (checked) TextDecoration.LineThrough else null)
                            row.stringOrNull("project_name")?.let { Text(it, style = MaterialTheme.typography.labelMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant) }
                            val info = listOfNotNull(
                                if (row.optBoolean("all_day")) "終日" else row.label("start_at", "end_at").takeIf { it.length >= 16 }?.substring(11,16),
                                taskStatus(row), if (row.optBoolean("occurrence")) "繰り返し" else null,
                            )
                            Text(info.joinToString("  ·  "), style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.primary)
                            val tags = row.rows("tags").take(3)
                            if (tags.isNotEmpty()) Text(tags.joinToString("　") { "#" + it.label("name") },
                                style = MaterialTheme.typography.labelSmall, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        }
                        IconButton({ moving = row; cancelling = null },
                            Modifier.semantics { contentDescription = title + "を別の日に移動" },
                            enabled = !busy && !readOnly(row)) { Mark("calendar") }
                    }
                }
                if (canCancel && cancelling === row) Row(verticalAlignment = Alignment.CenterVertically) {
                    CancelSeriesSlot(client, JSONObject().put("id", row.text("task_id")).put("project_id", row.text("project_id"))
                        .put("title", title), row, action) { cancelling = null; refresh(it) }
                    TextButton({ cancelling = null }) { Text("戻る") }
                }
            }
        }
    }
}

@Composable
private fun RowScope.CalendarToggle(title: String, value: Boolean, update: (Boolean) -> Unit) {
    Row(Modifier.weight(1f).heightIn(min = 48.dp).toggleable(value = value, role = Role.Switch, onValueChange = update),
        verticalAlignment = Alignment.CenterVertically) {
        Text(title, Modifier.weight(1f), style = MaterialTheme.typography.labelMedium)
        Switch(checked = value, onCheckedChange = null, modifier = Modifier.scale(0.72f))
    }
}

@Composable
private fun calendarColor(row: JSONObject): Color {
    val value = row.stringOrNull("project_color")
    if (value?.length == 7 && value.startsWith('#')) {
        value.drop(1).toIntOrNull(16)?.let { return Color(it or 0xff000000.toInt()) }
    }
    val scheme = MaterialTheme.colorScheme
    val aoi = MaterialTheme.aoiColors
    return when (row.label("status")) {
        "closed", "done" -> aoi.success
        "blocked" -> aoi.warning
        "in_progress" -> scheme.primary
        "cancelled" -> scheme.outline
        else -> scheme.secondary
    }
}

@Composable
private fun MonthArrow(previous: Boolean, change: () -> Unit) {
    val color = MaterialTheme.colorScheme.primary
    IconButton(change, Modifier.size(40.dp).semantics {
        contentDescription = if (previous) "前月" else "翌月"
    }) {
        Canvas(Modifier.size(10.dp)) {
            val side = if (previous) size.width * .75f else size.width * .25f
            drawPath(Path().apply {
                moveTo(side, 0f)
                lineTo(size.width - side, size.height / 2)
                lineTo(side, size.height)
                close()
            }, color)
        }
    }
}

@Composable
private fun CalendarGrid(
    day: LocalDate,
    entriesForMonth: (YearMonth) -> Map<LocalDate, List<JSONObject>>,
    select: (LocalDate) -> Unit,
    onCreateForDate: (LocalDate) -> Unit,
) {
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

    // When the user finishes swiping to another month, sync the selected date.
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

    // When the selected date moves to another month externally (arrow buttons,
    // "today", or tapping an adjacent-month cell), smoothly animate the pager.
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
    Column(Modifier.fillMaxWidth().background(colors.surface.copy(alpha = .55f))) {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 24.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            MonthArrow(true) { select(day.minusMonths(1)) }
            Text(
                "${visibleMonth.monthValue}月 ${visibleMonth.year}",
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.Bold,
            )
            MonthArrow(false) { select(day.plusMonths(1)) }
        }
        Row(Modifier.fillMaxWidth().padding(horizontal = 14.dp)) {
            "日月火水木金土".forEachIndexed { idx, name ->
                Box(Modifier.weight(1f).height(22.dp), contentAlignment = Alignment.Center) {
                    Text(
                        name.toString(),
                        style = MaterialTheme.typography.labelMedium,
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
            MonthGridPage(
                month = pageMonth,
                selectedDay = day,
                today = today,
                byDay = entriesForMonth(pageMonth),
                select = select,
                onCreateForDate = onCreateForDate,
            )
        }
    }
}

@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
@Composable
private fun MonthGridPage(
    month: YearMonth,
    selectedDay: LocalDate,
    today: LocalDate,
    byDay: Map<LocalDate, List<JSONObject>>,
    select: (LocalDate) -> Unit,
    onCreateForDate: (LocalDate) -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    val aoi = MaterialTheme.aoiColors
    val first = month.atDay(1)
    val start = first.minusDays((first.dayOfWeek.value % 7).toLong())
    val weeks = (first.dayOfWeek.value % 7 + month.lengthOfMonth() + 6) / 7
    Column(Modifier.fillMaxWidth().padding(horizontal = 14.dp)) {
        repeat(weeks) { week ->
            Row(Modifier.fillMaxWidth()) {
                repeat(7) { column ->
                    val date = start.plusDays((week * 7 + column).toLong())
                    val appointments = byDay[date].orEmpty()
                    val holiday = JapaneseHolidays.holidayName(date)
                    val current = selectedDay == date
                    val isToday = date == today
                    val outside = date.month != month.month
                    val accent = when {
                        current -> aoi.onSelectedDayContainer
                        isToday -> aoi.todayAccent
                        outside && holiday != null -> aoi.sundayAccent.copy(alpha = .6f)
                        outside -> colors.onSurfaceVariant.copy(alpha = .6f)
                        holiday != null || column == 0 -> aoi.sundayAccent
                        column == 6 -> aoi.saturdayAccent
                        else -> colors.onSurface
                    }
                    // Compact cell: date, optional holiday label, and appointment lines
                    // in >= 48dp (full tap target). No filler week is added for 5-week
                    // months, so the agenda sits right under the grid.
                    val cellBorder = when {
                        isToday && current -> Modifier.border(1.5.dp, aoi.todayAccent, MaterialTheme.shapes.small)
                        current -> Modifier.border(1.dp, colors.primary, MaterialTheme.shapes.small)
                        isToday -> Modifier.border(1.dp, aoi.todayAccent, MaterialTheme.shapes.small)
                        else -> Modifier
                    }
                    val description = buildString {
                        append(date.format(dayHeading))
                        if (holiday != null) {
                            append("、")
                            append(holiday)
                        }
                        append("、")
                        append(appointments.size)
                        append("件")
                    }
                    Column(
                        Modifier.weight(1f).padding(vertical = 2.dp)
                            .background(if (current) aoi.selectedDayContainer else Color.Transparent, MaterialTheme.shapes.small)
                            .then(cellBorder)
                            .combinedClickable(
                                onClick = { select(date) },
                                onDoubleClick = { onCreateForDate(date) },
                            )
                            .semantics { contentDescription = description }
                            .heightIn(min = 48.dp).padding(horizontal = 2.dp, vertical = 1.dp),
                    ) {
                        Text(
                            date.dayOfMonth.toString(),
                            Modifier.align(Alignment.CenterHorizontally),
                            color = accent,
                            fontWeight = FontWeight.Bold,
                            style = MaterialTheme.typography.labelMedium,
                        )
                        if (holiday != null) {
                            Text(
                                holiday,
                                Modifier.align(Alignment.CenterHorizontally),
                                color = when {
                                    current -> aoi.onSelectedDayContainer
                                    outside -> aoi.sundayAccent.copy(alpha = .6f)
                                    else -> aoi.sundayAccent
                                },
                                fontSize = 8.sp,
                                lineHeight = 10.sp,
                                fontWeight = FontWeight.Medium,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                        appointments.take(if (holiday != null) 1 else if (appointments.size > 2) 1 else 2).forEach { row ->
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Box(Modifier.size(4.dp).background(calendarColor(row), CircleShape))
                                Text(
                                    row.label("title"),
                                    Modifier.padding(start = 2.dp),
                                    maxLines = 1,
                                    fontSize = 9.sp,
                                    lineHeight = 11.sp,
                                    overflow = TextOverflow.Ellipsis,
                                    textDecoration = if (row.label("status") == "closed") TextDecoration.LineThrough else null,
                                )
                            }
                        }
                        val overflowCount = if (holiday != null) {
                            (appointments.size - 1).coerceAtLeast(0)
                        } else if (appointments.size > 2) {
                            appointments.size - 1
                        } else {
                            0
                        }
                        if (overflowCount > 0) {
                            Text(
                                "+$overflowCount",
                                fontSize = 9.sp,
                                lineHeight = 11.sp,
                                color = colors.onSurfaceVariant,
                            )
                        }
                    }
                }
            }
        }
    }
}

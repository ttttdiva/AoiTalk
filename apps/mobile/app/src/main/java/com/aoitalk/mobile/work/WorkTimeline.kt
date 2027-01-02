package com.aoitalk.mobile.work

import androidx.compose.foundation.*
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.repeatOnLifecycle
import com.aoitalk.mobile.aoiColors
import com.aoitalk.mobile.chat.Notice
import com.aoitalk.mobile.chat.timeOf
import com.aoitalk.mobile.failureMessage
import com.aoitalk.mobile.rememberAction
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import java.time.LocalDate
import java.time.ZoneId

// Keep the last successful reads within the signed-in WorkStore. Never save the log in a Bundle.
internal class OverviewCache {
    var open = false
    val extra = mutableStateOf(emptyList<ChatRow>())
    var reload by mutableIntStateOf(0)
    var limits by mutableStateOf<WorkLimits?>(null)
    val timelines = mutableStateMapOf<Int, Pair<Timeline, Long>>()
    var log by mutableStateOf<Pair<String, WorkLog>?>(null)
}

internal fun overviewGroups(chats: List<ChatRow>, day: LocalDate): List<Pair<String, List<ChatRow>>> {
    val groups = chats.groupBy { it.status }
    val queued = groups["queued"].orEmpty().sortedWith(compareByDescending<ChatRow> { it.priority }
        .thenBy { timeOf(it.createdAt) }.thenBy { it.id })
    val finished = chats.filter {
        it.status in listOf("done", "failed", "cancelled") &&
            timeOf(it.finishedAt ?: it.updatedAt)?.atZone(ZoneId.systemDefault())?.toLocalDate() == day
    }.sortedByDescending { timeOf(it.finishedAt ?: it.updatedAt) }
    return listOf("実行中" to groups["running"].orEmpty(), "返事待ち" to groups["blocked"].orEmpty(),
        "空き待ち" to queued, "今日の結果" to finished)
}

private val panes = listOf("実行中", "タイムライン", "ログ")
private val periods = listOf(10, 60, 360, 1440)

@Composable
internal fun WorkTimeline(store: WorkStore, account: String, initial: String?, open: (String) -> Unit) {
    val prefs = LocalContext.current.getSharedPreferences("workspace.overview", 0)
    var pane by rememberSaveable(account, initial) {
        mutableIntStateOf(when (initial) {
            "running" -> 0
            "timeline" -> 1
            else -> prefs.getInt("$account.pane", 1).takeIf { it in panes.indices } ?: 1
        })
    }
    var minutes by rememberSaveable(account) {
        mutableIntStateOf(prefs.getInt("$account.minutes", 360).takeIf { it in periods } ?: 360)
    }
    // The server answers in whole hours. Shorter periods are cut out of one hour here.
    val hours = maxOf(1, minutes / 60)
    var chat by rememberSaveable(account) { mutableStateOf("") }
    var limit by rememberSaveable(account, chat) { mutableIntStateOf(200) }
    val cache = store.overview
    val state by store.state.collectAsStateWithLifecycle()
    val online by store.online.collectAsStateWithLifecycle()
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val phase by lifecycle.currentStateFlow.collectAsState()
    val listed = if (pane == 1) state.list?.chats.orEmpty() else workRows(store, phase == Lifecycle.State.RESUMED, cache)
    val chats = remember(listed, state.today) {
        (state.today?.running.orEmpty() + state.today?.queued.orEmpty() + listed)
            .filterNot { it.unavailable }.associateBy { it.id }.values.toList()
    }
    val mark = remember(chats) { chats.map { Triple(it.id, it.status, it.members.map { m -> m.state }) } }
    var error by remember(pane, hours, chat) { mutableStateOf<String?>(null) }
    var loading by remember { mutableStateOf(false) }
    val action = rememberAction(store)
    val running = chats.any { it.status == "running" || it.members.any { member -> member.state == "running" } }
    LaunchedEffect(lifecycle, store, online, pane, hours, chat, limit, mark, state.today?.paused, action.busy, cache.reload) {
        if (!online || action.busy) return@LaunchedEffect
        lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            do {
                loading = true
                try {
                    when (pane) {
                        0 -> cache.limits = store.api.limits()
                        1 -> cache.timelines[hours] = store.api.timeline(hours) to System.currentTimeMillis()
                        2 -> cache.log = chat to store.api.log(chat.ifEmpty { null }, limit)
                    }
                    error = null
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    error = failureMessage(e)
                } finally {
                    loading = false
                }
                val live = pane == 1 && cache.timelines[hours]?.first?.chats?.any { row ->
                    row.lanes.any { lane -> lane.runs.any { it.state == "running" } }
                } == true
                if (!running && !live) break
                delay(10_000)
                if (pane == 0) store.refresh()
            } while (true)
        }
    }
    Column(Modifier.fillMaxSize()) {
        Choices(panes, pane) {
            pane = it
            prefs.edit().putInt("$account.pane", it).apply()
        }
        val problem = if (!online) "オフライン" else error ?: state.error
        Notice(problem, { cache.reload++; store.refresh() }, error = online)
        if (loading && when (pane) {
                0 -> cache.limits == null
                1 -> hours !in cache.timelines
                else -> cache.log?.first != chat
            }) LinearProgressIndicator(Modifier.fillMaxWidth())
        key(pane) {
            when (pane) {
                0 -> {
                    fun update(paused: Boolean? = null, count: Int? = null) = action.run {
                        cache.limits = store.api.updateLimits(paused, count)
                        store.refresh()
                    }
                    Notice(action.message, { action.refresh(); cache.reload++ })
                    Running(store, chats, cache.limits, online && !action.busy, open,
                        pause = { update(paused = it) }, change = { update(count = it) })
                }
                1 -> {
                    Chart(cache.timelines[hours], state.today?.paused, open, minutes) {
                        minutes = it
                        prefs.edit().putInt("$account.minutes", it).apply()
                    }
                }
                2 -> {
                    ChatFilter(chats, chat) { chat = it }
                    key(chat) {
                        LogRows(cache.log?.takeIf { it.first == chat }?.second, open,
                            more = limit < 2000, enabled = online && !loading, older = { limit += 200 })
                    }
                }
            }
        }
    }
}

/** Equal widths, until large text would break the longest label. */
@Composable
internal fun labelWeight(label: String) = if (LocalDensity.current.fontScale > 1.35f) label.length + 1f else 1f

@Composable
private fun Choices(labels: List<String>, selected: Int, choose: (Int) -> Unit) {
    Row(Modifier.fillMaxWidth().selectableGroup().padding(horizontal = 8.dp)) {
        labels.forEachIndexed { index, label ->
            val active = index == selected
            Box(Modifier.weight(labelWeight(label)).selectable(active, role = Role.RadioButton) { choose(index) }
                .heightIn(min = 48.dp).padding(vertical = 6.dp)
                .background(if (active) MaterialTheme.aoiColors.chipSelectedContainer else MaterialTheme.aoiColors.chipContainer,
                    MaterialTheme.shapes.small).padding(4.dp), contentAlignment = Alignment.Center) {
                Text(label, style = MaterialTheme.typography.labelLarge,
                    color = if (active) MaterialTheme.aoiColors.onChipSelectedContainer else MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
}

@Composable
private fun Running(store: WorkStore, chats: List<ChatRow>, limits: WorkLimits?, enabled: Boolean,
                    open: (String) -> Unit, pause: (Boolean) -> Unit, change: (Int) -> Unit) {
    val state by store.state.collectAsStateWithLifecycle()
    val paused = limits?.paused ?: (state.today?.paused == true || chats.any { it.paused })
    val day = LocalWorkNow.current.toLocalDate()
    val groups = remember(chats, day) { overviewGroups(chats, day) }
    LazyColumn(Modifier.fillMaxSize()) {
        if (limits != null) item {
            val edit = enabled && limits.canUpdate
            Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                Text("同時に進める数", Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
                IconButton({ change(limits.concurrent - 1) }, enabled = edit && limits.concurrent > 1,
                    modifier = Modifier.semantics { contentDescription = "同時に進める数を減らす" }) { Text("−") }
                Text("${limits.concurrent}人")
                IconButton({ change(limits.concurrent + 1) }, enabled = edit && limits.concurrent < limits.limit,
                    modifier = Modifier.semantics { contentDescription = "同時に進める数を増やす" }) { Text("＋") }
            }
            if (!paused && limits.canUpdate) TextButton({ pause(true) }, enabled = edit) { Text("一時停止") }
        }
        if (paused) item { PauseNotice(store, limits?.canUpdate == true && enabled) { pause(false) } }
        for ((title, rows) in groups) {
            if (rows.isEmpty() && title != "実行中") continue
            item {
                Text("$title ${rows.size}", Modifier.padding(12.dp).semantics { heading() },
                    style = MaterialTheme.typography.titleSmall)
                if (rows.isEmpty()) Text("なし", Modifier.padding(horizontal = 12.dp))
            }
            items(rows, key = { it.id }) { WorkRow(it, open, paused) }
        }
    }
}

@Composable
private fun Chart(data: Pair<Timeline, Long>?, paused: Boolean?, open: (String) -> Unit,
                  minutes: Int, choose: (Int) -> Unit) {
    val colors = MaterialTheme.aoiColors
    val tones = mapOf("run" to MaterialTheme.colorScheme.primary, "done" to colors.success,
        "bad" to colors.danger, "off" to MaterialTheme.colorScheme.onSurfaceVariant)
    // Nothing is read again while nobody works, but the period still ends now.
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val tick by produceState(System.currentTimeMillis(), lifecycle) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            while (true) { value = System.currentTimeMillis(); delay(30_000) }
        }
    }
    val now = maxOf(tick, data?.second ?: 0L)
    val since = now - minutes * 60_000L
    val rows = remember(data, paused, now, minutes) { data?.let { tracks(within(it.first.chats, since), now, paused) }.orEmpty() }
    val range = remember(data, rows) { data?.let { windowOf(since, rows, now) } }
    LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(horizontal = 12.dp)) {
        item {
            Choices(periods.map { if (it < 60) "${it}分" else "${it / 60}時間" }, periods.indexOf(minutes)) { choose(periods[it]) }
            FlowRow(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                for ((tone, label) in listOf("run" to "実行中", "done" to "完了", "bad" to "失敗", "off" to "交代・中断")) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Spacer(Modifier.size(12.dp, 6.dp).background(tones.getValue(tone)))
                        Text(label, Modifier.padding(start = 4.dp), style = MaterialTheme.typography.labelSmall)
                    }
                }
            }
        }
        if (range == null) return@LazyColumn
        if (rows.isEmpty()) item { Text("なし", Modifier.padding(vertical = 12.dp)) }
        else item { Ticks(range, if (range.from > since) 4 else mapOf(10 to 5, 360 to 6)[minutes] ?: 4) }
        items(rows, key = { it.chat.id }) { row ->
            TrackRow(row, range, tones, paused ?: row.chat.paused, open)
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
        }
    }
}

@Composable
private fun Ticks(range: Window, even: Int) {
    BoxWithConstraints(Modifier.fillMaxWidth().padding(vertical = 8.dp)) {
        val scale = LocalDensity.current.fontScale
        val steps = when {
            maxWidth < 280.dp * scale -> 2
            even == 6 && maxWidth < 340.dp * scale -> 3
            else -> even
        }
        for (i in 0..steps) {
            val ms = range.from + (range.to - range.from) * i / steps
            val label = if (i == 0) timelineStamp(ms, range.to).replace(' ', '\n') else timelineClock(ms)
            Text(label, Modifier.align(androidx.compose.ui.BiasAlignment(i * 2f / steps - 1f, 1f)),
                style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

private typealias Tones = Map<String, androidx.compose.ui.graphics.Color>

@Composable
private fun TrackRow(row: Track, range: Window, tones: Tones, paused: Boolean, open: (String) -> Unit) {
    var expanded by rememberSaveable { mutableStateOf(false) }
    var picked by rememberSaveable { mutableStateOf<String?>(null) }
    val status = if (row.running) "running" else row.chat.status
    val large = LocalDensity.current.fontScale > 1.35f
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        StateMark(chatMark(status, row.chat.asks, paused),
            if (paused && status == "queued") "一時停止中" else statusLabel(status, row.chat.asks))
        ChatTitle(row.chat.title, Modifier.weight(1f)) { open("work/${row.chat.id}") }
        if (row.lanes.size > 1) TextButton({ expanded = !expanded },
            modifier = Modifier.semantics { stateDescription = if (expanded) "展開中" else "折りたたみ" },
            contentPadding = PaddingValues(4.dp)) {
            Text("${row.lanes.size}人 " + if (expanded) "⌃" else "⌄")
        }
        if (!large) Text(row.time, style = MaterialTheme.typography.labelMedium)
    }
    if (large) Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.CenterEnd) {
        Text(row.time, style = MaterialTheme.typography.labelMedium)
    }
    fun select(id: String) { picked = if (picked == id) null else id }
    if (expanded && row.lanes.size > 1) {
        for (lane in row.lanes) {
            val parts = remember(lane, range) { partsOf(lane, range.to) }
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                val name = lane.label.ifBlank { "担当" }
                Face(name, lane.runs.lastOrNull()?.state ?: "resting", Modifier.size(18.dp), lane.logo)
                Text(name, Modifier.weight(1f),
                    style = MaterialTheme.typography.bodySmall)
                Text(laneTime(lane, range.to), style = MaterialTheme.typography.labelMedium)
            }
            Lines(packed(parts), range, tones, ::select)
        }
    } else Lines(row.rows, range, tones, ::select)
    if (picked != null) row.rows.asSequence().flatten().find { it.runId == picked }?.let {
        Text(it.tip.replace('\n', ' '), Modifier.horizontalScroll(rememberScrollState()).padding(bottom = 8.dp),
            maxLines = 1, style = MaterialTheme.typography.bodySmall)
    }
}

@Composable
private fun ChatTitle(title: String, modifier: Modifier, open: () -> Unit) {
    Box(modifier.clickable(role = Role.Button, onClick = open).heightIn(min = 48.dp), contentAlignment = Alignment.CenterStart) {
        Text(title, maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.titleSmall)
    }
}

@Composable
private fun Lines(rows: List<List<Part>>, range: Window, tones: Tones, select: (String) -> Unit) {
    val parts = remember(rows, range) { rows.map { line -> line.filter { it.end >= range.from && it.start <= range.to } } }
    val base = MaterialTheme.colorScheme.surfaceVariant
    val description = remember(parts) { parts.flatten().joinToString("、") { it.tip.replace('\n', ' ') } }
    val latest by rememberUpdatedState(select)
    fun x(ms: Long, width: Float) = ((ms - range.from).toFloat() / (range.to - range.from).coerceAtLeast(1))
        .coerceIn(0f, 1f) * width
    val height = maxOf(36, parts.size * 16 + 4)
    Canvas(Modifier.fillMaxWidth().height(height.dp).semantics {
        if (description.isNotEmpty()) contentDescription = description
    }.pointerInput(parts, range) {
        detectTapGestures { tap ->
            if (parts.isEmpty()) return@detectTapGestures
            val line = parts[(tap.y * parts.size / size.height).toInt().coerceIn(parts.indices)]
            fun distance(part: Part) = maxOf(0f, x(part.start, size.width.toFloat()) - tap.x,
                tap.x - x(part.end, size.width.toFloat()))
            line.minByOrNull(::distance)?.takeIf { distance(it) <= 8.dp.toPx() }?.let { latest(it.runId) }
        }
    }) {
        val h = if (parts.size > 1) 7.dp.toPx() else 10.dp.toPx()
        val step = size.height / parts.size.coerceAtLeast(1)
        repeat(parts.size.coerceAtLeast(1)) { i ->
            val y = step * (i + .5f) - h / 2
            drawRect(base, Offset(0f, y), Size(size.width, h))
            for (part in parts.getOrNull(i).orEmpty()) {
                val left = x(part.start, size.width).coerceAtMost((size.width - 2.dp.toPx()).coerceAtLeast(0f))
                val right = maxOf(x(part.end, size.width), left + 2.dp.toPx())
                drawRect(tones.getValue(part.tone), Offset(left, y), Size(right - left, h))
            }
        }
    }
}

@Composable
private fun ChatFilter(chats: List<ChatRow>, selected: String, change: (String) -> Unit) {
    var menu by remember { mutableStateOf(false) }
    val all = "すべてのチャット"
    TextButton({ menu = true }, Modifier.fillMaxWidth()) {
        Text(if (selected.isEmpty()) all else chats.find { it.id == selected }?.title ?: "チャット",
            maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
        Text("⌄")
    }
    if (menu) AlertDialog(onDismissRequest = { menu = false }, title = { Text("チャット") },
        text = {
            LazyColumn {
                item { DropdownMenuItem({ Text(all) }, { menu = false; change("") }) }
                items(chats, key = { it.id }) { row ->
                    DropdownMenuItem({ Text(row.title) }, { menu = false; change(row.id) })
                }
            }
        }, confirmButton = { TextButton({ menu = false }) { Text("閉じる") } })
}

@Composable
private fun LogRows(log: WorkLog?, open: (String) -> Unit, more: Boolean, enabled: Boolean, older: () -> Unit) {
    if (log == null) return
    LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(horizontal = 12.dp)) {
        if (log.groups.isEmpty()) item { Text("なし") }
        items(log.groups, key = { it.id }) { group ->
            var expanded by rememberSaveable { mutableStateOf(false) }
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                ChatTitle(group.title, Modifier.weight(1f)) { open("work/${group.chatId}") }
                if (group.label.isNotEmpty()) Text(group.label, Modifier.weight(1f, fill = false), style = MaterialTheme.typography.bodySmall)
                val day = workDay(group.lines.firstNotNullOfOrNull { it.at })
                if (day != "今日") Text(day, style = MaterialTheme.typography.labelSmall)
            }
            for (line in if (expanded) group.lines else group.lines.take(6)) {
                val label = when (line.kind) {
                    "start" -> "開始"
                    "end" -> ending(line.state, line.reason)
                    else -> line.tool + (if (line.ok) " " else "（失敗） ") + line.what
                }
                Row(Modifier.padding(vertical = 3.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(timeOf(line.at)?.let { timelineClock(it.toEpochMilli()) } ?: "—",
                        style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    Text(label, style = MaterialTheme.typography.bodySmall, color = when {
                        line.kind == "tool" && !line.ok || line.state == "failed" -> MaterialTheme.aoiColors.danger
                        line.kind == "tool" -> MaterialTheme.colorScheme.onSurface
                        else -> MaterialTheme.colorScheme.onSurfaceVariant
                    })
                }
            }
            if (!expanded && group.lines.size > 6) TextButton({ expanded = true }) { Text("ほか${group.lines.size - 6}行") }
            HorizontalDivider(Modifier.padding(top = 8.dp), color = MaterialTheme.colorScheme.outlineVariant)
        }
        if (log.more && more) item { TextButton(older, enabled = enabled) { Text("以前の記録") } }
    }
}

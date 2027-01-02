package com.aoitalk.mobile

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import kotlinx.coroutines.flow.distinctUntilChanged
import org.json.JSONObject
import java.time.LocalDate
import java.time.LocalTime
import java.time.YearMonth
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

private val wallDateTimeFmt = DateTimeFormatter.ofPattern("uuuu-MM-dd HH:mm")
private val rruleWeekdayOrder = listOf("MO" to "月", "TU" to "火", "WE" to "水", "TH" to "木", "FR" to "金", "SA" to "土", "SU" to "日")

private val editableFrequencies = setOf("DAILY", "WEEKLY", "MONTHLY", "YEARLY")

/** ダイアログで編集できない FREQ の RRULE を、そのまま残す選択肢。 */
internal const val RECURRENCE_KEEP = "KEEP"

internal data class ParsedRecurrence(
    val frequency: String = "",
    val interval: Int = 1,
    val weekdays: Set<String> = emptySet(),
)

internal data class TaskRecurrenceConfig(
    val rrule: String = "",
    val skipWeekend: Boolean = false,
    val skipHoliday: Boolean = false,
    val skipMode: String = "shift_forward",
    val recurForever: Boolean = true,
    val endCount: Int? = null,
    val endDate: String? = null,
    val triggerStatus: String = "closed",
    val resetStatusTo: String = "open",
    val createNew: Boolean = false,
    val timezone: String = ZoneId.systemDefault().id,
)

internal fun parseRecurrenceConfig(existing: JSONObject?, fallbackRrule: String? = null): TaskRecurrenceConfig {
    val rrule = existing?.stringOrNull("rrule") ?: fallbackRrule.orEmpty()
    val rawEndDate = existing?.stringOrNull("end_date")?.take(10)?.takeIf { it.length == 10 }
    val rawEndCount = existing?.takeIf { !it.isNull("end_count") }?.optInt("end_count", -1)?.takeIf { it > 0 }
    val recurForever = existing?.optBoolean("recur_forever", rawEndCount == null && rawEndDate == null)
        ?: (rawEndCount == null && rawEndDate == null)
    return TaskRecurrenceConfig(
        rrule = rrule,
        skipWeekend = existing?.optBoolean("skip_weekend", false) == true,
        skipHoliday = existing?.optBoolean("skip_holiday", false) == true,
        skipMode = existing?.stringOrNull("skip_mode")?.takeIf { it in setOf("shift_forward", "omit") } ?: "shift_forward",
        recurForever = recurForever,
        endCount = if (recurForever) null else rawEndCount,
        endDate = if (recurForever) null else rawEndDate,
        triggerStatus = existing?.stringOrNull("trigger_status")?.takeIf { it.isNotBlank() } ?: "closed",
        resetStatusTo = existing?.stringOrNull("reset_status_to")?.takeIf { it.isNotBlank() } ?: "open",
        createNew = existing?.optBoolean("create_new", false) == true,
        timezone = existing?.stringOrNull("timezone")?.takeIf { it.isNotBlank() } ?: ZoneId.systemDefault().id,
    )
}

internal fun parseRrule(rrule: String?): ParsedRecurrence {
    if (rrule.isNullOrBlank()) return ParsedRecurrence()
    val parts = rrule.trim().uppercase(Locale.ROOT).split(";").mapNotNull { token ->
        val idx = token.indexOf('=')
        if (idx <= 0) null else token.substring(0, idx) to token.substring(idx + 1)
    }.toMap()
    val freq = parts["FREQ"].orEmpty().takeIf { it in editableFrequencies }.orEmpty()
    val interval = (parts["INTERVAL"]?.toIntOrNull() ?: 1).coerceAtLeast(1)
    val days = parts["BYDAY"]?.split(",")?.map { it.trim() }
        ?.filter { d -> rruleWeekdayOrder.any { it.first == d } }?.toSet().orEmpty()
    return ParsedRecurrence(freq, interval, days)
}

/**
 * ダイアログの選択を RRULE にする。[original] のうちダイアログが解釈しない指定は引き継ぐ。
 * 選択が元のままなら元の文字列を返す。頻度を変えた場合、日や月の絞り込み（BY*）は
 * 意味が変わるため引き継がず、終了条件（COUNT / UNTIL）と WKST だけを残す。
 */
internal fun buildRrule(frequency: String, interval: Int, weekdays: Set<String>, original: String? = null): String? {
    if (frequency == RECURRENCE_KEEP) return original
    if (frequency !in editableFrequencies) return null
    val safeInterval = interval.coerceAtLeast(1)
    val parsed = parseRrule(original)
    val sameFrequency = parsed.frequency == frequency
    if (sameFrequency && parsed.interval == safeInterval && parsed.weekdays == weekdays) return original
    val carried = original.orEmpty().split(";").map { it.trim() }.filter { token ->
        val key = token.substringBefore('=').uppercase(Locale.ROOT)
        when {
            '=' !in token || key == "FREQ" || key == "INTERVAL" -> false
            key == "BYDAY" && frequency == "WEEKLY" -> false
            key.startsWith("BY") -> sameFrequency
            else -> true
        }
    }
    return buildList {
        add("FREQ=$frequency")
        if (safeInterval > 1) add("INTERVAL=$safeInterval")
        if (frequency == "WEEKLY") {
            val ordered = rruleWeekdayOrder.map { it.first }.filter { it in weekdays }
            if (ordered.isNotEmpty()) add("BYDAY=" + ordered.joinToString(","))
        }
        addAll(carried)
    }.joinToString(";")
}

internal fun recurrenceDisplayLabel(rrule: String?): String {
    if (rrule.isNullOrBlank()) return ""
    val parsed = parseRrule(rrule)
    if (parsed.frequency.isEmpty()) return rrule
    val unit = when (parsed.frequency) {
        "DAILY" -> if (parsed.interval == 1) "毎日" else "${parsed.interval}日ごと"
        "WEEKLY" -> if (parsed.interval == 1) "毎週" else "${parsed.interval}週ごと"
        "MONTHLY" -> if (parsed.interval == 1) "毎月" else "${parsed.interval}か月ごと"
        "YEARLY" -> if (parsed.interval == 1) "毎年" else "${parsed.interval}年ごと"
        else -> return rrule
    }
    if (parsed.frequency == "WEEKLY" && parsed.weekdays.isNotEmpty()) {
        val labels = rruleWeekdayOrder.filter { it.first in parsed.weekdays }.joinToString("・") { it.second }
        if (labels.isNotEmpty()) return "$unit（$labels）"
    }
    return unit
}

internal fun shortDateDisplay(raw: String, allDay: Boolean, today: LocalDate = LocalDate.now()): String {
    val clean = raw.replace('T', ' ').trim()
    if (clean.isEmpty()) return "未設定"
    val datePart = clean.take(10)
    val parsed = runCatching { LocalDate.parse(datePart) }.getOrNull() ?: return clean.take(if (allDay) 10 else 16)
    val dateText = if (parsed.year == today.year) "${parsed.monthValue}/${parsed.dayOfMonth}"
        else "${parsed.year}/${parsed.monthValue}/${parsed.dayOfMonth}"
    if (allDay || clean.length < 16) return dateText
    return "$dateText ${clean.substring(11, 16)}"
}

internal fun parseLocalDateAndTime(raw: String, defaultHour: Int = 9): Pair<LocalDate, LocalTime> {
    val clean = raw.replace('T', ' ').trim()
    val date = runCatching { LocalDate.parse(clean.take(10)) }.getOrNull() ?: LocalDate.now()
    val time = if (clean.length >= 16) {
        runCatching { LocalTime.parse(clean.substring(11, 16)) }.getOrNull() ?: LocalTime.of(defaultHour, 0)
    } else LocalTime.of(defaultHour, 0)
    return date to time
}

internal fun formatWallClock(date: LocalDate, time: LocalTime, allDay: Boolean): String =
    if (allDay) date.toString() else date.atTime(time.hour, time.minute).format(wallDateTimeFmt)

/** 分のステッパー。5分刻みの位置へ移る（07 なら + で 10、− で 05）。 */
internal fun stepMinute(minute: Int, up: Boolean): Int =
    if (up) (minute / 5 + 1) * 5 % 60 else ((minute + 4) / 5 * 5 + 55) % 60

internal fun reconcileTaskDates(
    editingStart: Boolean,
    picked: String,
    currentStart: String,
    currentEnd: String,
    allDay: Boolean,
): Pair<String, String> {
    var nextStart = if (editingStart) picked else currentStart
    var nextEnd = if (editingStart) currentEnd else picked
    if (allDay) {
        if (nextStart.length > 10) nextStart = nextStart.take(10)
        if (nextEnd.length > 10) nextEnd = nextEnd.take(10)
    } else {
        if (nextStart.length == 10) nextStart = "$nextStart 09:00"
        if (nextEnd.length == 10) nextEnd = "$nextEnd 10:00"
    }
    if (nextStart.isNotBlank() && nextEnd.isNotBlank()) {
        val (sDate, sTime) = parseLocalDateAndTime(nextStart, 9)
        val (eDate, eTime) = parseLocalDateAndTime(nextEnd, 10)
        val sDt = sDate.atTime(if (allDay) LocalTime.MIDNIGHT else sTime)
        val eDt = eDate.atTime(if (allDay) LocalTime.MIDNIGHT else eTime)
        if (allDay && eDate < sDate) {
            if (editingStart) nextEnd = sDate.toString() else nextStart = eDate.toString()
        } else if (!allDay && !eDt.isAfter(sDt)) {
            if (editingStart) {
                val adj = sDt.plusHours(1)
                nextEnd = adj.format(wallDateTimeFmt)
            } else {
                val adj = eDt.minusHours(1)
                nextStart = adj.format(wallDateTimeFmt)
            }
        }
    }
    return nextStart to nextEnd
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun TaskDateFields(
    start: String,
    end: String,
    allDay: Boolean,
    enabled: Boolean,
    onCommit: (nextStart: String, nextEnd: String, nextAllDay: Boolean) -> Unit,
    recurrenceLabel: String = "",
    onOpenRecurrence: (() -> Unit)? = null,
) {
    var pickerTarget by remember { mutableStateOf<String?>(null) } // "start" or "end"
    val colors = MaterialTheme.colorScheme
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Row(
            Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            for ((key, label, value) in listOf(
                Triple("start", "開始", start),
                Triple("end", "Due Date", end),
            )) {
                val display = shortDateDisplay(value, allDay)
                Surface(
                    onClick = { pickerTarget = key },
                    modifier = Modifier.weight(1f).semantics { contentDescription = "${label}日時を選択" },
                    enabled = enabled,
                    color = colors.surfaceVariant.copy(alpha = 0.55f),
                    shape = MaterialTheme.shapes.small,
                    border = BorderStroke(1.dp, colors.outlineVariant),
                ) {
                    Row(
                        Modifier.fillMaxWidth().padding(start = 10.dp, end = 4.dp, top = 7.dp, bottom = 7.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        Box(Modifier.size(16.dp)) { Mark("calendar") }
                        Column(Modifier.weight(1f)) {
                            Text(label, color = colors.onSurfaceVariant, fontSize = 11.sp)
                            Text(
                                display,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                style = MaterialTheme.typography.bodyMedium,
                                color = if (value.isBlank()) colors.onSurfaceVariant else colors.onSurface,
                            )
                        }
                        if (value.isNotBlank() && enabled) {
                            IconButton(
                                onClick = {
                                    if (key == "start") onCommit("", end, allDay)
                                    else onCommit(start, "", allDay)
                                },
                                modifier = Modifier.size(28.dp).semantics { contentDescription = "${label}日時をクリア" },
                            ) {
                                Text("×", style = MaterialTheme.typography.labelLarge, color = colors.onSurfaceVariant)
                            }
                        }
                    }
                }
            }
        }
        val showAllDayChip = allDay && (start.isNotBlank() || end.isNotBlank())
        if (showAllDayChip) {
            FlowRow(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                AssistChip(
                    onClick = { if (enabled) pickerTarget = if (start.isNotBlank()) "start" else "end" },
                    enabled = enabled,
                    label = { Text("終日", style = MaterialTheme.typography.labelMedium) },
                )
            }
        }
    }

    pickerTarget?.let { target ->
        val editingStart = target == "start"
        val currentVal = if (editingStart) start else end
        TaskDatePickerDialog(
            title = if (editingStart) "Start Date" else "Due Date",
            initialValue = currentVal,
            initialAllDay = allDay,
            defaultHour = if (editingStart) 9 else 10,
            recurrenceLabel = recurrenceLabel,
            onOpenRecurrence = onOpenRecurrence?.let { openRec ->
                { picked, nextAllDay ->
                    val (ns, ne) = reconcileTaskDates(editingStart, picked, start, end, nextAllDay)
                    onCommit(ns, ne, nextAllDay)
                    pickerTarget = null
                    openRec()
                }
            },
            onDismiss = { pickerTarget = null },
            onClear = {
                val (ns, ne) = if (editingStart) "" to end else start to ""
                onCommit(ns, ne, allDay)
                pickerTarget = null
            },
            onConfirm = { picked, nextAllDay ->
                val (ns, ne) = reconcileTaskDates(editingStart, picked, start, end, nextAllDay)
                onCommit(ns, ne, nextAllDay)
                pickerTarget = null
            },
        )
    }
}

@Composable
internal fun TaskDatePickerDialog(
    title: String,
    initialValue: String,
    initialAllDay: Boolean,
    defaultHour: Int = 9,
    recurrenceLabel: String = "",
    onOpenRecurrence: ((picked: String, nextAllDay: Boolean) -> Unit)? = null,
    onDismiss: () -> Unit,
    onClear: () -> Unit,
    onConfirm: (picked: String, nextAllDay: Boolean) -> Unit,
) {
    val (initDate, initTime) = remember(initialValue) { parseLocalDateAndTime(initialValue, defaultHour) }
    var localAllDay by remember(initialAllDay) { mutableStateOf(initialAllDay) }
    var selectedDate by remember(initDate) { mutableStateOf(initDate) }
    var displayMonth by remember(initDate) { mutableStateOf(YearMonth.from(initDate)) }
    var hour by remember(initTime) { mutableIntStateOf(initTime.hour) }
    var minute by remember(initTime) { mutableIntStateOf(initTime.minute) }
    val today = remember { LocalDate.now() }
    val colors = MaterialTheme.colorScheme

    fun currentFormatted(): String =
        formatWallClock(selectedDate, LocalTime.of(hour, minute), localAllDay)

    Dialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(usePlatformDefaultWidth = false),
    ) {
        Surface(
            modifier = Modifier.fillMaxWidth(0.94f).widthIn(max = 420.dp),
            shape = MaterialTheme.shapes.extraLarge,
            color = colors.surface,
            tonalElevation = 6.dp,
        ) {
            Column(
                Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 14.dp)
                    .verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text(title, Modifier.weight(1f), style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
                    TextButton(
                        onClick = {
                            selectedDate = today
                            displayMonth = YearMonth.from(today)
                        },
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 4.dp),
                    ) { Text("今日") }
                }
                // 終日トグルをダイアログ内に配置（日付欄の横に置かない）
                Row(
                    Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("終日", Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
                    Switch(
                        checked = localAllDay,
                        onCheckedChange = { localAllDay = it },
                        modifier = Modifier.semantics { contentDescription = "終日" },
                    )
                }
                HorizontalDivider()
                // カレンダー月切替ヘッダー（左右スワイプ＋矢印の両対応、選択日は保持）
                val pagerState = rememberPagerState(
                    initialPage = monthToPage(displayMonth),
                    pageCount = { CALENDAR_PAGER_PAGE_COUNT },
                )
                LaunchedEffect(pagerState) {
                    snapshotFlow { pagerState.settledPage }
                        .distinctUntilChanged()
                        .collect { settled ->
                            val settledMonth = pageToMonth(settled)
                            if (displayMonth != settledMonth) {
                                displayMonth = settledMonth
                            }
                        }
                }
                val targetPage = monthToPage(displayMonth)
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
                Row(
                    Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    IconButton(
                        onClick = { displayMonth = visibleMonth.minusMonths(1) },
                        modifier = Modifier.size(36.dp).semantics { contentDescription = "前月" },
                    ) { Text("‹", style = MaterialTheme.typography.titleLarge) }
                    Text(
                        "${visibleMonth.year}年${visibleMonth.monthValue}月",
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.SemiBold,
                    )
                    IconButton(
                        onClick = { displayMonth = visibleMonth.plusMonths(1) },
                        modifier = Modifier.size(36.dp).semantics { contentDescription = "翌月" },
                    ) { Text("›", style = MaterialTheme.typography.titleLarge) }
                }
                // 曜日ヘッダー（日曜始まり）
                val aoi = MaterialTheme.aoiColors
                Row(Modifier.fillMaxWidth()) {
                    "日月火水木金土".forEachIndexed { idx, ch ->
                        Text(
                            ch.toString(),
                            Modifier.weight(1f),
                            textAlign = TextAlign.Center,
                            style = MaterialTheme.typography.labelSmall,
                            color = when (idx) {
                                0 -> aoi.sundayAccent
                                6 -> aoi.saturdayAccent
                                else -> colors.onSurfaceVariant
                            },
                        )
                    }
                }
                // 左右スワイプ対応カレンダーグリッド（左スワイプで翌月・右スワイプで前月）
                HorizontalPager(
                    state = pagerState,
                    verticalAlignment = Alignment.Top,
                    modifier = Modifier.fillMaxWidth().height(216.dp),
                ) { page ->
                    val pageMonth = pageToMonth(page)
                    val firstOfMonth = pageMonth.atDay(1)
                    val gridStart = firstOfMonth.minusDays((firstOfMonth.dayOfWeek.value % 7).toLong())
                    val weeks = (firstOfMonth.dayOfWeek.value % 7 + pageMonth.lengthOfMonth() + 6) / 7
                    Column(Modifier.fillMaxWidth()) {
                        repeat(weeks) { week ->
                            Row(Modifier.fillMaxWidth()) {
                                repeat(7) { col ->
                                    val date = gridStart.plusDays((week * 7 + col).toLong())
                                    val isSelected = date == selectedDate
                                    val isToday = date == today
                                    val inMonth = date.month == pageMonth.month
                                    Box(
                                        Modifier.weight(1f).height(36.dp).padding(1.dp)
                                            .clip(CircleShape)
                                            .background(if (isSelected) colors.primary else Color.Transparent)
                                            .then(
                                                if (isToday && !isSelected) Modifier.border(1.dp, colors.primary, CircleShape)
                                                else Modifier
                                            )
                                            .clickable {
                                                selectedDate = date
                                                if (!inMonth) displayMonth = YearMonth.from(date)
                                            }
                                            .semantics { contentDescription = "${date.year}年${date.monthValue}月${date.dayOfMonth}日" },
                                        contentAlignment = Alignment.Center,
                                    ) {
                                        Text(
                                            date.dayOfMonth.toString(),
                                            fontSize = 12.sp,
                                            maxLines = 1,
                                            softWrap = false,
                                            fontWeight = if (isSelected || isToday) FontWeight.Bold else FontWeight.Normal,
                                            color = when {
                                                isSelected -> colors.onPrimary
                                                !inMonth -> colors.onSurfaceVariant.copy(alpha = 0.4f)
                                                isToday -> colors.primary
                                                else -> colors.onSurface
                                            },
                                        )
                                    }
                                }
                            }
                        }
                    }
                }
                // 時刻ピッカー（終日オフ時）
                if (!localAllDay) {
                    HorizontalDivider()
                    Row(
                        Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        Text("時刻", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
                        Spacer(Modifier.weight(1f))
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            OutlinedIconButton(
                                onClick = { hour = (hour + 23) % 24 },
                                modifier = Modifier.size(30.dp).semantics { contentDescription = "時を減らす" },
                            ) { Text("−", maxLines = 1) }
                            Text(
                                String.format(Locale.ROOT, "%02d", hour),
                                Modifier.widthIn(min = 28.dp),
                                textAlign = TextAlign.Center,
                                style = MaterialTheme.typography.titleSmall,
                                fontWeight = FontWeight.SemiBold,
                                maxLines = 1,
                                softWrap = false,
                            )
                            OutlinedIconButton(
                                onClick = { hour = (hour + 1) % 24 },
                                modifier = Modifier.size(30.dp).semantics { contentDescription = "時を増やす" },
                            ) { Text("+", maxLines = 1) }
                        }
                        Text(":", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            OutlinedIconButton(
                                onClick = { minute = stepMinute(minute, up = false) },
                                modifier = Modifier.size(30.dp).semantics { contentDescription = "分を減らす" },
                            ) { Text("−", maxLines = 1) }
                            Text(
                                String.format(Locale.ROOT, "%02d", minute),
                                Modifier.widthIn(min = 28.dp),
                                textAlign = TextAlign.Center,
                                style = MaterialTheme.typography.titleSmall,
                                fontWeight = FontWeight.SemiBold,
                                maxLines = 1,
                                softWrap = false,
                            )
                            OutlinedIconButton(
                                onClick = { minute = stepMinute(minute, up = true) },
                                modifier = Modifier.size(30.dp).semantics { contentDescription = "分を増やす" },
                            ) { Text("+", maxLines = 1) }
                        }
                    }
                }
                // 繰り返し設定への導線（旧モバイルUI準拠）
                if (onOpenRecurrence != null) {
                    HorizontalDivider()
                    Row(
                        Modifier.fillMaxWidth()
                            .clickable { onOpenRecurrence(currentFormatted(), localAllDay) }
                            .padding(vertical = 8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Text("↻ 繰り返し", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
                        Spacer(Modifier.weight(1f))
                        Text(
                            recurrenceLabel.ifBlank { "なし" },
                            style = MaterialTheme.typography.bodyMedium,
                            color = if (recurrenceLabel.isNotBlank()) colors.primary else colors.onSurfaceVariant,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Text("›", style = MaterialTheme.typography.titleMedium, color = colors.onSurfaceVariant)
                    }
                }
                HorizontalDivider()
                Row(
                    Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    TextButton(
                        onClick = onClear,
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 4.dp),
                    ) { Text("クリア", color = colors.error, maxLines = 1, softWrap = false) }
                    Spacer(Modifier.weight(1f))
                    TextButton(
                        onClick = onDismiss,
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 4.dp),
                    ) { Text("キャンセル", maxLines = 1, softWrap = false) }
                    Button(
                        onClick = { onConfirm(currentFormatted(), localAllDay) },
                        contentPadding = PaddingValues(horizontal = 14.dp, vertical = 6.dp),
                    ) { Text("決定", maxLines = 1, softWrap = false) }
                }
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun TaskRecurrenceDialog(
    initialConfig: TaskRecurrenceConfig,
    busy: Boolean,
    onDismiss: () -> Unit,
    onSave: (TaskRecurrenceConfig?) -> Unit,
) {
    val initialRrule = initialConfig.rrule.takeIf { it.isNotBlank() }
    val parsed = remember(initialRrule) { parseRrule(initialRrule) }
    val unsupported = !initialRrule.isNullOrBlank() && parsed.frequency.isEmpty()
    var freq by remember(initialConfig) { mutableStateOf(if (unsupported) RECURRENCE_KEEP else parsed.frequency) }
    var interval by remember(initialConfig) { mutableIntStateOf(if (unsupported) 1 else parsed.interval) }
    var selectedDays by remember(initialConfig) { mutableStateOf(parsed.weekdays) }
    var skipWeekend by remember(initialConfig) { mutableStateOf(initialConfig.skipWeekend) }
    var skipHoliday by remember(initialConfig) { mutableStateOf(initialConfig.skipHoliday) }
    var skipMode by remember(initialConfig) { mutableStateOf(initialConfig.skipMode) }
    val initialEndMode = when {
        initialConfig.recurForever -> "forever"
        initialConfig.endCount != null -> "count"
        !initialConfig.endDate.isNullOrBlank() -> "date"
        else -> "forever"
    }
    var endMode by remember(initialConfig) { mutableStateOf(initialEndMode) }
    var endCount by remember(initialConfig) { mutableIntStateOf(initialConfig.endCount ?: 10) }
    var endDate by remember(initialConfig) {
        mutableStateOf(initialConfig.endDate ?: LocalDate.now().plusMonths(3).toString())
    }
    var triggerStatus by remember(initialConfig) { mutableStateOf(initialConfig.triggerStatus) }
    var resetStatusTo by remember(initialConfig) { mutableStateOf(initialConfig.resetStatusTo) }
    var createNew by remember(initialConfig) { mutableStateOf(initialConfig.createNew) }
    var showAdvanced by remember(initialConfig) { mutableStateOf(false) }

    val freqOptions = listOf("" to "なし", "DAILY" to "毎日", "WEEKLY" to "毎週", "MONTHLY" to "毎月", "YEARLY" to "毎年") +
        if (unsupported) listOf(RECURRENCE_KEEP to "その他（維持）") else emptyList()
    val unitLabel = when (freq) {
        "DAILY" -> "日ごと"
        "WEEKLY" -> "週ごと"
        "MONTHLY" -> "か月ごと"
        "YEARLY" -> "年ごと"
        else -> ""
    }
    val hasActiveRule = freq.isNotEmpty()
    val canSkipWeekend = freq != "WEEKLY" || selectedDays.isEmpty()
    val endDateValid = endMode != "date" || runCatching { LocalDate.parse(endDate.trim()) }.isSuccess
    val colors = MaterialTheme.colorScheme

    fun buildConfig(): TaskRecurrenceConfig? {
        val nextRrule = buildRrule(freq, interval, selectedDays, initialRrule) ?: return null
        val effectiveSkipWeekend = if (canSkipWeekend) skipWeekend else false
        return TaskRecurrenceConfig(
            rrule = nextRrule,
            skipWeekend = effectiveSkipWeekend,
            skipHoliday = skipHoliday,
            skipMode = skipMode,
            recurForever = endMode == "forever",
            endCount = if (endMode == "count") endCount.coerceAtLeast(1) else null,
            endDate = if (endMode == "date") endDate.trim() else null,
            triggerStatus = triggerStatus,
            resetStatusTo = resetStatusTo,
            createNew = createNew,
            timezone = initialConfig.timezone,
        )
    }

    Dialog(
        onDismissRequest = { if (!busy) onDismiss() },
        properties = DialogProperties(usePlatformDefaultWidth = false),
    ) {
        Surface(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 24.dp),
            shape = MaterialTheme.shapes.extraLarge,
            color = colors.surface,
            tonalElevation = 6.dp,
        ) {
            Column(
                Modifier.fillMaxWidth().padding(18.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Row(
                    Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        "繰り返し設定",
                        Modifier.weight(1f),
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                    )
                    if (!initialRrule.isNullOrBlank()) {
                        TextButton(
                            onClick = { onSave(null) },
                            enabled = !busy,
                            contentPadding = PaddingValues(horizontal = 8.dp, vertical = 4.dp),
                        ) { Text("解除", color = colors.error) }
                    }
                }
                Column(
                    Modifier.fillMaxWidth().weight(1f, fill = false).verticalScroll(rememberScrollState()),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    Text("頻度", style = MaterialTheme.typography.labelLarge, color = colors.onSurfaceVariant)
                    FlowRow(
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                        verticalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        freqOptions.forEach { (key, label) ->
                            FilterChip(
                                selected = freq == key,
                                onClick = { freq = key },
                                enabled = !busy,
                                label = { Text(label) },
                            )
                        }
                    }
                    if (freq in editableFrequencies) {
                        Row(
                            Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            Text("間隔", style = MaterialTheme.typography.bodyMedium)
                            Spacer(Modifier.weight(1f))
                            OutlinedIconButton(
                                onClick = { if (interval > 1) interval-- },
                                enabled = !busy && interval > 1,
                                modifier = Modifier.size(36.dp),
                            ) { Text("−") }
                            Text(
                                interval.toString(),
                                Modifier.widthIn(min = 28.dp),
                                textAlign = TextAlign.Center,
                                style = MaterialTheme.typography.titleMedium,
                            )
                            OutlinedIconButton(
                                onClick = { if (interval < 99) interval++ },
                                enabled = !busy && interval < 99,
                                modifier = Modifier.size(36.dp),
                            ) { Text("+") }
                            Text(unitLabel, style = MaterialTheme.typography.bodyMedium)
                        }
                        if (freq == "WEEKLY") {
                            Text("曜日", style = MaterialTheme.typography.labelLarge, color = colors.onSurfaceVariant)
                            FlowRow(
                                horizontalArrangement = Arrangement.spacedBy(6.dp),
                                verticalArrangement = Arrangement.spacedBy(6.dp),
                            ) {
                                rruleWeekdayOrder.forEach { (code, label) ->
                                    val on = code in selectedDays
                                    FilterChip(
                                        selected = on,
                                        onClick = {
                                            selectedDays = if (on) selectedDays - code else selectedDays + code
                                        },
                                        enabled = !busy,
                                        label = { Text(label) },
                                    )
                                }
                            }
                        }
                    }
                    if (hasActiveRule) {
                        HorizontalDivider()
                        Text("休日調整", style = MaterialTheme.typography.labelLarge, color = colors.onSurfaceVariant)
                        FlowRow(
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                            verticalArrangement = Arrangement.spacedBy(6.dp),
                        ) {
                            if (canSkipWeekend) {
                                FilterChip(
                                    selected = skipWeekend,
                                    onClick = { skipWeekend = !skipWeekend },
                                    enabled = !busy,
                                    label = { Text("土日をスキップ") },
                                )
                            }
                            FilterChip(
                                selected = skipHoliday,
                                onClick = { skipHoliday = !skipHoliday },
                                enabled = !busy,
                                label = { Text("祝日をスキップ") },
                            )
                        }
                        if ((canSkipWeekend && skipWeekend) || skipHoliday) {
                            FlowRow(
                                horizontalArrangement = Arrangement.spacedBy(6.dp),
                                verticalArrangement = Arrangement.spacedBy(6.dp),
                            ) {
                                listOf("shift_forward" to "翌営業日へ移動", "omit" to "その回をスキップ").forEach { (mode, label) ->
                                    FilterChip(
                                        selected = skipMode == mode,
                                        onClick = { skipMode = mode },
                                        enabled = !busy,
                                        label = { Text(label) },
                                    )
                                }
                            }
                        }

                        HorizontalDivider()
                        Text("終了条件", style = MaterialTheme.typography.labelLarge, color = colors.onSurfaceVariant)
                        FlowRow(
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                            verticalArrangement = Arrangement.spacedBy(6.dp),
                        ) {
                            listOf("forever" to "無期限", "count" to "回数指定", "date" to "終了日").forEach { (mode, label) ->
                                FilterChip(
                                    selected = endMode == mode,
                                    onClick = { endMode = mode },
                                    enabled = !busy,
                                    label = { Text(label) },
                                )
                            }
                        }
                        if (endMode == "count") {
                            Row(
                                Modifier.fillMaxWidth(),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                            ) {
                                Text("繰り返し回数", style = MaterialTheme.typography.bodyMedium)
                                Spacer(Modifier.weight(1f))
                                OutlinedIconButton(
                                    onClick = { if (endCount > 1) endCount-- },
                                    enabled = !busy && endCount > 1,
                                    modifier = Modifier.size(36.dp),
                                ) { Text("−") }
                                Text(
                                    "${endCount}回",
                                    Modifier.widthIn(min = 44.dp),
                                    textAlign = TextAlign.Center,
                                    style = MaterialTheme.typography.titleMedium,
                                )
                                OutlinedIconButton(
                                    onClick = { if (endCount < 999) endCount++ },
                                    enabled = !busy && endCount < 999,
                                    modifier = Modifier.size(36.dp),
                                ) { Text("+") }
                            }
                        } else if (endMode == "date") {
                            OutlinedTextField(
                                value = endDate,
                                onValueChange = { endDate = it },
                                modifier = Modifier.fillMaxWidth(),
                                label = { Text("終了日（YYYY-MM-DD）") },
                                singleLine = true,
                                enabled = !busy,
                                isError = !endDateValid,
                            )
                        }

                        HorizontalDivider()
                        Row(
                            Modifier.fillMaxWidth()
                                .clip(MaterialTheme.shapes.small)
                                .clickable(enabled = !busy) { showAdvanced = !showAdvanced }
                                .padding(vertical = 6.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(
                                "詳細設定",
                                Modifier.weight(1f),
                                style = MaterialTheme.typography.labelLarge,
                                color = colors.onSurfaceVariant,
                            )
                            Text(
                                if (showAdvanced) "▴" else "▾",
                                style = MaterialTheme.typography.bodyMedium,
                                color = colors.onSurfaceVariant,
                            )
                        }
                        if (showAdvanced) {
                            FlowRow(
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                                verticalArrangement = Arrangement.spacedBy(8.dp),
                            ) {
                                TaskChoice(
                                    label = "トリガー",
                                    value = triggerStatus,
                                    values = listOf("closed" to "完了", "cancelled" to "キャンセル"),
                                    enabled = !busy,
                                ) { triggerStatus = it }
                                TaskChoice(
                                    label = "リセット先",
                                    value = resetStatusTo,
                                    values = listOf("open" to "オープン", "in_progress" to "進行中", "on_hold" to "保留"),
                                    enabled = !busy,
                                ) { resetStatusTo = it }
                            }
                            Row(
                                Modifier.fillMaxWidth(),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Text(
                                    "新規タスクとして複製",
                                    Modifier.weight(1f),
                                    style = MaterialTheme.typography.bodyMedium,
                                )
                                Switch(
                                    checked = createNew,
                                    onCheckedChange = { createNew = it },
                                    enabled = !busy,
                                )
                            }
                        }
                    }
                }
                HorizontalDivider()
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.End,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    TextButton(onClick = onDismiss, enabled = !busy) { Text("キャンセル") }
                    Spacer(Modifier.width(8.dp))
                    Button(
                        onClick = { onSave(buildConfig()) },
                        enabled = !busy && endDateValid,
                    ) { Text("保存") }
                }
            }
        }
    }
}

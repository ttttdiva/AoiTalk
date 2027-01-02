package com.aoitalk.mobile.docs

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.aoitalk.mobile.*
import com.aoitalk.mobile.chat.PickerSearchField

private val STATUS_OK = Regex("^(稼働確認|稼働中|完了|有効|正常|OK|active|done)$", RegexOption.IGNORE_CASE)
private val STATUS_INFO = Regex("^(予約済|予定|進行中|保留|reserved|planned)$", RegexOption.IGNORE_CASE)
private val STATUS_WARN = Regex("^(要確認|注意|警告|pending|warning)$", RegexOption.IGNORE_CASE)
private val STATUS_DANGER = Regex("^(設定競合候補|競合|エラー|失敗|障害|error|conflict)$", RegexOption.IGNORE_CASE)
private val STATUS_NEUTRAL = Regex("^(解放済|停止|廃止|無効|closed|archived)$", RegexOption.IGNORE_CASE)

private enum class PillTone { Ok, Info, Warn, Danger, Neutral }

internal class RecordPanelState {
    var query by mutableStateOf("")
    var expandedRowIds by mutableStateOf<Set<String>>(emptySet())
    // Benchmark-specific UI state kept here so LazyColumn recycling does not reset it.
    var benchmarkTab by mutableStateOf(BenchmarkViewTab.COMPARE)
    var benchmarkAxis by mutableStateOf(BenchmarkAxis.MODEL)
    var benchmarkMetricKey by mutableStateOf(BENCHMARK_METRICS.first().systemKey)
    var benchmarkSortKey by mutableStateOf(BENCHMARK_METRICS.first().systemKey)
    var benchmarkSortDescending by mutableStateOf(true)
    var selectedScatterRowId by mutableStateOf<String?>(null)
    var readAcrossRun by mutableStateOf<BenchmarkRunMeta?>(null)
    var pendingScrollRowId by mutableStateOf<String?>(null)
    var pendingScrollRequestId by mutableIntStateOf(0)

    fun toggleRowExpanded(rowId: String) {
        expandedRowIds = if (rowId in expandedRowIds) expandedRowIds - rowId else expandedRowIds + rowId
    }

    fun focusRecord(rowId: String) {
        benchmarkTab = BenchmarkViewTab.RECORDS
        expandedRowIds = expandedRowIds + rowId
        pendingScrollRowId = rowId
        pendingScrollRequestId += 1
    }

    fun consumePendingScroll() {
        pendingScrollRowId = null
    }
}

private fun recordStatusTone(text: String): PillTone? {
    val trimmed = text.trim()
    if (trimmed.isEmpty()) return null
    return when {
        STATUS_OK.matches(trimmed) -> PillTone.Ok
        STATUS_INFO.matches(trimmed) -> PillTone.Info
        STATUS_WARN.matches(trimmed) -> PillTone.Warn
        STATUS_DANGER.matches(trimmed) -> PillTone.Danger
        STATUS_NEUTRAL.matches(trimmed) -> PillTone.Neutral
        else -> null
    }
}

private fun columnWidth(column: RecordColumn): Dp = when (column.fieldType) {
    "number" -> 86.dp
    "date" -> 106.dp
    "options" -> 112.dp
    "checkbox" -> 76.dp
    else -> 156.dp
}

@Composable
internal fun RecordStatusPill(text: String) {
    val aoi = MaterialTheme.aoiColors
    val colors = MaterialTheme.colorScheme
    val tone = recordStatusTone(text) ?: return
    val (bg, fg) = when (tone) {
        PillTone.Ok -> aoi.successContainer to aoi.onSuccessContainer
        PillTone.Info -> aoi.infoContainer to aoi.onInfoContainer
        PillTone.Warn -> aoi.warningContainer to aoi.onWarningContainer
        PillTone.Danger -> aoi.dangerContainer to aoi.onDangerContainer
        PillTone.Neutral -> aoi.chipContainer to colors.onSurfaceVariant
    }
    Surface(shape = RoundedCornerShape(999.dp), color = bg) {
        Text(
            text,
            modifier = Modifier.padding(horizontal = 7.dp, vertical = 2.dp),
            style = MaterialTheme.typography.labelSmall,
            fontWeight = FontWeight.SemiBold,
            color = fg,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
internal fun RecordPanelHeader(
    title: String,
    filteredCount: Int,
    totalCount: Int,
    filtering: Boolean,
    loadingMore: Boolean,
    loadedCount: Int,
    totalCandidates: Int,
    modifier: Modifier = Modifier.padding(bottom = 8.dp),
) {
    val colors = MaterialTheme.colorScheme
    val aoi = MaterialTheme.aoiColors
    Row(
        modifier = modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(
            title,
            modifier = Modifier.weight(1f, fill = false),
            style = MaterialTheme.typography.titleSmall,
            fontWeight = FontWeight.SemiBold,
            color = colors.onSurface,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
        Surface(
            shape = RoundedCornerShape(999.dp),
            color = aoi.infoContainer,
        ) {
            val countText = if (filtering) "$filteredCount / ${totalCount}件" else "${totalCount}件"
            Text(
                countText,
                modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp),
                style = MaterialTheme.typography.labelSmall,
                fontWeight = FontWeight.SemiBold,
                color = aoi.onInfoContainer,
            )
        }
        if (loadingMore) {
            Text(
                "更新中 $loadedCount/$totalCandidates",
                style = MaterialTheme.typography.labelSmall,
                color = colors.onSurfaceVariant,
                maxLines = 1,
            )
        }
    }
}

@Composable
internal fun RecordTableLoadingPlaceholder(progress: String? = null) {
    val colors = MaterialTheme.colorScheme
    Surface(
        modifier = Modifier.fillMaxWidth().height(180.dp).padding(bottom = 14.dp),
        shape = RoundedCornerShape(10.dp),
        color = colors.surface,
        border = BorderStroke(1.dp, colors.outlineVariant),
    ) {
        Column(
            modifier = Modifier.fillMaxSize().padding(16.dp),
            verticalArrangement = Arrangement.Center,
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            CircularProgressIndicator(modifier = Modifier.size(24.dp), strokeWidth = 2.5.dp)
            Spacer(Modifier.height(10.dp))
            Text(
                progress?.takeIf { it.isNotBlank() } ?: "レコードを読み込み中…",
                style = MaterialTheme.typography.bodySmall,
                color = colors.onSurfaceVariant,
            )
        }
    }
}

@Composable
internal fun HorizontalMetricBar(
    fraction: Float,
    modifier: Modifier = Modifier,
    height: Dp = 8.dp,
    overflow: Boolean = false,
) {
    val colors = MaterialTheme.colorScheme
    val clamped = if (overflow) 1f else fraction.coerceIn(0f, 1f)
    val cutColor = colors.surface
    Box(
        modifier = modifier
            .fillMaxWidth()
            .height(height)
            .clip(RoundedCornerShape(999.dp))
            .background(colors.surfaceVariant)
            .let { base ->
                if (overflow) base.semantics { contentDescription = "棒の上限を超過" } else base
            },
    ) {
        if (clamped > 0f) {
            Box(
                modifier = Modifier
                    .fillMaxHeight()
                    .fillMaxWidth(clamped.coerceAtLeast(0.02f))
                    .clip(RoundedCornerShape(999.dp))
                    .background(colors.primary),
            )
        }
        if (overflow) {
            Canvas(Modifier.fillMaxSize()) {
                val stroke = (size.height * 0.28f).coerceAtLeast(2.dp.toPx())
                val slant = size.height * 0.65f
                val gap = (size.height * 0.65f).coerceAtLeast(4.dp.toPx())
                val rightX = size.width - (size.height * 0.9f).coerceAtLeast(7.dp.toPx())
                for (x in listOf(rightX - gap, rightX)) {
                    drawLine(
                        color = cutColor,
                        start = Offset(x - slant * 0.5f, size.height + 1f),
                        end = Offset(x + slant * 0.5f, -1f),
                        strokeWidth = stroke,
                    )
                }
            }
        }
    }
}

@Composable
internal fun GenericDashboardChartCard(
    title: String,
    aggregation: String?,
    items: List<GenericChartItem>,
) {
    if (items.isEmpty()) return
    val colors = MaterialTheme.colorScheme
    val maxVal = items.maxOfOrNull { it.value.coerceAtLeast(0.0) } ?: 0.0
    val aggLabel = if (aggregation == "average") "平均" else "合計"
    Surface(
        modifier = Modifier.fillMaxWidth().padding(bottom = 10.dp),
        shape = RoundedCornerShape(10.dp),
        color = colors.surface,
        border = BorderStroke(1.dp, colors.outlineVariant),
    ) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text(
                    "$title（$aggLabel）",
                    style = MaterialTheme.typography.labelLarge,
                    fontWeight = FontWeight.SemiBold,
                    color = colors.onSurface,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                Text(
                    "${items.size}区分",
                    style = MaterialTheme.typography.labelSmall,
                    color = colors.onSurfaceVariant,
                )
            }
            for (item in items) {
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Text(
                            item.label,
                            modifier = Modifier.weight(1f),
                            style = MaterialTheme.typography.bodySmall,
                            color = colors.onSurface,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Text(
                            buildString {
                                append(formatGroupedNumber(item.value))
                                if (item.count > 1) append("（${item.count}件）")
                            },
                            style = MaterialTheme.typography.labelMedium.copy(fontFeatureSettings = "tnum"),
                            fontWeight = FontWeight.SemiBold,
                            color = colors.onSurface,
                            maxLines = 1,
                        )
                    }
                    val ratio = if (maxVal > 0.0 && item.value > 0.0) (item.value / maxVal).toFloat() else 0f
                    HorizontalMetricBar(ratio)
                }
            }
        }
    }
}

internal fun LazyListScope.recordTableItems(
    data: RecordTableData,
    state: RecordPanelState,
    runsByDoc: Map<String, BenchmarkRunMeta>,
    open: (String) -> Unit,
    onOpenReadAcross: (BenchmarkRunMeta) -> Unit,
) {
    if (data.target.appKey == BENCHMARK_APP_KEY) {
        benchmarkDashboardItems(
            data = data,
            state = state,
            runsByDoc = runsByDoc,
            open = open,
            onOpenReadAcross = onOpenReadAcross,
        )
        return
    }

    val tagId = data.target.tag.str("id")
    val config = data.target.tag.optJSONObject("config_json")
    val defaultLayout = config?.str("default_layout")?.trim().orEmpty()
    val amountKey = config?.str("amount_field_key")?.trim().orEmpty().ifEmpty { null }
    val categoryKey = config?.str("category_field_key")?.trim().orEmpty().ifEmpty { null }
    val aggregation = config?.str("dashboard_aggregation")?.trim().orEmpty().ifEmpty { null }

    val q = state.query.trim()
    val filtered = filterRecordRows(data.rows, data.columns, q)

    val chartItems = if (amountKey != null && categoryKey != null) {
        aggregateRecordChart(filtered, data.columns, categoryKey, amountKey, aggregation)
    } else {
        emptyList()
    }
    val amountColumn = amountKey?.let { columnBySystemKey(data.columns, it) }

    item(key = "record-header:$tagId") {
        Column(Modifier.fillMaxWidth().padding(bottom = 10.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            RecordPanelHeader(
                title = data.target.tag.str("name"),
                filteredCount = filtered.size,
                totalCount = data.rows.size,
                filtering = q.isNotEmpty(),
                loadingMore = data.loadingMore,
                loadedCount = data.loadedCount,
                totalCandidates = data.totalCount,
            )
            PickerSearchField(
                value = state.query,
                onValueChange = { state.query = it },
                placeholder = "キーワードで絞り込み…",
                modifier = Modifier.fillMaxWidth(),
            )
        }
    }

    if (chartItems.isNotEmpty() && amountColumn != null) {
        item(key = "record-chart:$tagId") {
            GenericDashboardChartCard(
                title = amountColumn.name,
                aggregation = aggregation,
                items = chartItems,
            )
        }
    }

    if (defaultLayout == "dashboard") {
        val pinnedIds = data.target.tag.strings("pinned_field_ids").toSet()
        val summaryColumns = buildList {
            for (col in data.columns) {
                if (col.id in pinnedIds || col.systemKey == amountKey || col.systemKey == categoryKey) {
                    add(col)
                }
            }
            if (isEmpty()) addAll(data.columns.take(4))
        }.distinctBy { it.id }.take(4)

        if (filtered.isEmpty()) {
            item(key = "record-empty:$tagId") {
                Surface(
                    modifier = Modifier.fillMaxWidth().padding(bottom = 14.dp),
                    shape = RoundedCornerShape(10.dp),
                    color = MaterialTheme.colorScheme.surface,
                    border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
                ) {
                    Text(
                        "条件に一致するレコードはありません。",
                        modifier = Modifier.padding(14.dp),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        } else {
            items(filtered, key = { "record-card:${it.node.id}" }) { row ->
                GenericDashboardRecordCard(
                    row = row,
                    showTitle = data.target.showTitle,
                    summaryColumns = summaryColumns,
                    allColumns = data.columns,
                    expanded = row.node.id in state.expandedRowIds,
                    onToggle = { state.toggleRowExpanded(row.node.id) },
                    onOpen = { open(row.node.id) },
                )
            }
        }
    } else {
        item(key = "record-table:$tagId") {
            GenericRecordTableSurface(
                columns = data.columns,
                rows = filtered,
                showTitleCol = data.target.showTitle,
                open = open,
            )
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun GenericDashboardRecordCard(
    row: RecordRow,
    showTitle: Boolean,
    summaryColumns: List<RecordColumn>,
    allColumns: List<RecordColumn>,
    expanded: Boolean,
    onToggle: () -> Unit,
    onOpen: () -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    val leadText = if (showTitle) {
        row.node.label()
    } else {
        allColumns.firstOrNull()?.let { row.cells[it.id].orEmpty() }.orEmpty().ifEmpty { row.node.label() }
    }
    Surface(
        modifier = Modifier
            .fillMaxWidth()
            .padding(bottom = 8.dp),
        shape = RoundedCornerShape(10.dp),
        color = colors.surface,
        border = BorderStroke(1.dp, colors.outlineVariant),
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .clickable(role = Role.Button, onClick = onToggle)
                .padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(
                    leadText,
                    modifier = Modifier.weight(1f),
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.SemiBold,
                    color = colors.onSurface,
                    maxLines = if (expanded) 4 else 2,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    if (expanded) "閉じる ▴" else "詳細 ▾",
                    style = MaterialTheme.typography.labelSmall,
                    color = colors.primary,
                )
            }

            if (summaryColumns.isNotEmpty()) {
                FlowRow(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    for (col in summaryColumns) {
                        val cell = row.cells[col.id].orEmpty()
                        val tone = if (col.fieldType == "options") recordStatusTone(cell) else null
                        Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                            Text(
                                col.name,
                                style = MaterialTheme.typography.labelSmall,
                                color = colors.onSurfaceVariant,
                            )
                            if (tone != null) {
                                RecordStatusPill(cell)
                            } else {
                                Text(
                                    cell.ifEmpty { "—" },
                                    style = MaterialTheme.typography.bodySmall.copy(
                                        fontFeatureSettings = if (col.fieldType == "number") "tnum" else null,
                                    ),
                                    fontWeight = if (col.fieldType == "number") FontWeight.SemiBold else FontWeight.Normal,
                                    color = colors.onSurface,
                                )
                            }
                        }
                    }
                }
            }

            if (expanded) {
                val detailColumns = remember(allColumns, summaryColumns) {
                    remainingRecordDetailColumns(allColumns, summaryColumns)
                }
                HorizontalDivider(color = colors.outlineVariant.copy(alpha = 0.7f))
                if (detailColumns.isNotEmpty()) {
                    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        for (col in detailColumns) {
                            val cell = row.cells[col.id].orEmpty()
                            val tone = if (col.fieldType == "options") recordStatusTone(cell) else null
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                            ) {
                                Text(
                                    col.name,
                                    modifier = Modifier.weight(0.42f),
                                    style = MaterialTheme.typography.labelSmall,
                                    color = colors.onSurfaceVariant,
                                )
                                Box(modifier = Modifier.weight(0.58f), contentAlignment = Alignment.CenterEnd) {
                                    if (tone != null) {
                                        RecordStatusPill(cell)
                                    } else {
                                        Text(
                                            cell.ifEmpty { "—" },
                                            style = MaterialTheme.typography.bodySmall.copy(
                                                fontFeatureSettings = if (col.fieldType == "number") "tnum" else null,
                                            ),
                                            fontWeight = if (col.fieldType == "number") FontWeight.SemiBold else FontWeight.Normal,
                                            color = colors.onSurface,
                                            textAlign = TextAlign.End,
                                        )
                                    }
                                }
                            }
                        }
                    }
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.End,
                ) {
                    OutlinedButton(onClick = onOpen, modifier = Modifier.heightIn(min = 40.dp)) {
                        Text("記録を開く")
                    }
                }
            }
        }
    }
}

@Composable
private fun GenericRecordTableSurface(
    columns: List<RecordColumn>,
    rows: List<RecordRow>,
    showTitleCol: Boolean,
    open: (String) -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    val aoi = MaterialTheme.aoiColors
    val totalTableWidth = remember(columns, showTitleCol) {
        var width = 8.dp
        if (showTitleCol) width += 180.dp
        for (col in columns) width += columnWidth(col)
        if (!showTitleCol) width += 56.dp
        width
    }

    Surface(
        modifier = Modifier.fillMaxWidth().padding(bottom = 14.dp),
        shape = RoundedCornerShape(10.dp),
        color = colors.surface,
        border = BorderStroke(1.dp, colors.outlineVariant),
    ) {
        Box(Modifier.fillMaxWidth().padding(10.dp).horizontalScroll(rememberScrollState())) {
            Column(Modifier.width(totalTableWidth)) {
                Row(
                    Modifier
                        .fillMaxWidth()
                        .background(aoi.toolbarSurface, RoundedCornerShape(topStart = 6.dp, topEnd = 6.dp))
                        .padding(vertical = 8.dp, horizontal = 4.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    if (showTitleCol) {
                        Text(
                            "レコード",
                            modifier = Modifier.width(180.dp).padding(horizontal = 6.dp),
                            style = MaterialTheme.typography.labelMedium,
                            fontWeight = FontWeight.SemiBold,
                            color = colors.onSurface,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                    for (col in columns) {
                        Text(
                            col.name,
                            modifier = Modifier.width(columnWidth(col)).padding(horizontal = 6.dp),
                            style = MaterialTheme.typography.labelMedium,
                            fontWeight = FontWeight.SemiBold,
                            color = colors.onSurface,
                            textAlign = if (col.fieldType == "number") TextAlign.End else TextAlign.Start,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                    if (!showTitleCol) {
                        Text(
                            "詳細",
                            modifier = Modifier.width(56.dp).padding(horizontal = 6.dp),
                            style = MaterialTheme.typography.labelMedium,
                            fontWeight = FontWeight.SemiBold,
                            color = colors.onSurfaceVariant,
                            textAlign = TextAlign.End,
                        )
                    }
                }
                HorizontalDivider(color = colors.outlineVariant)

                if (rows.isEmpty()) {
                    Text(
                        "条件に一致するレコードはありません。",
                        modifier = Modifier.padding(10.dp),
                        style = MaterialTheme.typography.bodySmall,
                        color = colors.onSurfaceVariant,
                    )
                } else {
                    for (row in rows) {
                        Row(
                            Modifier
                                .fillMaxWidth()
                                .heightIn(min = 48.dp)
                                .clickable(role = Role.Button) { open(row.node.id) }
                                .padding(vertical = 8.dp, horizontal = 4.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            if (showTitleCol) {
                                Text(
                                    row.node.label(),
                                    modifier = Modifier.width(180.dp).padding(horizontal = 6.dp),
                                    style = MaterialTheme.typography.bodySmall,
                                    color = colors.primary,
                                    fontWeight = FontWeight.Medium,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis,
                                )
                            }
                            columns.forEachIndexed { colIndex, col ->
                                val cell = row.cells[col.id].orEmpty()
                                val tone = if (col.fieldType == "options") recordStatusTone(cell) else null
                                val boxMod = Modifier.width(columnWidth(col)).padding(horizontal = 6.dp)
                                if (tone != null) {
                                    Box(boxMod) { RecordStatusPill(cell) }
                                } else {
                                    Text(
                                        cell,
                                        modifier = boxMod,
                                        style = MaterialTheme.typography.bodySmall.copy(
                                            fontFeatureSettings = if (col.fieldType == "number") "tnum" else null,
                                        ),
                                        color = if (!showTitleCol && colIndex == 0 && cell.isNotEmpty()) colors.primary else colors.onSurface,
                                        fontWeight = if (col.fieldType == "number") FontWeight.SemiBold else FontWeight.Normal,
                                        textAlign = if (col.fieldType == "number") TextAlign.End else TextAlign.Start,
                                        maxLines = 2,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                }
                            }
                            if (!showTitleCol) {
                                Text(
                                    "開く",
                                    modifier = Modifier.width(56.dp).padding(horizontal = 6.dp),
                                    style = MaterialTheme.typography.labelSmall,
                                    color = colors.primary,
                                    textAlign = TextAlign.End,
                                )
                            }
                        }
                        HorizontalDivider(color = colors.outlineVariant.copy(alpha = 0.6f))
                    }
                }
            }
        }
    }
}

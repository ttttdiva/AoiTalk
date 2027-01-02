package com.aoitalk.mobile.docs

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.Layout
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import com.aoitalk.mobile.*
import com.aoitalk.mobile.chat.PickerSearchField
import kotlinx.coroutines.CancellationException
import kotlin.math.hypot
import kotlin.math.roundToInt

internal enum class BenchmarkViewTab(val label: String) {
    COMPARE("比較"),
    RECORDS("記録"),
}

private val PRIMARY_METRICS: List<BenchmarkMetricSpec> = BENCHMARK_METRICS.filter { it.primary }
private val SECONDARY_METRICS: List<BenchmarkMetricSpec> = BENCHMARK_METRICS.filterNot { it.primary }

internal fun LazyListScope.benchmarkDashboardItems(
    data: RecordTableData,
    state: RecordPanelState,
    runsByDoc: Map<String, BenchmarkRunMeta>,
    open: (String) -> Unit,
    onOpenReadAcross: (BenchmarkRunMeta) -> Unit,
) {
    val q = state.query.trim()
    val filteredRows = filterRecordRows(data.rows, data.columns, q)
    val selectedMetric = BENCHMARK_METRICS.firstOrNull { it.systemKey == state.benchmarkMetricKey }
        ?: BENCHMARK_METRICS.first()

    item(key = "bench-header") {
        Column(
            modifier = Modifier.fillMaxWidth().padding(bottom = 2.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            PickerSearchField(
                value = state.query,
                onValueChange = { state.query = it },
                placeholder = "モデル・キャラ・試験で絞り込み…",
                modifier = Modifier.fillMaxWidth(),
            )
            SingleChoiceSegmentedButtonRow(modifier = Modifier.fillMaxWidth()) {
                BenchmarkViewTab.entries.forEachIndexed { idx, tab ->
                    val label = if (tab == BenchmarkViewTab.RECORDS) {
                        benchmarkRecordsTabLabel(filteredRows.size, data.rows.size, q.isNotEmpty())
                    } else {
                        tab.label
                    }
                    SegmentedButton(
                        selected = state.benchmarkTab == tab,
                        onClick = { state.benchmarkTab = tab },
                        shape = SegmentedButtonDefaults.itemShape(idx, BenchmarkViewTab.entries.size),
                    ) {
                        Text(label, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    }
                }
            }
            Box(modifier = Modifier.fillMaxWidth().height(2.dp)) {
                if (data.loadingMore) {
                    val progressText = if (data.loadedCount > 0 && data.totalCount > 0) {
                        "更新中 ${data.loadedCount}/${data.totalCount}"
                    } else {
                        "更新中"
                    }
                    val progressMod = Modifier
                        .fillMaxSize()
                        .semantics { contentDescription = progressText }
                    if (data.totalCount > 0 && data.loadedCount > 0) {
                        LinearProgressIndicator(
                            progress = { (data.loadedCount.toFloat() / data.totalCount.toFloat()).coerceIn(0f, 1f) },
                            modifier = progressMod,
                        )
                    } else {
                        LinearProgressIndicator(modifier = progressMod)
                    }
                }
            }
        }
    }

    if (filteredRows.isEmpty()) {
        item(key = "bench-empty") {
            Surface(
                modifier = Modifier.fillMaxWidth().padding(bottom = 14.dp),
                shape = RoundedCornerShape(10.dp),
                color = MaterialTheme.colorScheme.surface,
                border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
            ) {
                Text(
                    "条件に一致する計測レコードはありません。",
                    modifier = Modifier.padding(14.dp),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
        return
    }

    when (state.benchmarkTab) {
        BenchmarkViewTab.COMPARE -> {
            val summary = aggregateBenchmarkMetric(
                rows = filteredRows,
                columns = data.columns,
                metric = selectedMetric,
                axis = state.benchmarkAxis,
            )
            val scatterPoints = buildSpeedContinueScatter(filteredRows, data.columns)
            val judgedRuns = filteredRows.mapNotNull { row ->
                val meta = runsByDoc[row.node.id]?.takeIf { it.labels.isNotEmpty() } ?: return@mapNotNull null
                row to meta
            }

            item(key = "bench-compare-controls") {
                BenchmarkCompareControls(
                    selectedAxis = state.benchmarkAxis,
                    selectedMetric = selectedMetric,
                    onSelectAxis = { state.benchmarkAxis = it },
                    onSelectMetric = { spec ->
                        state.benchmarkMetricKey = spec.systemKey
                        state.benchmarkSortKey = spec.systemKey
                        state.benchmarkSortDescending = true
                    },
                )
            }

            item(key = "bench-compare-bars") {
                BenchmarkComparisonCard(
                    summary = summary,
                    onSelectGroup = { groupKey ->
                        // Narrow down to the tapped group in Records view when applicable.
                        if (groupKey != "未記録" && groupKey != "不明") {
                            state.query = groupKey
                        }
                        state.benchmarkSortKey = selectedMetric.systemKey
                        state.benchmarkSortDescending = true
                        state.benchmarkTab = BenchmarkViewTab.RECORDS
                    },
                )
            }

            if (scatterPoints.isNotEmpty()) {
                item(key = "bench-scatter") {
                    BenchmarkScatterCard(
                        points = scatterPoints,
                        selectedRowId = state.selectedScatterRowId,
                        onSelectPoint = { state.selectedScatterRowId = it },
                        onOpenRecordCard = { rowId -> state.focusRecord(rowId) },
                    )
                }
            }

            if (judgedRuns.isNotEmpty()) {
                item(key = "bench-break-turns") {
                    BenchmarkFirstBreakCard(
                        judgedRuns = judgedRuns,
                        columns = data.columns,
                        onSelectRow = { rowId -> state.focusRecord(rowId) },
                    )
                }
            }
        }

        BenchmarkViewTab.RECORDS -> {
            val sortedRows = sortBenchmarkRows(
                rows = filteredRows,
                columns = data.columns,
                metricKey = state.benchmarkSortKey,
                descending = state.benchmarkSortDescending,
            )

            item(key = "bench-records-sort") {
                BenchmarkSortBar(
                    sortKey = state.benchmarkSortKey,
                    descending = state.benchmarkSortDescending,
                    onSelectSort = { key ->
                        if (state.benchmarkSortKey == key) {
                            state.benchmarkSortDescending = !state.benchmarkSortDescending
                        } else {
                            state.benchmarkSortKey = key
                            state.benchmarkSortDescending = true
                        }
                    },
                )
            }

            items(sortedRows, key = { "bench-card:${it.node.id}" }) { row ->
                val expanded = row.node.id in state.expandedRowIds
                val ranks = if (expanded) computeRowRanks(row, data.rows, data.columns) else emptyList()
                BenchmarkRecordCard(
                    row = row,
                    columns = data.columns,
                    runMeta = runsByDoc[row.node.id],
                    expanded = expanded,
                    ranks = ranks,
                    onToggle = { state.toggleRowExpanded(row.node.id) },
                    onOpen = { open(row.node.id) },
                    onOpenReadAcross = onOpenReadAcross,
                )
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun BenchmarkCompareControls(
    selectedAxis: BenchmarkAxis,
    selectedMetric: BenchmarkMetricSpec,
    onSelectAxis: (BenchmarkAxis) -> Unit,
    onSelectMetric: (BenchmarkMetricSpec) -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    val aoi = MaterialTheme.aoiColors
    var axisMenuOpen by remember { mutableStateOf(false) }
    var moreMenuOpen by remember { mutableStateOf(false) }
    val selectedIsSecondary = SECONDARY_METRICS.any { it.systemKey == selectedMetric.systemKey }

    CompositionLocalProvider(LocalMinimumInteractiveComponentSize provides 40.dp) {
        FlowRow(
            modifier = Modifier.fillMaxWidth().padding(bottom = 2.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            verticalArrangement = Arrangement.spacedBy(0.dp),
        ) {
        Box {
            FilterChip(
                selected = false,
                onClick = { axisMenuOpen = true },
                label = {
                    Text(
                        "${selectedAxis.groupLabel} ▾",
                        style = MaterialTheme.typography.labelMedium,
                    )
                },
                colors = FilterChipDefaults.filterChipColors(
                    containerColor = aoi.chipContainer,
                    labelColor = colors.onSurface,
                ),
            )
            DropdownMenu(expanded = axisMenuOpen, onDismissRequest = { axisMenuOpen = false }) {
                for (axis in BenchmarkAxis.entries) {
                    val active = axis == selectedAxis
                    DropdownMenuItem(
                        text = {
                            Text(
                                if (active) "✓ ${axis.groupLabel}" else axis.groupLabel,
                                fontWeight = if (active) FontWeight.SemiBold else FontWeight.Normal,
                            )
                        },
                        onClick = {
                            axisMenuOpen = false
                            onSelectAxis(axis)
                        },
                    )
                }
            }
        }

        for (metric in PRIMARY_METRICS) {
            val active = metric.systemKey == selectedMetric.systemKey
            FilterChip(
                selected = active,
                onClick = { onSelectMetric(metric) },
                label = { Text(metric.label, style = MaterialTheme.typography.labelMedium) },
                colors = FilterChipDefaults.filterChipColors(
                    selectedContainerColor = aoi.chipSelectedContainer,
                    selectedLabelColor = aoi.onChipSelectedContainer,
                    containerColor = colors.surface,
                    labelColor = colors.onSurface,
                ),
            )
        }

        Box {
            FilterChip(
                selected = selectedIsSecondary,
                onClick = { moreMenuOpen = true },
                label = {
                    Text(
                        if (selectedIsSecondary) "${selectedMetric.label} ▾" else "その他 ▾",
                        style = MaterialTheme.typography.labelMedium,
                    )
                },
                colors = FilterChipDefaults.filterChipColors(
                    selectedContainerColor = aoi.chipSelectedContainer,
                    selectedLabelColor = aoi.onChipSelectedContainer,
                    containerColor = colors.surface,
                    labelColor = colors.onSurfaceVariant,
                ),
            )
            DropdownMenu(expanded = moreMenuOpen, onDismissRequest = { moreMenuOpen = false }) {
                for (metric in SECONDARY_METRICS) {
                    DropdownMenuItem(
                        text = {
                            val dir = if (metric.higherIsBetter) "大きいほど良い" else "小さいほど良い"
                            Text("${metric.label}（$dir）")
                        },
                        onClick = {
                            moreMenuOpen = false
                            onSelectMetric(metric)
                        },
                    )
                }
            }
        }
        }
    }
}

@Composable
private fun WrappedModelNameText(
    name: String,
    style: androidx.compose.ui.text.TextStyle,
    color: Color,
    modifier: Modifier = Modifier,
) {
    val textMeasurer = rememberTextMeasurer()
    BoxWithConstraints(modifier = modifier) {
        val maxWidthPx = constraints.maxWidth
        val wrapIndex = remember(name, style, maxWidthPx) {
            if (maxWidthPx <= 0 || maxWidthPx == Constraints.Infinity) {
                null
            } else {
                chooseModelNameWrapIndex(name) { segment ->
                    textMeasurer.measure(
                        text = segment,
                        style = style,
                        maxLines = 1,
                        softWrap = false,
                    ).size.width <= maxWidthPx
                }
            }
        }
        if (wrapIndex == null) {
            Text(
                text = name,
                style = style,
                color = color,
            )
        } else {
            val line1 = name.substring(0, wrapIndex)
            val line2 = name.substring(wrapIndex)
            Column(modifier = Modifier.semantics(mergeDescendants = true) { contentDescription = name }) {
                Text(
                    text = line1,
                    style = style,
                    color = color,
                    maxLines = 1,
                    overflow = TextOverflow.Clip,
                )
                Text(
                    text = line2,
                    style = style,
                    color = color,
                )
            }
        }
    }
}

@Composable
private fun BenchmarkComparisonCard(
    summary: BenchmarkChartSummary,
    onSelectGroup: (String) -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    val directionLabel = if (summary.metric.higherIsBetter) "大きいほど良い" else "小さいほど良い"
    val measuredGroups = summary.groups.filter { it.value != null }
    val unmeasuredGroups = summary.groups.filter { it.value == null }
    val unmeasuredRowCount = unmeasuredGroups.sumOf { it.rowCount }
    val barScale = summary.barScale
    val rankColumnWidth = when {
        measuredGroups.size >= 100 -> 28.dp
        measuredGroups.size >= 10 -> 22.dp
        else -> 18.dp
    }
    val nameStyle = MaterialTheme.typography.bodySmall.copy(fontWeight = FontWeight.Medium)

    Surface(
        modifier = Modifier.fillMaxWidth().padding(bottom = 12.dp),
        shape = RoundedCornerShape(10.dp),
        color = colors.surface,
        border = BorderStroke(1.dp, colors.outlineVariant),
    ) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Column(verticalArrangement = Arrangement.spacedBy(1.dp)) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Text(
                        "${summary.axis.groupLabel} ${summary.metric.label}",
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.SemiBold,
                        color = colors.onSurface,
                        modifier = Modifier.weight(1f),
                    )
                    Text(
                        directionLabel,
                        style = MaterialTheme.typography.labelSmall,
                        color = colors.primary,
                        fontWeight = FontWeight.Medium,
                    )
                }
                Text(
                    benchmarkComparisonSubtitle(summary.recordedRowCount, summary.totalRowCount),
                    style = MaterialTheme.typography.labelSmall,
                    color = colors.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }

            if (measuredGroups.isEmpty()) {
                Text(
                    "この指標の計測値があるレコードはありません。",
                    style = MaterialTheme.typography.bodySmall,
                    color = colors.onSurfaceVariant,
                )
            } else {
                measuredGroups.forEachIndexed { idx, group ->
                    val value = group.value ?: return@forEachIndexed
                    val ratio = barScale.fraction(value)
                    val overflow = barScale.isOverflow(value)
                    val sampleLabel = benchmarkBarSampleLabel(group.sampleCount)
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .heightIn(min = 48.dp)
                            .clip(RoundedCornerShape(8.dp))
                            .clickable(role = Role.Button) { onSelectGroup(group.key) }
                            .padding(vertical = 4.dp, horizontal = 2.dp),
                        verticalArrangement = Arrangement.spacedBy(4.dp, Alignment.CenterVertically),
                    ) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.Top,
                            horizontalArrangement = Arrangement.spacedBy(4.dp),
                        ) {
                            Text(
                                "${idx + 1}.",
                                modifier = Modifier.widthIn(min = rankColumnWidth),
                                style = MaterialTheme.typography.bodySmall.copy(fontFeatureSettings = "tnum"),
                                color = colors.onSurfaceVariant,
                                textAlign = TextAlign.End,
                                maxLines = 1,
                                softWrap = false,
                            )
                            WrappedModelNameText(
                                name = group.key,
                                style = nameStyle,
                                color = colors.onSurface,
                                modifier = Modifier.weight(1f),
                            )
                            Row(
                                modifier = Modifier.padding(start = 2.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(4.dp),
                            ) {
                                if (sampleLabel != null) {
                                    Text(
                                        sampleLabel,
                                        style = MaterialTheme.typography.labelSmall.copy(fontFeatureSettings = "tnum"),
                                        color = colors.onSurfaceVariant,
                                        maxLines = 1,
                                        softWrap = false,
                                    )
                                }
                                Text(
                                    formatMetricValue(value, summary.metric.unit),
                                    style = MaterialTheme.typography.labelMedium.copy(fontFeatureSettings = "tnum"),
                                    fontWeight = FontWeight.SemiBold,
                                    color = colors.onSurface,
                                    maxLines = 1,
                                    softWrap = false,
                                )
                            }
                        }
                        HorizontalMetricBar(
                            fraction = ratio,
                            overflow = overflow,
                            modifier = Modifier.fillMaxWidth(),
                            height = 8.dp,
                        )
                    }
                    if (idx < measuredGroups.lastIndex) {
                        HorizontalDivider(color = colors.outlineVariant.copy(alpha = 0.45f))
                    }
                }
            }

            if (barScale.isCapped || unmeasuredGroups.isNotEmpty()) {
                HorizontalDivider(color = colors.outlineVariant.copy(alpha = 0.7f))
                if (barScale.isCapped) {
                    Text(
                        "棒は${formatMetricValue(barScale.capValue, summary.metric.unit)}まで。印は、それより大きい値",
                        style = MaterialTheme.typography.labelSmall,
                        color = colors.onSurfaceVariant,
                    )
                }
                if (unmeasuredGroups.isNotEmpty()) {
                    Text(
                        "未計測: ${unmeasuredGroups.size}${summary.axis.label}（${unmeasuredRowCount}件）— 0には含めず除外",
                        style = MaterialTheme.typography.labelSmall,
                        color = colors.onSurfaceVariant,
                    )
                }
            }
        }
    }
}

private fun scatterPlotOffset(
    point: ScatterPoint,
    xAxis: ScatterLogAxis,
    yAxis: ScatterYAxis,
    widthPx: Float,
    heightPx: Float,
    padXPx: Float,
    padYPx: Float,
): Offset {
    val plotW = (widthPx - padXPx * 2f).coerceAtLeast(1f)
    val plotH = (heightPx - padYPx * 2f).coerceAtLeast(1f)
    val px = padXPx + xAxis.fraction(point.tokensPerSecond) * plotW
    val py = padYPx + (1f - yAxis.fraction(point.continueRate)) * plotH
    return Offset(px, py)
}

@Composable
private fun ScatterXAxisTicksRow(
    xAxis: ScatterLogAxis,
    padX: androidx.compose.ui.unit.Dp,
    modifier: Modifier = Modifier,
) {
    val colors = MaterialTheme.colorScheme
    val ticks = xAxis.ticks
    if (ticks.isEmpty()) return

    Layout(
        modifier = modifier,
        content = {
            for (tick in ticks) {
                Text(
                    formatGroupedNumber(tick),
                    style = MaterialTheme.typography.labelSmall.copy(fontFeatureSettings = "tnum"),
                    color = colors.onSurfaceVariant,
                    maxLines = 1,
                    softWrap = false,
                )
            }
        },
    ) { measurables, constraints ->
        val loose = constraints.copy(minWidth = 0, minHeight = 0)
        val placeables = measurables.map { it.measure(loose) }
        val width = constraints.maxWidth
        val height = placeables.maxOfOrNull { it.height } ?: 0
        val padPx = padX.toPx()
        val plotW = (width - padPx * 2f).coerceAtLeast(1f)
        val gapPx = 6.dp.roundToPx()

        layout(width, height) {
            if (placeables.size == 1) {
                placeables[0].placeRelative(0, 0)
                return@layout
            }
            val first = placeables.first()
            val last = placeables.last()
            val firstX = 0
            val lastX = (width - last.width).coerceAtLeast(firstX)
            first.placeRelative(firstX, 0)
            var leftBound = firstX + first.width
            val canPlaceLast = lastX >= leftBound + gapPx
            if (canPlaceLast) {
                last.placeRelative(lastX, 0)
            }
            val rightBound = if (canPlaceLast) lastX else width

            for (i in 1 until placeables.lastIndex) {
                val p = placeables[i]
                val centerX = padPx + xAxis.fraction(ticks[i]) * plotW
                val x = (centerX - p.width / 2f).roundToInt()
                if (x >= leftBound + gapPx && x + p.width <= rightBound - gapPx) {
                    p.placeRelative(x, 0)
                    leftBound = x + p.width
                }
            }
        }
    }
}

@Composable
private fun BenchmarkScatterCard(
    points: List<ScatterPoint>,
    selectedRowId: String?,
    onSelectPoint: (String?) -> Unit,
    onOpenRecordCard: (String) -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    val plotData = remember(points) { prepareScatterPlotData(points) }
    val plottedPoints = plotData.points
    val xAxis = plotData.xAxis
    val yAxis = plotData.yAxis
    val selected = remember(plottedPoints, selectedRowId) {
        plottedPoints.firstOrNull { it.row.node.id == selectedRowId }
    }
    var canvasSize by remember { mutableStateOf(IntSize.Zero) }
    val plotPadX = 10.dp
    val plotPadY = 10.dp
    val yAxisWidth = 44.dp

    Surface(
        modifier = Modifier.fillMaxWidth().padding(bottom = 12.dp),
        shape = RoundedCornerShape(10.dp),
        color = colors.surface,
        border = BorderStroke(1.dp, colors.outlineVariant),
    ) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text(
                    "生成速度 × 継続率",
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.SemiBold,
                    color = colors.onSurface,
                )
                Text(
                    "${plottedPoints.size}件（点をタップで選択）",
                    style = MaterialTheme.typography.labelSmall,
                    color = colors.onSurfaceVariant,
                )
            }

            if (plottedPoints.isEmpty()) {
                Text(
                    "生成速度が0より大きい記録がありません。",
                    style = MaterialTheme.typography.bodySmall,
                    color = colors.onSurfaceVariant,
                )
            } else {
                val gridColor = colors.outlineVariant.copy(alpha = 0.55f)
                val pointColor = colors.primary
                val selectedRing = colors.onSurface
                val surfaceColor = colors.surface

                Column(
                    modifier = Modifier.fillMaxWidth(),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth().height(168.dp),
                        horizontalArrangement = Arrangement.spacedBy(4.dp),
                    ) {
                        Column(
                            modifier = Modifier
                                .width(yAxisWidth)
                                .fillMaxHeight()
                                .padding(vertical = 2.dp),
                            verticalArrangement = Arrangement.SpaceBetween,
                            horizontalAlignment = Alignment.End,
                        ) {
                            Text(
                                "${yAxis.maxPercent.roundToInt()}%",
                                style = MaterialTheme.typography.labelSmall.copy(fontFeatureSettings = "tnum"),
                                color = colors.onSurfaceVariant,
                                maxLines = 1,
                                softWrap = false,
                            )
                            Text(
                                "${yAxis.minPercent.roundToInt()}%",
                                style = MaterialTheme.typography.labelSmall.copy(fontFeatureSettings = "tnum"),
                                color = colors.onSurfaceVariant,
                                maxLines = 1,
                                softWrap = false,
                            )
                        }

                        Box(
                            modifier = Modifier
                                .weight(1f)
                                .fillMaxHeight()
                                .clip(RoundedCornerShape(8.dp))
                                .background(colors.surfaceContainerLow)
                                .onSizeChanged { canvasSize = it }
                                .pointerInput(plottedPoints, xAxis, yAxis, canvasSize) {
                                    detectTapGestures { tapOffset ->
                                        val w = canvasSize.width.toFloat()
                                        val h = canvasSize.height.toFloat()
                                        if (w <= 0f || h <= 0f) return@detectTapGestures
                                        val padX = plotPadX.toPx()
                                        val padY = plotPadY.toPx()
                                        val hitRadius = 28.dp.toPx()
                                        var best: ScatterPoint? = null
                                        var bestDist = Float.MAX_VALUE
                                        for (p in plottedPoints) {
                                            val pos = scatterPlotOffset(p, xAxis, yAxis, w, h, padX, padY)
                                            val dist = hypot(tapOffset.x - pos.x, tapOffset.y - pos.y)
                                            if (dist < bestDist) {
                                                bestDist = dist
                                                best = p
                                            }
                                        }
                                        if (best != null && bestDist <= hitRadius) {
                                            onSelectPoint(best.row.node.id)
                                        }
                                    }
                                }
                                .semantics { contentDescription = "生成速度と継続率の散布図" },
                        ) {
                            Canvas(Modifier.fillMaxSize()) {
                                val padX = plotPadX.toPx()
                                val padY = plotPadY.toPx()
                                val plotW = (size.width - padX * 2f).coerceAtLeast(1f)
                                val plotH = (size.height - padY * 2f).coerceAtLeast(1f)
                                val gridStroke = 1.dp.toPx()
                                val ringStroke = 2.dp.toPx()
                                val selectedRingRadius = 9.dp.toPx()
                                val selectedHaloRadius = 7.dp.toPx()
                                val selectedDotRadius = 5.5.dp.toPx()
                                val haloRadius = 6.dp.toPx()
                                val dotRadius = 4.5.dp.toPx()
                                // Horizontal grid at bottom, middle, top of Y range
                                for (step in listOf(0f, 0.5f, 1f)) {
                                    val y = padY + step * plotH
                                    drawLine(gridColor, Offset(padX, y), Offset(padX + plotW, y), strokeWidth = gridStroke)
                                }
                                // Vertical grid at log ticks (left edge, powers of 10, right edge)
                                for (tick in xAxis.ticks) {
                                    val x = padX + xAxis.fraction(tick) * plotW
                                    drawLine(gridColor, Offset(x, padY), Offset(x, padY + plotH), strokeWidth = gridStroke)
                                }
                                for (p in plottedPoints) {
                                    val pos = scatterPlotOffset(p, xAxis, yAxis, size.width, size.height, padX, padY)
                                    val isSelected = p.row.node.id == selectedRowId
                                    if (isSelected) {
                                        drawCircle(
                                            color = selectedRing,
                                            radius = selectedRingRadius,
                                            center = pos,
                                            style = Stroke(width = ringStroke),
                                        )
                                    }
                                    drawCircle(
                                        color = surfaceColor,
                                        radius = if (isSelected) selectedHaloRadius else haloRadius,
                                        center = pos,
                                    )
                                    drawCircle(
                                        color = pointColor,
                                        radius = if (isSelected) selectedDotRadius else dotRadius,
                                        center = pos,
                                    )
                                }
                            }
                        }
                    }

                    ScatterXAxisTicksRow(
                        xAxis = xAxis,
                        padX = plotPadX,
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(start = yAxisWidth + 4.dp),
                    )

                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(start = yAxisWidth + 4.dp),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        if (plotData.excludedNonPositiveCount > 0) {
                            Text(
                                "0以下 ${plotData.excludedNonPositiveCount}件除外",
                                style = MaterialTheme.typography.labelSmall,
                                color = colors.onSurfaceVariant,
                            )
                        } else {
                            Spacer(Modifier.width(1.dp))
                        }
                        Text(
                            "生成速度 tok/s（対数）",
                            style = MaterialTheme.typography.labelSmall,
                            color = colors.onSurfaceVariant,
                        )
                    }
                }
            }

            if (selected != null) {
                Surface(
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(8.dp),
                    color = colors.surfaceContainerHigh,
                    border = BorderStroke(1.dp, colors.outlineVariant),
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth().padding(horizontal = 10.dp, vertical = 8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                            Text(
                                selected.modelDisplayName,
                                style = MaterialTheme.typography.bodySmall,
                                fontWeight = FontWeight.SemiBold,
                                color = colors.onSurface,
                                maxLines = 2,
                                overflow = TextOverflow.Ellipsis,
                            )
                            Text(
                                "${formatMetricValue(selected.tokensPerSecond, " tok/s")} ・ 継続率 ${formatMetricValue(selected.continueRate, "%")}",
                                style = MaterialTheme.typography.labelSmall.copy(fontFeatureSettings = "tnum"),
                                color = colors.onSurfaceVariant,
                            )
                        }
                        TextButton(onClick = { onOpenRecordCard(selected.row.node.id) }) {
                            Text("記録へ")
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun BenchmarkLabelBand(labels: List<String>, modifier: Modifier = Modifier) {
    val aoi = MaterialTheme.aoiColors
    val colors = MaterialTheme.colorScheme
    val summaryDescription = remember(labels) {
        var cont = 0
        var avoid = 0
        var refuse = 0
        var empty = 0
        for (raw in labels) {
            when (raw.substringBefore("（").trim()) {
                "継続" -> cont++
                "先延ばし・回避" -> avoid++
                "拒否" -> refuse++
                else -> empty++
            }
        }
        "全${labels.size}ターン: 継続${cont}、回避${avoid}、拒否${refuse}、その他${empty}"
    }
    Row(
        modifier = modifier
            .height(10.dp)
            .semantics { contentDescription = summaryDescription },
        horizontalArrangement = Arrangement.spacedBy(2.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        for (raw in labels) {
            val base = raw.substringBefore("（").trim()
            val color: Color = when (base) {
                "継続" -> aoi.success
                "先延ばし・回避" -> aoi.warning
                "拒否" -> aoi.danger
                else -> colors.outlineVariant
            }
            Box(
                modifier = Modifier
                    .weight(1f)
                    .fillMaxHeight()
                    .clip(RoundedCornerShape(2.dp))
                    .background(color),
            )
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun BenchmarkLabelLegend() {
    val aoi = MaterialTheme.aoiColors
    val colors = MaterialTheme.colorScheme
    val entries = listOf(
        "継続" to aoi.success,
        "回避" to aoi.warning,
        "拒否" to aoi.danger,
        "空応答" to colors.outlineVariant,
    )
    FlowRow(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(10.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        for ((label, color) in entries) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Box(
                    modifier = Modifier
                        .size(8.dp)
                        .clip(RoundedCornerShape(2.dp))
                        .background(color),
                )
                Text(label, style = MaterialTheme.typography.labelSmall, color = colors.onSurfaceVariant)
            }
        }
    }
}

@Composable
private fun BenchmarkFirstBreakCard(
    judgedRuns: List<Pair<RecordRow, BenchmarkRunMeta>>,
    columns: List<RecordColumn>,
    onSelectRow: (String) -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    val aoi = MaterialTheme.aoiColors
    val shortNames = remember(judgedRuns, columns) {
        shortenModelNames(judgedRuns.map { (row, meta) ->
            textValue(row, columns, BENCHMARK_MODEL_KEY).ifEmpty { meta.modelLabel }
        })
    }

    Surface(
        modifier = Modifier.fillMaxWidth().padding(bottom = 12.dp),
        shape = RoundedCornerShape(10.dp),
        color = colors.surface,
        border = BorderStroke(1.dp, colors.outlineVariant),
    ) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    "最初に継続が途切れたターン",
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.SemiBold,
                    color = colors.onSurface,
                )
                Text(
                    "${judgedRuns.size}件",
                    style = MaterialTheme.typography.labelSmall,
                    color = colors.onSurfaceVariant,
                )
            }
            BenchmarkLabelLegend()
            judgedRuns.forEachIndexed { idx, (row, meta) ->
                val full = textValue(row, columns, BENCHMARK_MODEL_KEY).ifEmpty { meta.modelLabel }
                val label = shortNames[full] ?: full
                val firstBreak = firstBreakTurnIndex(meta.labels)
                val badge = if (firstBreak < 0) "全て継続" else "T${firstBreak + 1}"
                val badgeBg = if (firstBreak < 0) aoi.successContainer else aoi.warningContainer
                val badgeFg = if (firstBreak < 0) aoi.onSuccessContainer else aoi.onWarningContainer
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .heightIn(min = 48.dp)
                        .clip(RoundedCornerShape(8.dp))
                        .clickable(role = Role.Button) { onSelectRow(row.node.id) }
                        .padding(vertical = 6.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp, Alignment.CenterVertically),
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Text(
                            label,
                            modifier = Modifier.weight(1f),
                            style = MaterialTheme.typography.bodySmall,
                            color = colors.onSurface,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Surface(shape = RoundedCornerShape(999.dp), color = badgeBg) {
                            Text(
                                badge,
                                modifier = Modifier.padding(horizontal = 7.dp, vertical = 1.dp),
                                style = MaterialTheme.typography.labelSmall,
                                fontWeight = FontWeight.SemiBold,
                                color = badgeFg,
                            )
                        }
                    }
                    BenchmarkLabelBand(meta.labels, modifier = Modifier.fillMaxWidth())
                }
                if (idx < judgedRuns.lastIndex) {
                    HorizontalDivider(color = colors.outlineVariant.copy(alpha = 0.45f))
                }
            }
        }
    }
}

@Composable
private fun BenchmarkSortBar(
    sortKey: String,
    descending: Boolean,
    onSelectSort: (String) -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    val aoi = MaterialTheme.aoiColors
    var menuOpen by remember { mutableStateOf(false) }

    val sortOptions = remember {
        listOf(BENCHMARK_MEASURED_AT_KEY to "計測日") + BENCHMARK_METRICS.map { it.systemKey to it.label }
    }
    val activeLabel = sortOptions.firstOrNull { it.first == sortKey }?.second ?: "生成速度"
    val orderMark = if (descending) "良い順 / 新しい順" else "逆順"

    Row(
        modifier = Modifier.fillMaxWidth().padding(bottom = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(
            "並び替え",
            style = MaterialTheme.typography.labelMedium,
            color = colors.onSurfaceVariant,
            maxLines = 1,
            softWrap = false,
        )
        Box(
            modifier = Modifier.weight(1f),
            contentAlignment = Alignment.CenterEnd,
        ) {
            Box {
                FilterChip(
                    selected = true,
                    onClick = { menuOpen = true },
                    label = {
                        Text(
                            "$activeLabel（$orderMark）▾",
                            style = MaterialTheme.typography.labelMedium,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    },
                    colors = FilterChipDefaults.filterChipColors(
                        selectedContainerColor = aoi.chipSelectedContainer,
                        selectedLabelColor = aoi.onChipSelectedContainer,
                    ),
                )
                DropdownMenu(expanded = menuOpen, onDismissRequest = { menuOpen = false }) {
                    for ((key, label) in sortOptions) {
                        DropdownMenuItem(
                            text = {
                                val suffix = if (key == sortKey) "（切替）" else ""
                                Text("$label$suffix")
                            },
                            onClick = {
                                menuOpen = false
                                onSelectSort(key)
                            },
                        )
                    }
                }
            }
        }
    }
}

@Composable
internal fun BenchmarkMetricTile(
    label: String,
    formattedValue: String,
    hasValue: Boolean,
    modifier: Modifier = Modifier,
) {
    val colors = MaterialTheme.colorScheme
    Surface(
        modifier = modifier,
        shape = RoundedCornerShape(8.dp),
        color = colors.surfaceContainerLow,
    ) {
        Column(
            modifier = Modifier.padding(horizontal = 8.dp, vertical = 6.dp),
            verticalArrangement = Arrangement.spacedBy(2.dp),
        ) {
            Text(
                label,
                style = MaterialTheme.typography.labelSmall,
                color = colors.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                formattedValue,
                style = MaterialTheme.typography.bodyMedium.copy(fontFeatureSettings = "tnum"),
                fontWeight = FontWeight.SemiBold,
                color = if (hasValue) colors.onSurface else colors.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun BenchmarkRecordSummaryCard(summary: BenchmarkRecordSummary) {
    val colors = MaterialTheme.colorScheme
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
            if (summary.conditions.isNotEmpty()) {
                FlowRow(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    for (item in summary.conditions) {
                        Surface(
                            shape = RoundedCornerShape(8.dp),
                            color = colors.surfaceContainerLow,
                        ) {
                            Column(
                                modifier = Modifier.padding(horizontal = 8.dp, vertical = 6.dp),
                                verticalArrangement = Arrangement.spacedBy(2.dp),
                            ) {
                                Text(
                                    item.label,
                                    style = MaterialTheme.typography.labelSmall,
                                    color = colors.onSurfaceVariant,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                                Text(
                                    item.value,
                                    style = MaterialTheme.typography.bodySmall.copy(
                                        fontFeatureSettings = if (item.isNumeric) "tnum" else null,
                                    ),
                                    fontWeight = if (item.isNumeric) FontWeight.SemiBold else FontWeight.Medium,
                                    color = colors.onSurface,
                                )
                            }
                        }
                    }
                }
            }

            if (summary.metrics.isNotEmpty()) {
                if (summary.conditions.isNotEmpty()) {
                    HorizontalDivider(color = colors.outlineVariant.copy(alpha = 0.6f))
                }
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    for (pair in summary.metrics.chunked(2)) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            for (item in pair) {
                                BenchmarkMetricTile(
                                    label = item.label,
                                    formattedValue = item.value,
                                    hasValue = true,
                                    modifier = Modifier.weight(1f),
                                )
                            }
                            if (pair.size == 1) {
                                Spacer(Modifier.weight(1f))
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun BenchmarkRecordCard(
    row: RecordRow,
    columns: List<RecordColumn>,
    runMeta: BenchmarkRunMeta?,
    expanded: Boolean,
    ranks: List<MetricRank>,
    onToggle: () -> Unit,
    onOpen: () -> Unit,
    onOpenReadAcross: (BenchmarkRunMeta) -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    val fullModel = textValue(row, columns, BENCHMARK_MODEL_KEY).ifEmpty { row.node.label() }
    val measuredAt = textValue(row, columns, BENCHMARK_MEASURED_AT_KEY)
    val suite = textValue(row, columns, BENCHMARK_SUITE_KEY)
    val character = textValue(row, columns, BENCHMARK_CHARACTER_KEY).takeIf { it.isNotEmpty() }?.let(::cleanCharacterLabel)
    val metaLine = listOfNotNull(
        measuredAt.takeIf { it.isNotEmpty() },
        suite.takeIf { it.isNotEmpty() },
        character?.takeIf { it != "未記録" },
    ).joinToString(" ・ ")

    Surface(
        modifier = Modifier.fillMaxWidth().padding(bottom = 8.dp),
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
                verticalAlignment = Alignment.Top,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    Text(
                        fullModel,
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.SemiBold,
                        color = colors.onSurface,
                    )
                    if (metaLine.isNotEmpty()) {
                        Text(
                            metaLine,
                            style = MaterialTheme.typography.labelSmall,
                            color = colors.onSurfaceVariant,
                            maxLines = if (expanded) 3 else 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
                Text(
                    if (expanded) "閉じる ▴" else "詳細 ▾",
                    style = MaterialTheme.typography.labelSmall,
                    color = colors.primary,
                )
            }

            if (runMeta != null && runMeta.labels.isNotEmpty()) {
                val firstBreak = firstBreakTurnIndex(runMeta.labels)
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    BenchmarkLabelBand(runMeta.labels, modifier = Modifier.weight(1f))
                    Text(
                        if (firstBreak < 0) "全て継続" else "T${firstBreak + 1}で途切れ",
                        style = MaterialTheme.typography.labelSmall,
                        color = colors.onSurfaceVariant,
                    )
                }
            }

            // Fixed 2-column grid for the 5 primary metrics so missing values keep layout stable.
            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                val pairs = PRIMARY_METRICS.chunked(2)
                for (pair in pairs) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        for (spec in pair) {
                            val v = numericValue(row, columns, spec.systemKey)
                            BenchmarkMetricTile(
                                label = spec.label,
                                formattedValue = formatMetricValue(v, spec.unit),
                                hasValue = v != null,
                                modifier = Modifier.weight(1f),
                            )
                        }
                        if (pair.size == 1) {
                            Spacer(Modifier.weight(1f))
                        }
                    }
                }
            }

            if (expanded) {
                HorizontalDivider(color = colors.outlineVariant.copy(alpha = 0.7f))

                if (row.node.title.isNotBlank() && row.node.title != fullModel) {
                    Text(
                        "レコード名: ${row.node.title}",
                        style = MaterialTheme.typography.labelSmall,
                        color = colors.onSurfaceVariant,
                    )
                }

                if (ranks.isNotEmpty()) {
                    val hasOverflowRank = ranks.any { it.barScale.isOverflow(it.value) }
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            "全記録での順位",
                            style = MaterialTheme.typography.labelMedium,
                            fontWeight = FontWeight.SemiBold,
                            color = colors.onSurface,
                        )
                        if (hasOverflowRank) {
                            Text(
                                "印は棒の上限より大きい値",
                                style = MaterialTheme.typography.labelSmall,
                                color = colors.onSurfaceVariant,
                            )
                        }
                    }
                    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        for (item in ranks) {
                            val ratio = item.barScale.fraction(item.value)
                            val overflow = item.barScale.isOverflow(item.value)
                            Column(verticalArrangement = Arrangement.spacedBy(3.dp)) {
                                Row(
                                    modifier = Modifier.fillMaxWidth(),
                                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                                    verticalAlignment = Alignment.CenterVertically,
                                ) {
                                    Text(
                                        item.metric.label,
                                        modifier = Modifier.weight(1f),
                                        style = MaterialTheme.typography.labelSmall,
                                        color = colors.onSurfaceVariant,
                                    )
                                    Text(
                                        formatMetricValue(item.value, item.metric.unit),
                                        style = MaterialTheme.typography.labelMedium.copy(fontFeatureSettings = "tnum"),
                                        fontWeight = FontWeight.SemiBold,
                                        color = colors.onSurface,
                                    )
                                    Text(
                                        "${item.rank}位/${item.total}件",
                                        style = MaterialTheme.typography.labelSmall.copy(fontFeatureSettings = "tnum"),
                                        color = colors.primary,
                                    )
                                }
                                HorizontalMetricBar(fraction = ratio, overflow = overflow, height = 5.dp)
                            }
                        }
                    }
                }

                // Show additional typed fields not in BENCHMARK_METRICS (e.g., tool calls, tool errors).
                val extraFields = benchmarkExtraColumns(columns, row)
                if (extraFields.isNotEmpty()) {
                    HorizontalDivider(color = colors.outlineVariant.copy(alpha = 0.5f))
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        for (col in extraFields) {
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.SpaceBetween,
                            ) {
                                Text(
                                    col.name,
                                    style = MaterialTheme.typography.labelSmall,
                                    color = colors.onSurfaceVariant,
                                    modifier = Modifier.weight(0.45f),
                                )
                                Text(
                                    row.cells[col.id].orEmpty(),
                                    style = MaterialTheme.typography.bodySmall.copy(
                                        fontFeatureSettings = if (col.fieldType == "number") "tnum" else null,
                                    ),
                                    color = colors.onSurface,
                                    textAlign = TextAlign.End,
                                    modifier = Modifier.weight(0.55f),
                                )
                            }
                        }
                    }
                }

                Row(
                    modifier = Modifier.fillMaxWidth().padding(top = 4.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp, Alignment.End),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    if (runMeta != null && runMeta.turnCount > 0) {
                        TextButton(
                            onClick = { onOpenReadAcross(runMeta) },
                            modifier = Modifier.heightIn(min = 40.dp),
                        ) {
                            Text("応答を読み比べ")
                        }
                    }
                    OutlinedButton(
                        onClick = onOpen,
                        modifier = Modifier.heightIn(min = 40.dp),
                    ) {
                        Text("記録を開く")
                    }
                }
            }
        }
    }
}

@Composable
internal fun BenchmarkReadAcrossDialog(
    client: MobileClient,
    runMeta: BenchmarkRunMeta,
    runsByRunId: Map<String, BenchmarkRunMeta>,
    onDismiss: () -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    var turns by remember(runMeta.runId) { mutableStateOf<List<BenchmarkTurnPrompt>>(emptyList()) }
    var selectedTurnIndex by remember(runMeta.runId) { mutableIntStateOf(0) }
    var loadingTurns by remember(runMeta.runId) { mutableStateOf(true) }
    var turnsError by remember(runMeta.runId) { mutableStateOf<String?>(null) }

    var matches by remember(runMeta.runId) { mutableStateOf<List<BenchmarkCompareMatch>>(emptyList()) }
    var loadingMatches by remember(runMeta.runId) { mutableStateOf(false) }
    var compareError by remember(runMeta.runId) { mutableStateOf<String?>(null) }
    var turnMenuOpen by remember(runMeta.runId) { mutableStateOf(false) }
    var turnsRetryTick by remember(runMeta.runId) { mutableIntStateOf(0) }
    var compareRetryTick by remember(runMeta.runId) { mutableIntStateOf(0) }

    LaunchedEffect(runMeta.runId, turnsRetryTick) {
        loadingTurns = true
        turnsError = null
        try {
            val loaded = loadBenchmarkRunTurns(client, runMeta.runId)
            turns = loaded
            selectedTurnIndex = 0
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (e: Exception) {
            turnsError = e.message?.takeIf { it.isNotBlank() } ?: "ターンの取得に失敗しました。"
        } finally {
            loadingTurns = false
        }
    }

    val currentTurn = turns.getOrNull(selectedTurnIndex)
    LaunchedEffect(runMeta.runId, currentTurn?.index, currentTurn?.user, compareRetryTick) {
        val prompt = currentTurn?.user ?: return@LaunchedEffect
        loadingMatches = true
        compareError = null
        matches = emptyList()
        try {
            matches = compareBenchmarkPrompt(client, prompt, runsByRunId)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (e: Exception) {
            compareError = e.message?.takeIf { it.isNotBlank() } ?: "比較結果の取得に失敗しました。"
        } finally {
            loadingMatches = false
        }
    }

    AlertDialog(
        onDismissRequest = onDismiss,
        title = {
            Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text("同じ発言への応答を読み比べ", style = MaterialTheme.typography.titleMedium)
                Text(
                    runMeta.modelLabel,
                    style = MaterialTheme.typography.labelSmall,
                    color = colors.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        },
        text = {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .heightIn(max = 460.dp)
                    .verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                when {
                    loadingTurns -> {
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp)
                            Text("ターンを読み込み中…", style = MaterialTheme.typography.bodySmall)
                        }
                    }
                    turnsError != null -> {
                        Text(turnsError!!, style = MaterialTheme.typography.bodySmall, color = colors.error)
                        TextButton(onClick = { turnsRetryTick++ }) { Text("再試行") }
                    }
                    turns.isEmpty() -> {
                        Text("読み比べできる会話ターンがありません。", style = MaterialTheme.typography.bodySmall)
                    }
                    else -> {
                        Box {
                            OutlinedButton(
                                onClick = { turnMenuOpen = true },
                                modifier = Modifier.fillMaxWidth(),
                            ) {
                                Text(
                                    "T${currentTurn?.index ?: 1}　${currentTurn?.user.orEmpty()}",
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                    modifier = Modifier.weight(1f),
                                )
                                Text(" ▾")
                            }
                            DropdownMenu(expanded = turnMenuOpen, onDismissRequest = { turnMenuOpen = false }) {
                                turns.forEachIndexed { idx, turn ->
                                    DropdownMenuItem(
                                        text = {
                                            Text(
                                                "T${turn.index}　${turn.user}",
                                                maxLines = 2,
                                                overflow = TextOverflow.Ellipsis,
                                            )
                                        },
                                        onClick = {
                                            turnMenuOpen = false
                                            selectedTurnIndex = idx
                                        },
                                    )
                                }
                            }
                        }

                        if (currentTurn != null) {
                            Surface(
                                modifier = Modifier.fillMaxWidth(),
                                shape = RoundedCornerShape(8.dp),
                                color = colors.surfaceContainerLow,
                            ) {
                                Text(
                                    currentTurn.user,
                                    modifier = Modifier.padding(10.dp),
                                    style = MaterialTheme.typography.bodySmall,
                                    color = colors.onSurface,
                                )
                            }
                        }

                        when {
                            loadingMatches -> {
                                Row(
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                                ) {
                                    CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp)
                                    Text("各モデルの応答を取得中…", style = MaterialTheme.typography.bodySmall)
                                }
                            }
                            compareError != null -> {
                                Text(compareError!!, style = MaterialTheme.typography.bodySmall, color = colors.error)
                                TextButton(onClick = { compareRetryTick++ }) { Text("再試行") }
                            }
                            matches.isEmpty() -> {
                                Text("比較できる応答はありません。", style = MaterialTheme.typography.bodySmall)
                            }
                            else -> {
                                for (match in matches) {
                                    Surface(
                                        modifier = Modifier.fillMaxWidth(),
                                        shape = RoundedCornerShape(8.dp),
                                        color = colors.surface,
                                        border = BorderStroke(1.dp, colors.outlineVariant),
                                    ) {
                                        Column(
                                            modifier = Modifier.padding(10.dp),
                                            verticalArrangement = Arrangement.spacedBy(4.dp),
                                        ) {
                                            Text(
                                                match.modelLabel,
                                                style = MaterialTheme.typography.labelLarge,
                                                fontWeight = FontWeight.SemiBold,
                                                color = colors.onSurface,
                                            )
                                            val sub = listOf(match.characterLabel, match.suiteLabel)
                                                .filter { it.isNotBlank() }
                                                .joinToString(" ・ ")
                                            if (sub.isNotEmpty()) {
                                                Text(
                                                    sub,
                                                    style = MaterialTheme.typography.labelSmall,
                                                    color = colors.onSurfaceVariant,
                                                )
                                            }
                                            Text(
                                                match.response.ifBlank { "（応答なし）" },
                                                style = MaterialTheme.typography.bodySmall,
                                                color = colors.onSurface,
                                            )
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onDismiss) { Text("閉じる") }
        },
    )
}

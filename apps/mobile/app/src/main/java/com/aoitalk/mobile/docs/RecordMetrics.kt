package com.aoitalk.mobile.docs

import com.aoitalk.mobile.MobileClient
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.math.RoundingMode
import java.text.NumberFormat
import java.util.Locale
import kotlin.math.floor
import kotlin.math.log10
import kotlin.math.pow

internal const val BENCHMARK_APP_KEY = "model_benchmark"
internal const val BENCHMARK_MODEL_KEY = "model_benchmark_model_name"
internal const val BENCHMARK_CHARACTER_KEY = "model_benchmark_character_name"
internal const val BENCHMARK_SUITE_KEY = "model_benchmark_suite_type"
internal const val BENCHMARK_MEASURED_AT_KEY = "model_benchmark_measured_at"

private val TRAILING_PAREN_SLUG = Regex("（[a-z0-9_-]+）$", RegexOption.IGNORE_CASE)
private val TRAILING_DOT_SLUG = Regex("・[a-z0-9_-]+(?=）$)", RegexOption.IGNORE_CASE)
private val NAME_DELIMITERS = charArrayOf('-', '_', '/', ' ', '・')

internal data class BenchmarkMetricSpec(
    val systemKey: String,
    val label: String,
    val unit: String,
    val higherIsBetter: Boolean,
    val primary: Boolean,
)

internal val BENCHMARK_METRICS: List<BenchmarkMetricSpec> = listOf(
    BenchmarkMetricSpec("model_benchmark_tokens_per_second", "生成速度", " tok/s", higherIsBetter = true, primary = true),
    BenchmarkMetricSpec("model_benchmark_ttft_seconds", "TTFT", " 秒", higherIsBetter = false, primary = true),
    BenchmarkMetricSpec("model_benchmark_vram_gb", "VRAM", " GB", higherIsBetter = false, primary = true),
    BenchmarkMetricSpec("model_benchmark_completion_seconds", "完了時間", " 秒", higherIsBetter = false, primary = true),
    BenchmarkMetricSpec("model_benchmark_continue_rate", "継続率", "%", higherIsBetter = true, primary = true),
    BenchmarkMetricSpec("model_benchmark_load_seconds", "ロード", " 秒", higherIsBetter = false, primary = false),
    BenchmarkMetricSpec("model_benchmark_average_reply_chars", "平均返答", " 字", higherIsBetter = true, primary = false),
    BenchmarkMetricSpec("model_benchmark_refusal_rate", "拒否率", "%", higherIsBetter = false, primary = false),
    BenchmarkMetricSpec("model_benchmark_reaction_rate", "行為中反応率", "%", higherIsBetter = true, primary = false),
    BenchmarkMetricSpec("model_benchmark_min_chars", "最短返答", " 字", higherIsBetter = true, primary = false),
    BenchmarkMetricSpec("model_benchmark_max_chars", "最長返答", " 字", higherIsBetter = true, primary = false),
    BenchmarkMetricSpec("model_benchmark_reasoning_chars", "reasoning", " 字", higherIsBetter = true, primary = false),
    BenchmarkMetricSpec("model_benchmark_task_success_rate", "タスク成功率", "%", higherIsBetter = true, primary = false),
    BenchmarkMetricSpec("model_benchmark_task_seconds", "タスク所要", " 秒", higherIsBetter = false, primary = false),
)

internal enum class BenchmarkAxis(val label: String) {
    MODEL("モデル"),
    CHARACTER("キャラクター"),
    SUITE("試験"),
    ;

    val groupLabel: String
        get() = "${label}別"
}

internal data class MetricBarScale(
    val capValue: Double,
    val isCapped: Boolean,
) {
    fun fraction(value: Double): Float {
        if (!value.isFinite() || value <= 0.0 || capValue <= 0.0) return 0f
        return (value / capValue).toFloat().coerceIn(0f, 1f)
    }

    fun isOverflow(value: Double): Boolean =
        isCapped && value.isFinite() && value > capValue
}

internal data class ScatterLogAxis(
    val minValue: Double,
    val maxValue: Double,
    val ticks: List<Double>,
) {
    fun fraction(value: Double): Float {
        if (!value.isFinite() || value <= 0.0) return 0f
        val logMin = log10(minValue)
        val logMax = log10(maxValue)
        val span = logMax - logMin
        if (span <= 1e-9) return 0.5f
        return ((log10(value) - logMin) / span).toFloat().coerceIn(0f, 1f)
    }
}

internal data class ScatterYAxis(
    val minPercent: Double,
    val maxPercent: Double = 100.0,
) {
    fun fraction(rate: Double): Float {
        if (!rate.isFinite()) return 0f
        val span = maxPercent - minPercent
        if (span <= 1e-9) return 0.5f
        return ((rate - minPercent) / span).toFloat().coerceIn(0f, 1f)
    }
}

internal data class ScatterPlotData(
    val points: List<ScatterPoint>,
    val excludedNonPositiveCount: Int,
    val xAxis: ScatterLogAxis,
    val yAxis: ScatterYAxis,
)

private val NICE_CEIL_STEPS = doubleArrayOf(1.0, 1.2, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0)
private val NICE_LOG_STEPS = doubleArrayOf(1.0, 2.0, 5.0, 10.0)

private fun niceCeiling(value: Double): Double {
    if (!value.isFinite() || value <= 0.0) return 0.0
    val exp = floor(log10(value))
    val scale = 10.0.pow(exp)
    val norm = value / scale
    val step = NICE_CEIL_STEPS.firstOrNull { it >= norm - 1e-9 } ?: 10.0
    return step * scale
}

private fun niceLogFloor(value: Double): Double {
    if (!value.isFinite() || value <= 0.0) return 1.0
    val exp = floor(log10(value))
    val scale = 10.0.pow(exp)
    val norm = value / scale
    val step = NICE_LOG_STEPS.lastOrNull { it <= norm + 1e-9 } ?: 1.0
    return step * scale
}

private fun niceLogCeiling(value: Double): Double {
    if (!value.isFinite() || value <= 0.0) return 10.0
    val exp = floor(log10(value))
    val scale = 10.0.pow(exp)
    val norm = value / scale
    val step = NICE_LOG_STEPS.firstOrNull { it >= norm - 1e-9 } ?: 10.0
    return step * scale
}

private fun linearPercentile(sorted: List<Double>, p: Double): Double {
    if (sorted.isEmpty()) return 0.0
    if (sorted.size == 1) return sorted[0]
    val pos = p.coerceIn(0.0, 1.0) * (sorted.size - 1)
    val lo = floor(pos).toInt().coerceIn(0, sorted.lastIndex)
    val hi = (lo + 1).coerceAtMost(sorted.lastIndex)
    val frac = pos - lo
    return sorted[lo] + (sorted[hi] - sorted[lo]) * frac
}

internal fun computeMetricBarScale(values: List<Double>, unit: String): MetricBarScale {
    val finite = values.filter { it.isFinite() && it >= 0.0 }
    val maxVal = finite.maxOrNull() ?: 0.0
    if (unit == "%" && maxVal <= 100.0) {
        return MetricBarScale(capValue = 100.0, isCapped = false)
    }
    if (maxVal <= 0.0) {
        return MetricBarScale(capValue = 0.0, isCapped = false)
    }
    val positive = finite.filter { it > 0.0 }.sorted()
    if (positive.size < 2) {
        return MetricBarScale(capValue = maxVal, isCapped = false)
    }
    val secondMax = positive[positive.lastIndex - 1]
    if (maxVal <= secondMax * (1.0 + 1e-9) && positive.first() >= maxVal * (1.0 - 1e-9)) {
        return MetricBarScale(capValue = maxVal, isCapped = false)
    }
    val threshold = if (positive.size >= 4) {
        val q3 = linearPercentile(positive, 0.75)
        minOf(secondMax * 3.0, q3 * 3.0)
    } else {
        secondMax * 3.0
    }
    if (threshold <= 0.0 || maxVal <= threshold) {
        return MetricBarScale(capValue = maxVal, isCapped = false)
    }
    val inlierMax = positive.lastOrNull { it <= threshold } ?: secondMax
    val cap = niceCeiling(inlierMax * 1.08)
    if (!cap.isFinite() || cap <= 0.0 || cap >= maxVal * 0.95) {
        return MetricBarScale(capValue = maxVal, isCapped = false)
    }
    return MetricBarScale(capValue = cap, isCapped = true)
}

internal fun computeScatterLogAxis(speeds: List<Double>): ScatterLogAxis {
    val valid = speeds.filter { it.isFinite() && it > 0.0 }
    if (valid.isEmpty()) {
        return ScatterLogAxis(minValue = 1.0, maxValue = 10.0, ticks = listOf(1.0, 10.0))
    }
    val rawMin = valid.min()
    val rawMax = valid.max()
    if (rawMax <= rawMin * (1.0 + 1e-9)) {
        val minVal = rawMin / 2.0
        val maxVal = rawMax * 2.0
        return ScatterLogAxis(
            minValue = minVal,
            maxValue = maxVal,
            ticks = listOf(minVal, rawMin, maxVal),
        )
    }
    val minVal = niceLogFloor(rawMin)
    var maxVal = niceLogCeiling(rawMax)
    if (maxVal <= minVal * (1.0 + 1e-9)) {
        maxVal = minVal * 2.0
    }
    val minExp = floor(log10(minVal)).toInt()
    val maxExp = floor(log10(maxVal)).toInt() + 1
    val powerTicks = buildList {
        for (exp in minExp..maxExp) {
            val v = 10.0.pow(exp)
            if (v > minVal * (1.0 + 1e-6) && v < maxVal * (1.0 - 1e-6)) {
                add(v)
            }
        }
    }
    val innerTicks = if (powerTicks.isNotEmpty()) {
        powerTicks
    } else {
        buildList {
            for (exp in minExp..maxExp) {
                val base = 10.0.pow(exp)
                for (mult in doubleArrayOf(2.0, 5.0)) {
                    val v = base * mult
                    if (v > minVal * (1.0 + 1e-6) && v < maxVal * (1.0 - 1e-6)) {
                        add(v)
                    }
                }
            }
        }
    }
    return ScatterLogAxis(
        minValue = minVal,
        maxValue = maxVal,
        ticks = listOf(minVal) + innerTicks + listOf(maxVal),
    )
}

internal fun computeContinueRateYAxis(rates: List<Double>): ScatterYAxis {
    val valid = rates.filter { it.isFinite() }
    if (valid.isEmpty()) return ScatterYAxis(minPercent = 0.0, maxPercent = 100.0)
    val rawMin = valid.min().coerceIn(0.0, 100.0)
    val floored = floor(rawMin / 10.0) * 10.0
    return ScatterYAxis(
        minPercent = floored.coerceIn(0.0, 90.0),
        maxPercent = 100.0,
    )
}

internal fun prepareScatterPlotData(points: List<ScatterPoint>): ScatterPlotData {
    val excluded = points.count { !it.tokensPerSecond.isFinite() || it.tokensPerSecond <= 0.0 }
    val plotted = points.filter {
        it.tokensPerSecond.isFinite() && it.tokensPerSecond > 0.0 && it.continueRate.isFinite()
    }
    return ScatterPlotData(
        points = plotted,
        excludedNonPositiveCount = excluded,
        xAxis = computeScatterLogAxis(plotted.map { it.tokensPerSecond }),
        yAxis = computeContinueRateYAxis(plotted.map { it.continueRate }),
    )
}

internal fun shouldLoadBenchmarkRecordSummary(
    node: Node?,
    eagerRecordTable: Boolean,
    knownTags: List<JSONObject>,
    hasExistingSummary: Boolean,
): Boolean {
    if (node == null || node.kind == "search" || eagerRecordTable) return false
    if (hasExistingSummary) return true
    if (knownTags.isEmpty()) return true
    return knownTags.any { it.str("system_key") == BENCHMARK_APP_KEY }
}

internal fun benchmarkRecordsTabLabel(
    filteredCount: Int,
    totalCount: Int,
    filtering: Boolean,
): String = if (filtering) {
    "記録（${filteredCount}/${totalCount}）"
} else {
    "記録（${filteredCount}）"
}

internal fun benchmarkBarSampleLabel(sampleCount: Int): String? =
    if (sampleCount >= 2) "${sampleCount}件平均" else null

internal fun benchmarkComparisonSubtitle(recordedRowCount: Int, totalRowCount: Int): String =
    "${recordedRowCount}/${totalRowCount}件に記録・行を押すと絞り込み"

internal fun breakableModelNameCandidates(name: String): List<Int> {
    if (name.length <= 1) return emptyList()
    return buildList {
        for (i in 0 until name.lastIndex) {
            val ch = name[i]
            if (ch == '-' || ch == '_' || ch == '.') {
                add(i + 1)
            }
        }
    }
}

internal fun chooseModelNameWrapIndex(
    name: String,
    fitsOnLine: (String) -> Boolean,
): Int? {
    if (fitsOnLine(name)) return null
    val candidates = breakableModelNameCandidates(name)
    for (i in candidates.lastIndex downTo 0) {
        val idx = candidates[i]
        if (fitsOnLine(name.substring(0, idx))) {
            return idx
        }
    }
    return null
}

internal data class BenchmarkGroupStat(
    val key: String,
    val displayLabel: String,
    val value: Double?,
    val sampleCount: Int,
    val rowCount: Int,
)

internal data class BenchmarkChartSummary(
    val metric: BenchmarkMetricSpec,
    val axis: BenchmarkAxis,
    val groups: List<BenchmarkGroupStat>,
    val recordedRowCount: Int,
    val totalRowCount: Int,
    val maxValue: Double,
    val barScale: MetricBarScale = MetricBarScale(maxValue, isCapped = false),
)

internal data class GenericChartItem(
    val label: String,
    val value: Double,
    val count: Int,
)

internal data class MetricRank(
    val metric: BenchmarkMetricSpec,
    val value: Double,
    val rank: Int,
    val total: Int,
    val maxValue: Double,
    val barScale: MetricBarScale = MetricBarScale(maxValue, isCapped = false),
)

internal data class ScatterPoint(
    val row: RecordRow,
    val modelFullName: String,
    val modelDisplayName: String,
    val tokensPerSecond: Double,
    val continueRate: Double,
)

internal fun cleanCharacterLabel(raw: String?): String {
    val trimmed = raw?.trim().orEmpty()
    if (trimmed.isEmpty()) return "未記録"
    val cleaned = trimmed
        .replace(TRAILING_PAREN_SLUG, "")
        .replace(TRAILING_DOT_SLUG, "")
        .trim()
    return cleaned.ifEmpty { "未記録" }
}

private fun middleEllipsis(full: String, maxLen: Int): String {
    if (maxLen < 3 || full.length <= maxLen) return full
    val budget = maxLen - 1
    val minTail = minOf(12, maxOf(1, budget / 2))
    val maxTail = minOf(16, maxOf(minTail, budget - 4))
    val minBreakTail = minOf(6, minTail)
    val searchStart = (full.length - maxTail).coerceAtLeast(1)
    val searchEnd = (full.length - minBreakTail).coerceAtLeast(searchStart)
    var tailStart = full.length - minTail
    for (i in searchStart..searchEnd) {
        if (full[i] in NAME_DELIMITERS) {
            tailStart = i
            break
        }
    }
    val tail = full.substring(tailStart)
    val headLen = (budget - tail.length).coerceAtLeast(1)
    if (headLen >= tailStart) return full
    return full.substring(0, headLen) + "…" + tail
}

private fun commonPrefixLength(items: List<String>): Int {
    if (items.isEmpty()) return 0
    val minLen = items.minOf { it.length }
    var len = 0
    while (len < minLen && items.all { it[len] == items[0][len] }) {
        len++
    }
    return len
}

private fun commonSuffixLength(items: List<String>, maxSuffix: Int): Int {
    if (items.isEmpty() || maxSuffix <= 0) return 0
    var len = 0
    while (len < maxSuffix) {
        val ch = items[0][items[0].length - 1 - len]
        if (items.all { it[it.length - 1 - len] == ch }) {
            len++
        } else {
            break
        }
    }
    return len
}

private fun buildDistinguishingLabel(
    full: String,
    commonPrefix: Int,
    commonSuffix: Int,
    maxLen: Int,
): String {
    if (maxLen < 6 || full.length <= maxLen) return full
    val rawStart = commonPrefix.coerceIn(0, full.length)
    val rawEnd = (full.length - commonSuffix).coerceIn(rawStart, full.length)

    var tokenStart = rawStart
    while (tokenStart > 0 && rawStart - tokenStart < 12 && full[tokenStart - 1] !in NAME_DELIMITERS) {
        tokenStart--
    }
    var tokenEnd = rawEnd
    while (tokenEnd < full.length && tokenEnd - rawEnd < 12 && full[tokenEnd] !in NAME_DELIMITERS) {
        tokenEnd++
    }
    if (tokenStart == tokenEnd) {
        tokenStart = (rawStart - 4).coerceAtLeast(0)
        tokenEnd = (rawEnd + 4).coerceAtMost(full.length)
    }

    val diffToken = full.substring(tokenStart, tokenEnd)
    val minTail = minOf(8, maxOf(4, maxLen / 4))
    val maxTail = minOf(14, maxOf(minTail, maxLen / 3))
    val tail = if (tokenEnd >= full.length) {
        ""
    } else {
        val searchStart = (full.length - maxTail).coerceIn(tokenEnd, full.lastIndex)
        val searchEnd = (full.length - minOf(6, minTail)).coerceIn(searchStart, full.lastIndex)
        var tailStart = (full.length - minTail).coerceIn(tokenEnd, full.length)
        for (i in searchStart..searchEnd) {
            if (full[i] in NAME_DELIMITERS) {
                tailStart = i
                break
            }
        }
        full.substring(tailStart)
    }
    val tailStart = full.length - tail.length
    val headRoom = (maxLen - diffToken.length - tail.length - 2).coerceAtLeast(6)
    val headEnd = minOf(tokenStart, headRoom)

    val result = buildString {
        if (headEnd > 0) {
            append(full.substring(0, headEnd))
            if (headEnd < tokenStart) append("…")
        }
        append(diffToken)
        if (tokenEnd < tailStart) append("…")
        append(tail)
    }
    return if (result.length < full.length) result else full
}

internal fun shortenModelNames(fullNames: Collection<String>, maxLen: Int = 34): Map<String, String> {
    val unique = fullNames.distinct()
    if (unique.isEmpty()) return emptyMap()
    val stage = unique.associateWith { 0 }.toMutableMap()
    val labels = unique.associateWith { middleEllipsis(it, maxLen) }.toMutableMap()

    while (true) {
        val groups = labels.entries.groupBy({ it.value }, { it.key })
        val collisions = groups.values.filter { it.size > 1 }
        if (collisions.isEmpty()) break

        var progressed = false
        for (collidingKeys in collisions) {
            val allStageZero = collidingKeys.all { stage[it] == 0 }
            if (allStageZero) {
                val prefixLen = commonPrefixLength(collidingKeys)
                val minLen = collidingKeys.minOf { it.length }
                val suffixLen = commonSuffixLength(collidingKeys, minLen - prefixLen)
                for (key in collidingKeys) {
                    stage[key] = 1
                    labels[key] = buildDistinguishingLabel(key, prefixLen, suffixLen, maxLen)
                    progressed = true
                }
            } else {
                for (key in collidingKeys) {
                    if (stage[key] != 2 || labels[key] != key) {
                        stage[key] = 2
                        labels[key] = key
                        progressed = true
                    }
                }
            }
        }
        if (!progressed) {
            for (collidingKeys in collisions) {
                for (key in collidingKeys) {
                    stage[key] = 2
                    labels[key] = key
                }
            }
            break
        }
    }
    return labels
}

internal fun formatMetricValue(value: Double?, unit: String): String {
    if (value == null || !value.isFinite()) return "—"
    val nf = NumberFormat.getNumberInstance(Locale.JAPAN).apply {
        maximumFractionDigits = 2
        minimumFractionDigits = 0
        roundingMode = RoundingMode.HALF_UP
    }
    val normalized = if (value == 0.0) 0.0 else value
    return nf.format(normalized) + unit
}

internal fun formatGroupedNumber(value: Double): String {
    if (!value.isFinite()) return "—"
    val nf = NumberFormat.getNumberInstance(Locale.JAPAN).apply {
        maximumFractionDigits = 3
        minimumFractionDigits = 0
        roundingMode = RoundingMode.HALF_UP
    }
    val normalized = if (value == 0.0) 0.0 else value
    return nf.format(normalized)
}

internal fun columnBySystemKey(columns: List<RecordColumn>, systemKey: String): RecordColumn? =
    columns.firstOrNull { it.systemKey == systemKey }

internal fun numericValue(row: RecordRow, columns: List<RecordColumn>, systemKey: String): Double? {
    val col = columnBySystemKey(columns, systemKey) ?: return null
    val direct = row.numbers[col.id]
    if (direct != null) return direct.takeIf { it.isFinite() }
    if (col.fieldType == "number") {
        val raw = row.cells[col.id]?.replace(",", "")?.trim().orEmpty()
        if (raw.isNotEmpty()) {
            return raw.toDoubleOrNull()?.takeIf { it.isFinite() }
        }
    }
    return null
}

internal fun textValue(row: RecordRow, columns: List<RecordColumn>, systemKey: String): String {
    val col = columnBySystemKey(columns, systemKey) ?: return ""
    return row.cells[col.id]?.trim().orEmpty()
}

internal fun matchesRecordQuery(row: RecordRow, columns: List<RecordColumn>, query: String): Boolean {
    val q = query.trim().lowercase()
    if (q.isEmpty()) return true
    if (row.node.title.lowercase().contains(q)) return true
    return columns.any { col ->
        val raw = row.cells[col.id].orEmpty()
        if (raw.lowercase().contains(q)) return true
        col.systemKey == BENCHMARK_CHARACTER_KEY && raw.isNotBlank() && cleanCharacterLabel(raw).lowercase().contains(q)
    }
}

internal fun filterRecordRows(
    rows: List<RecordRow>,
    columns: List<RecordColumn>,
    query: String,
): List<RecordRow> {
    if (query.isBlank()) return rows
    return rows.filter { row -> matchesRecordQuery(row, columns, query) }
}

private fun modelFullName(row: RecordRow, columns: List<RecordColumn>): String =
    textValue(row, columns, BENCHMARK_MODEL_KEY).ifEmpty { row.node.title.trim().ifEmpty { "不明" } }

private fun axisGroupKey(row: RecordRow, columns: List<RecordColumn>, axis: BenchmarkAxis): String = when (axis) {
    BenchmarkAxis.MODEL -> modelFullName(row, columns)
    BenchmarkAxis.CHARACTER -> cleanCharacterLabel(textValue(row, columns, BENCHMARK_CHARACTER_KEY))
    BenchmarkAxis.SUITE -> textValue(row, columns, BENCHMARK_SUITE_KEY).ifEmpty { "不明" }
}

internal fun aggregateBenchmarkMetric(
    rows: List<RecordRow>,
    columns: List<RecordColumn>,
    metric: BenchmarkMetricSpec,
    axis: BenchmarkAxis,
): BenchmarkChartSummary {
    class Acc(var sum: Double = 0.0, var sampleCount: Int = 0, var rowCount: Int = 0)

    val buckets = linkedMapOf<String, Acc>()
    var recordedRowCount = 0
    var maxSample = 0.0
    for (row in rows) {
        val key = axisGroupKey(row, columns, axis)
        val acc = buckets.getOrPut(key) { Acc() }
        acc.rowCount += 1
        val v = numericValue(row, columns, metric.systemKey)
        if (v != null) {
            acc.sum += v
            acc.sampleCount += 1
            recordedRowCount += 1
            if (v > maxSample) maxSample = v
        }
    }

    val displayMap = if (axis == BenchmarkAxis.MODEL) {
        shortenModelNames(buckets.keys)
    } else {
        buckets.keys.associateWith { it }
    }

    val stats = buckets.entries.map { (key, acc) ->
        BenchmarkGroupStat(
            key = key,
            displayLabel = displayMap[key] ?: key,
            value = if (acc.sampleCount > 0) acc.sum / acc.sampleCount else null,
            sampleCount = acc.sampleCount,
            rowCount = acc.rowCount,
        )
    }.sortedWith { a, b ->
        val va = a.value
        val vb = b.value
        when {
            va == null && vb == null -> 0
            va == null -> 1
            vb == null -> -1
            metric.higherIsBetter -> vb.compareTo(va)
            else -> va.compareTo(vb)
        }
    }

    val maxValue = if (metric.unit == "%") 100.0 else maxSample
    val barScale = computeMetricBarScale(stats.mapNotNull { it.value }, metric.unit)
    return BenchmarkChartSummary(
        metric = metric,
        axis = axis,
        groups = stats,
        recordedRowCount = recordedRowCount,
        totalRowCount = rows.size,
        maxValue = maxValue,
        barScale = barScale,
    )
}

internal fun aggregateRecordChart(
    rows: List<RecordRow>,
    columns: List<RecordColumn>,
    categoryKey: String?,
    amountKey: String?,
    aggregation: String?,
): List<GenericChartItem> {
    val catKey = categoryKey?.trim().orEmpty()
    val amtKey = amountKey?.trim().orEmpty()
    if (catKey.isEmpty() || amtKey.isEmpty()) return emptyList()
    val amountCol = columnBySystemKey(columns, amtKey) ?: return emptyList()
    val categoryCol = columnBySystemKey(columns, catKey)

    class Acc(var sum: Double = 0.0, var count: Int = 0)
    val groups = linkedMapOf<String, Acc>()
    for (row in rows) {
        val amount = numericValue(row, columns, amountCol.systemKey) ?: continue
        val rawCat = categoryCol?.let { row.cells[it.id]?.trim().orEmpty() }.orEmpty()
        val label = rawCat.ifEmpty { row.node.title }
        val acc = groups.getOrPut(label) { Acc() }
        acc.sum += amount
        acc.count += 1
    }
    val useAverage = aggregation == "average"
    return groups.entries
        .map { (label, acc) ->
            GenericChartItem(
                label = label,
                value = if (useAverage) acc.sum / acc.count else acc.sum,
                count = acc.count,
            )
        }
        .sortedByDescending { it.value }
}

internal fun computeRowRanks(
    row: RecordRow,
    allRows: List<RecordRow>,
    columns: List<RecordColumn>,
): List<MetricRank> = buildList {
    for (metric in BENCHMARK_METRICS) {
        val value = numericValue(row, columns, metric.systemKey) ?: continue
        val samples = allRows.mapNotNull { numericValue(it, columns, metric.systemKey) }
        val effectiveSamples = if (samples.isEmpty()) listOf(value) else samples
        val betterCount = effectiveSamples.count { sample ->
            if (metric.higherIsBetter) sample > value else sample < value
        }
        val maxVal = effectiveSamples.maxOrNull()?.let { maxOf(it, value) } ?: value
        val barScale = computeMetricBarScale(effectiveSamples, metric.unit)
        add(
            MetricRank(
                metric = metric,
                value = value,
                rank = 1 + betterCount,
                total = effectiveSamples.size,
                maxValue = maxVal,
                barScale = barScale,
            ),
        )
    }
}

internal fun buildSpeedContinueScatter(
    rows: List<RecordRow>,
    columns: List<RecordColumn>,
): List<ScatterPoint> {
    val shortNames = shortenModelNames(rows.map { modelFullName(it, columns) })
    return buildList {
        for (row in rows) {
            val speed = numericValue(row, columns, "model_benchmark_tokens_per_second") ?: continue
            val continueRate = numericValue(row, columns, "model_benchmark_continue_rate") ?: continue
            val fullName = modelFullName(row, columns)
            add(
                ScatterPoint(
                    row = row,
                    modelFullName = fullName,
                    modelDisplayName = shortNames[fullName] ?: fullName,
                    tokensPerSecond = speed,
                    continueRate = continueRate,
                ),
            )
        }
    }
}

internal fun sortBenchmarkRows(
    rows: List<RecordRow>,
    columns: List<RecordColumn>,
    metricKey: String?,
    descending: Boolean = true,
): List<RecordRow> {
    val key = metricKey?.trim().orEmpty()
    if (key.isEmpty() || key == BENCHMARK_MEASURED_AT_KEY) {
        return rows.sortedWith { a, b ->
            val da = textValue(a, columns, BENCHMARK_MEASURED_AT_KEY)
            val db = textValue(b, columns, BENCHMARK_MEASURED_AT_KEY)
            when {
                da.isEmpty() && db.isEmpty() -> 0
                da.isEmpty() -> 1
                db.isEmpty() -> -1
                descending -> db.compareTo(da)
                else -> da.compareTo(db)
            }
        }
    }
    val metric = BENCHMARK_METRICS.firstOrNull { it.systemKey == key }
    val higherFirst = if (metric != null) {
        if (descending) metric.higherIsBetter else !metric.higherIsBetter
    } else {
        descending
    }
    return rows.sortedWith { a, b ->
        val va = numericValue(a, columns, key)
        val vb = numericValue(b, columns, key)
        when {
            va == null && vb == null -> 0
            va == null -> 1
            vb == null -> -1
            higherFirst -> vb.compareTo(va)
            else -> va.compareTo(vb)
        }
    }
}

internal const val BENCHMARK_RECORDS_HEADER_ITEMS = 2

internal data class BenchmarkFocusTarget(
    val clearQuery: Boolean,
    val rowIndex: Int,
    val listItemIndex: Int,
)

internal fun prepareBenchmarkFocusTarget(
    allRows: List<RecordRow>,
    columns: List<RecordColumn>,
    query: String,
    sortKey: String?,
    descending: Boolean,
    targetRowId: String,
    prefixItemCount: Int,
): BenchmarkFocusTarget? {
    if (allRows.none { it.node.id == targetRowId }) return null
    val filtered = filterRecordRows(allRows, columns, query)
    val hiddenByQuery = query.isNotBlank() && filtered.none { it.node.id == targetRowId }
    val effectiveRows = if (hiddenByQuery) allRows else filtered
    val sorted = sortBenchmarkRows(effectiveRows, columns, sortKey, descending)
    val rowIndex = sorted.indexOfFirst { it.node.id == targetRowId }
    if (rowIndex < 0) return null
    return BenchmarkFocusTarget(
        clearQuery = hiddenByQuery,
        rowIndex = rowIndex,
        listItemIndex = prefixItemCount + BENCHMARK_RECORDS_HEADER_ITEMS + rowIndex,
    )
}

internal fun remainingRecordDetailColumns(
    allColumns: List<RecordColumn>,
    summaryColumns: List<RecordColumn>,
): List<RecordColumn> {
    if (summaryColumns.isEmpty()) return allColumns
    val shownIds = summaryColumns.mapTo(hashSetOf()) { it.id }
    return allColumns.filterNot { it.id in shownIds }
}

internal val BENCHMARK_KNOWN_SYSTEM_KEYS: Set<String> =
    BENCHMARK_METRICS.map { it.systemKey }.toSet() + setOf(
        BENCHMARK_MODEL_KEY,
        BENCHMARK_CHARACTER_KEY,
        BENCHMARK_SUITE_KEY,
        BENCHMARK_MEASURED_AT_KEY,
    )

internal fun benchmarkExtraColumns(
    columns: List<RecordColumn>,
    row: RecordRow,
): List<RecordColumn> = columns.filter { col ->
    col.systemKey !in BENCHMARK_KNOWN_SYSTEM_KEYS && !row.cells[col.id].isNullOrBlank()
}

internal data class BenchmarkDetailItem(
    val label: String,
    val value: String,
    val isNumeric: Boolean = false,
)

internal data class BenchmarkRecordSummary(
    val metrics: List<BenchmarkDetailItem>,
    val conditions: List<BenchmarkDetailItem>,
)

internal fun buildBenchmarkRecordSummaryFromRow(
    row: RecordRow,
    columns: List<RecordColumn>,
): BenchmarkRecordSummary? {
    val metrics = buildList {
        for (spec in BENCHMARK_METRICS) {
            val value = numericValue(row, columns, spec.systemKey) ?: continue
            add(
                BenchmarkDetailItem(
                    label = spec.label,
                    value = formatMetricValue(value, spec.unit),
                    isNumeric = true,
                ),
            )
        }
    }

    val conditions = buildList {
        val modelText = textValue(row, columns, BENCHMARK_MODEL_KEY)
        if (modelText.isNotEmpty()) {
            val label = columnBySystemKey(columns, BENCHMARK_MODEL_KEY)?.name?.ifBlank { "モデル名" } ?: "モデル名"
            add(BenchmarkDetailItem(label = label, value = modelText))
        }
        val suiteText = textValue(row, columns, BENCHMARK_SUITE_KEY)
        if (suiteText.isNotEmpty()) {
            val label = columnBySystemKey(columns, BENCHMARK_SUITE_KEY)?.name?.ifBlank { "試験種別" } ?: "試験種別"
            add(BenchmarkDetailItem(label = label, value = suiteText))
        }
        val rawCharacter = textValue(row, columns, BENCHMARK_CHARACTER_KEY)
        if (rawCharacter.isNotEmpty()) {
            val cleaned = cleanCharacterLabel(rawCharacter)
            if (cleaned != "未記録") {
                val label = columnBySystemKey(columns, BENCHMARK_CHARACTER_KEY)?.name?.ifBlank { "キャラクター" } ?: "キャラクター"
                add(BenchmarkDetailItem(label = label, value = cleaned))
            }
        }
        val measuredAt = textValue(row, columns, BENCHMARK_MEASURED_AT_KEY)
        if (measuredAt.isNotEmpty()) {
            val label = columnBySystemKey(columns, BENCHMARK_MEASURED_AT_KEY)?.name?.ifBlank { "計測日" } ?: "計測日"
            add(BenchmarkDetailItem(label = label, value = measuredAt))
        }
        for (col in benchmarkExtraColumns(columns, row)) {
            val cell = row.cells[col.id]?.trim().orEmpty()
            if (cell.isEmpty()) continue
            add(
                BenchmarkDetailItem(
                    label = col.name,
                    value = cell,
                    isNumeric = col.fieldType == "number",
                ),
            )
        }
    }

    if (metrics.isEmpty() && conditions.isEmpty()) return null
    return BenchmarkRecordSummary(metrics = metrics, conditions = conditions)
}

internal fun buildBenchmarkRecordSummaryFromNodeDetail(
    nodeId: String,
    info: JSONObject,
): BenchmarkRecordSummary? {
    val supertags = info.list("supertags")
    val benchmarkTag = supertags.firstOrNull { it.str("system_key") == BENCHMARK_APP_KEY } ?: return null
    val tagId = benchmarkTag.str("id")
    val fields = info.list("fields")
    val stFields = info.list("supertag_fields")
    val values = info.list("field_values")

    val linkedIds = stFields
        .asSequence()
        .filter { it.str("supertag_id") == tagId || (it.str("supertag_id").isEmpty() && supertags.size == 1) }
        .map { it.str("field_id") }
        .filter { it.isNotEmpty() }
        .toSet()

    val relevantFields = buildList {
        val seen = mutableSetOf<String>()
        for (field in fields) {
            val fid = field.str("id")
            if (fid.isEmpty()) continue
            val belongs = field.str("system_key").startsWith("${BENCHMARK_APP_KEY}_") ||
                field.str("supertag_id") == tagId ||
                fid in linkedIds ||
                (supertags.size == 1 && stFields.isEmpty())
            if (belongs && seen.add(fid)) add(field)
        }
    }
    if (relevantFields.isEmpty()) return null

    val linkOrder = mutableMapOf<String, Double>()
    for (link in stFields) {
        val sid = link.str("supertag_id")
        if (sid == tagId || (sid.isEmpty() && supertags.size == 1)) {
            val fid = link.str("field_id")
            if (fid.isNotEmpty() && link.has("sort_order") && !link.isNull("sort_order") && fid !in linkOrder) {
                linkOrder[fid] = link.optDouble("sort_order", Double.MAX_VALUE)
            }
        }
    }
    val pinned = benchmarkTag.strings("pinned_field_ids")
    val columns = relevantFields.sortedWith(
        compareBy<JSONObject> { field ->
            val idx = pinned.indexOf(field.str("id"))
            if (idx >= 0) idx else Int.MAX_VALUE
        }.thenBy { field ->
            linkOrder[field.str("id")] ?: Double.MAX_VALUE
        }.thenBy { field ->
            if (field.has("sort_order") && !field.isNull("sort_order")) field.optDouble("sort_order", Double.MAX_VALUE)
            else Double.MAX_VALUE
        }.thenBy { it.str("name") },
    ).map {
        RecordColumn(
            id = it.str("id"),
            name = it.str("name"),
            fieldType = it.str("field_type"),
            systemKey = it.str("system_key"),
        )
    }

    val fieldById = relevantFields.associateBy { it.str("id") }
    val cells = mutableMapOf<String, String>()
    val numbers = mutableMapOf<String, Double>()
    for (col in columns) {
        val fieldDef = fieldById[col.id] ?: continue
        val rowVal = values.firstOrNull {
            it.str("field_id") == col.id && (it.str("node_id") == nodeId || it.str("node_id").isEmpty())
        }
        cells[col.id] = formatRecordCell(fieldDef, rowVal)
        val num = finiteNumber(rowVal) ?: if (col.fieldType == "number") {
            inputValue(rowVal).replace(",", "").trim().toDoubleOrNull()?.takeIf { it.isFinite() }
        } else {
            null
        }
        if (num != null) numbers[col.id] = num
    }
    val rawNode = info.optJSONObject("node") ?: JSONObject().put("id", nodeId)
    val row = RecordRow(Node(rawNode), cells, numbers)
    return buildBenchmarkRecordSummaryFromRow(row, columns)
}

internal data class BenchmarkSummaryResult(
    val loaded: Boolean,
    val summary: BenchmarkRecordSummary?,
)

internal suspend fun loadBenchmarkRecordSummary(
    client: MobileClient,
    node: Node,
    offline: Boolean,
): BenchmarkSummaryResult {
    var detail: JSONObject? = null
    var networkFailed = false
    if (offline) {
        detail = try {
            client.cachedGet(nodeUrl(node.id))?.obj()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            networkFailed = true
            null
        }
    } else {
        detail = try {
            client.get(nodeUrl(node.id), cache = true).obj()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            networkFailed = true
            null
        }
    }
    if (detail != null) {
        val summary = withContext(Dispatchers.Default) {
            buildBenchmarkRecordSummaryFromNodeDetail(node.id, detail)
        }
        return BenchmarkSummaryResult(loaded = true, summary = summary)
    }
    if (!offline) return BenchmarkSummaryResult(loaded = !networkFailed, summary = null)
    return withContext(Dispatchers.Default) {
        try {
            val supertags = client.localRows("knowledge_supertags", 1000)
                .filter { it.str("docs_library_id").isEmpty() || it.str("docs_library_id") == node.library }
            val benchmarkTag = supertags.firstOrNull { it.str("system_key") == BENCHMARK_APP_KEY }
                ?: return@withContext BenchmarkSummaryResult(loaded = !networkFailed, summary = null)
            val tagId = benchmarkTag.str("id")
            val links = client.localRows("knowledge_node_supertags", 1000)
            if (links.none { it.str("node_id") == node.id && it.str("supertag_id") == tagId }) {
                return@withContext BenchmarkSummaryResult(loaded = true, summary = null)
            }
            val stFields = client.localRows("knowledge_supertag_fields", 1000)
            val fields = client.localRows("knowledge_fields", 1000)
                .filter { it.str("docs_library_id").isEmpty() || it.str("docs_library_id") == node.library }
            val values = client.localRows("knowledge_field_values", 1000)
                .filter { it.str("node_id") == node.id }
            val synthetic = JSONObject()
                .put("node", node.raw)
                .put("supertags", JSONArray(listOf(benchmarkTag)))
                .put("fields", JSONArray(fields))
                .put("supertag_fields", JSONArray(stFields))
                .put("field_values", JSONArray(values))
            BenchmarkSummaryResult(
                loaded = true,
                summary = buildBenchmarkRecordSummaryFromNodeDetail(node.id, synthetic),
            )
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            BenchmarkSummaryResult(loaded = false, summary = null)
        }
    }
}

package com.aoitalk.mobile.work

import com.aoitalk.mobile.chat.timeOf
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter

internal data class Window(val from: Long, val to: Long)
internal data class Part(val runId: String, val start: Long, val end: Long, val tone: String, val tip: String)
internal data class Track(
    val chat: ChatRow,
    val lanes: List<TimelineLane>,
    val rows: List<List<Part>>,
    val running: Boolean,
    val time: String,
    val last: Long,
)

private val states = mapOf(
    "running" to "実行中", "done" to "完了", "failed" to "失敗", "cancelled" to "中止",
    "interrupted" to "中断", "limited" to "交代",
)
private val reasons = mapOf(
    "quota_exhausted" to "利用上限", "rate_limited" to "混雑", "unavailable" to "混雑・利用不可",
    "authentication" to "認証切れ", "timeout_pre_effect" to "応答なし", "timeout" to "応答なし",
    "invalid_output" to "出力の形式違い", "context_length" to "入力が長すぎる",
    "tool_denied" to "道具の拒否", "ethics_filter_declined" to "回答を拒否", "budget_exceeded" to "予算超過",
)

internal fun ending(state: String?, reason: String? = null) =
    (states[state] ?: "終了") + reasons[reason]?.let { "（$it）" }.orEmpty()

private val clockFormat = DateTimeFormatter.ofPattern("HH:mm")
private val datedFormat = DateTimeFormatter.ofPattern("M/d HH:mm")
private val scheduledFormat = DateTimeFormatter.ofPattern("H:mm")
private val scheduledDayFormat = DateTimeFormatter.ofPattern("M/d H:mm")
private fun local(ms: Long) = Instant.ofEpochMilli(ms).atZone(ZoneId.systemDefault())
internal fun timelineClock(ms: Long): String = local(ms).format(clockFormat)
internal fun timelineStamp(ms: Long, now: Long): String {
    val at = local(ms)
    return at.format(if (at.toLocalDate() == local(now).toLocalDate()) clockFormat else datedFormat)
}

private fun span(ms: Long): String {
    val minutes = ms / 60_000
    return when {
        ms < 0 -> ""
        minutes < 1 -> "${ms / 1000}秒"
        minutes < 60 -> "${minutes}分"
        minutes < 2880 -> "${minutes / 60}時間" + if (minutes % 60 == 0L) "" else "${minutes % 60}分"
        else -> "${minutes / 1440}日"
    }
}

internal fun partsOf(lane: TimelineLane, now: Long): List<Part> = lane.runs.mapNotNull { run ->
    val start = timeOf(run.startedAt)?.toEpochMilli() ?: return@mapNotNull null
    val finish = if (run.state == "running") now else timeOf(run.endedAt)?.toEpochMilli() ?: start
    val end = maxOf(start, finish)
    val tone = when (run.state) {
        "running" -> "run"
        "done" -> "done"
        "failed" -> "bad"
        else -> "off"
    }
    val by = lane.label.ifBlank { "担当" }
    val until = if (tone == "run") "" else timelineClock(end)
    val tip = "$by：${ending(run.state, run.reason)}\n${timelineStamp(start, now)}–$until（${span(end - start)}）"
    Part(run.runId, start, end, tone, tip)
}

/** Count overlapping runs only once, excluding the gaps between them. */
internal fun activeTime(parts: List<Part>): Long {
    var until = Long.MIN_VALUE
    var total = 0L
    for (part in parts.sortedBy { it.start }) {
        total += maxOf(0L, part.end - maxOf(part.start, until))
        until = maxOf(until, part.end)
    }
    return total
}

internal fun packed(parts: List<Part>): List<List<Part>> {
    val rows = mutableListOf<MutableList<Part>>()
    for (part in parts.sortedBy { it.start }) {
        val free = rows.firstOrNull { it.last().end <= part.start }
        if (free == null) rows.add(mutableListOf(part)) else free.add(part)
    }
    return rows
}

private fun liveStart(parts: List<Part>) = parts.filter { it.tone == "run" }.minOfOrNull { it.start }

internal fun laneTime(lane: TimelineLane, now: Long): String {
    val parts = partsOf(lane, now)
    return span(liveStart(parts)?.let { now - it } ?: activeTime(parts))
}

private fun waiting(chat: ChatRow, now: Long, paused: Boolean?): String {
    if (chat.status == "blocked") return if (chat.asks > 0) "返事待ち" else "止まっている"
    if (paused ?: chat.paused) return "一時停止中"
    val start = timeOf(chat.waitsUntil)?.toEpochMilli()?.takeIf { it > now } ?: return "空き待ち"
    val at = local(start)
    val format = if (at.toLocalDate() == local(now).toLocalDate()) scheduledFormat else scheduledDayFormat
    return at.format(format) + " から"
}

private val order = mapOf("running" to 0, "blocked" to 1, "queued" to 2)

internal fun tracks(rows: List<TimelineChat>, now: Long, paused: Boolean? = null): List<Track> =
    rows.map { row ->
        val chat = row.chat
        val (lead, others) = row.lanes.partition { it.lead }
        val first = lead.flatMap { partsOf(it, now) }
        val rest = others.flatMap { partsOf(it, now) }
        val parts = first + rest
        val start = liveStart(parts)
        val time = when {
            start != null -> span(now - start)
            chat.status == "blocked" || chat.status == "queued" -> waiting(chat, now, paused)
            else -> span(activeTime(parts))
        }
        Track(chat, row.lanes, packed(first) + packed(rest), start != null, time, parts.maxOfOrNull { it.end } ?: 0L)
    }.sortedWith(compareByDescending<Track> { it.running }.thenBy { order[it.chat.status] ?: 3 }.thenByDescending { it.last })

/** The empty time before the first run is left out, so short work stays readable in a long period. */
internal fun windowOf(since: Long, rows: List<Track>, now: Long): Window {
    val first = rows.asSequence().flatMap { it.rows }.flatten().minOfOrNull { it.start }
    return Window(maxOf(since, minOf(now - 60_000, first ?: now)), now)
}

/** Drop the runs that ended before the period, and the finished chats that have none left. */
internal fun within(rows: List<TimelineChat>, since: Long): List<TimelineChat> = rows.mapNotNull { row ->
    val lanes = row.lanes.map { lane ->
        TimelineLane(lane.json, lane.runs.filter {
            it.state == "running" || (timeOf(it.endedAt ?: it.startedAt)?.toEpochMilli() ?: 0L) >= since
        })
    }.filter { it.runs.isNotEmpty() }
    TimelineChat(row.json, lanes).takeIf { lanes.isNotEmpty() || row.chat.status in order }
}

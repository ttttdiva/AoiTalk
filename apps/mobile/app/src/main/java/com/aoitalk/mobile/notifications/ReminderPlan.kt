package com.aoitalk.mobile.notifications

import com.aoitalk.mobile.stringOrNull
import org.json.JSONArray
import org.json.JSONObject
import java.time.LocalDateTime
import java.time.LocalTime
import java.time.OffsetDateTime
import java.time.ZoneId
import java.util.UUID

internal const val MAX_REMINDERS = 60
internal const val ALARM_WINDOW = 10L * 60_000L
private const val POINT_DELIVERY_WINDOW = 60L * 60_000L
internal const val HORIZON_MILLIS = 60L * 86_400_000L
private val closed = setOf("closed", "done", "cancelled", "canceled", "completed", "skipped")

internal data class Reminder(
    val task: String, val occurrence: String?, val start: Long, val offset: Int,
    val expires: Long = start + POINT_DELIVERY_WINDOW,
) {
    val due = start - offset * 60_000L
    val key = "$task:$start:$offset"

    fun json() = JSONObject().put("task", task).put("occurrence", occurrence)
        .put("start", start).put("offset", offset).put("expires", expires)

    companion object {
        fun from(row: JSONObject): Reminder {
            val id = row.getString("task")
            val offset = row.getInt("offset")
            require(UUID.fromString(id).toString() == id && offset >= 0)
            val start = row.getLong("start")
            return Reminder(id, row.stringOrNull("occurrence"), start, offset,
                row.optLong("expires", start + POINT_DELIVERY_WINDOW))
        }
    }
}

/** Android may batch several offsets in one wake-up. Notify only the latest
 * due offset for each appointment and never retry a delivered receipt. */
internal fun Reminder.coveredBy(delivered: Set<String>): Boolean = delivered.any {
    // A batched, later offset also covers earlier offsets after clock rollback.
    it.substringBeforeLast(':') == "$task:$start" &&
        (it.substringAfterLast(':').toIntOrNull()?.let { value -> value in 0..offset } == true)
}

internal fun dueReminders(rows: List<Reminder>, delivered: Set<String>, now: Long) =
    rows.asSequence().filter { it.due <= now && now < it.expires && !it.coveredBy(delivered) }
        .sortedByDescending { it.due }.distinctBy { it.task to it.start }.toList()

private fun JSONObject.offsets(): List<Int> {
    val data = when (val value = opt("reminder_offsets")) {
        is JSONArray -> value
        is String -> runCatching { JSONArray(value) }.getOrNull()
        else -> null
    } ?: return emptyList()
    return List(data.length()) { data.opt(it)?.toString()?.toIntOrNull() }
        .filterNotNull().filter { it >= 0 }.distinct()
}

private fun JSONObject.eligible() = isNull("deleted_at") && isNull("archived_at") &&
    opt("notifications_enabled") != false && optString("status").lowercase() !in closed

private fun parseTime(raw: String?, zone: ZoneId) = raw?.let { value ->
    runCatching { OffsetDateTime.parse(value).atZoneSameInstant(zone) }
        .recoverCatching { LocalDateTime.parse(value).atZone(zone) }.getOrNull()
}

/** Uses local wall-clock for naive Task dates. Exclude date-only rows, not timed deadlines. */
internal fun reminderPlan(
    tasks: Sequence<JSONObject>, occurrences: Sequence<JSONObject>, pending: Set<String>,
    defaultOffset: Int, now: Long, zone: ZoneId, previouslyArmed: Set<String> = emptySet(),
): List<Reminder> {
    require(defaultOffset >= 0)
    val taskMap = linkedMapOf<String, JSONObject>()
    for (task in tasks) {
        val id = task.stringOrNull("id") ?: continue
        if (id in pending || !task.eligible() || runCatching { UUID.fromString(id).toString() }.getOrNull() != id) continue
        taskMap[id] = task
    }
    val repeated = mutableSetOf<String>()
    val next = java.util.TreeMap<Pair<Long, String>, Reminder>(
        compareBy<Pair<Long, String>>({ it.first }, { it.second }),
    )
    fun add(id: String, row: JSONObject, task: JSONObject, occurrence: String?) {
        if (!row.eligible() || row.optBoolean("all_day") || row.isNull("all_day") && task.optBoolean("all_day")) return
        val start = parseTime(row.stringOrNull("start_at"), zone)
        val end = parseTime(row.stringOrNull("end_at"), zone)
        if (!row.isNull("start_at") && start == null || !row.isNull("end_at") && end == null) return
        val anchor = start ?: end ?: return
        if (end != null && end.isBefore(anchor)) return
        if (anchor.toLocalTime() == LocalTime.MIDNIGHT &&
            (end == null || end.toLocalTime() == LocalTime.MIDNIGHT)) return
        val offsets = row.offsets().ifEmpty { task.offsets() }.ifEmpty { listOf(defaultOffset) }
        for (offset in offsets) {
            val whenDue = anchor.toInstant().toEpochMilli()
            val expires = when {
                // A meeting cannot be announced after it finishes.
                end != null && end.isAfter(anchor) -> end.toInstant().toEpochMilli()
                // A lead-time warning about a deadline must still precede the deadline.
                offset > 0 -> whenDue
                // A point-in-time alert requested at the instant needs an OS delivery window.
                else -> whenDue + POINT_DELIVERY_WINDOW
            }
            val item = Reminder(id, occurrence, whenDue, offset, expires)
            if (item.due > now + HORIZON_MILLIS || now >= item.expires) continue
            // A refresh while Android is batching alarms must not swallow an
            // already requested reminder. Never backfill unrelated older work.
            if (item.due <= now && item.key !in previouslyArmed) continue
            next.putIfAbsent(item.due to item.key, item)
            if (next.size > MAX_REMINDERS) next.pollLastEntry()
        }
    }
    for (occurrence in occurrences) {
        val id = occurrence.stringOrNull("task_id") ?: continue
        val owner = taskMap[id] ?: continue
        if (occurrence.opt("source_kind") == "recurrence_skip") {
            repeated.add(id)
            continue
        }
        if (occurrence.opt("source_kind") == "task_schedule" &&
            owner.isNull("recurrence_rule") && owner.isNull("recurrence_rrule")) continue
        repeated.add(id)
        add(id, occurrence, owner, occurrence.stringOrNull("id"))
    }
    for ((id, task) in taskMap) {
        if (id !in repeated && task.optString("status") != "waiting_next_occurrence" &&
            task.isNull("recurrence_rrule") && task.isNull("recurrence_rule")) add(id, task, task, null)
    }
    return next.values.toList()
}

package com.aoitalk.mobile

import org.json.JSONObject
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.LocalTime
import java.time.format.DateTimeFormatter

// Expo's task-datetime.ts stores wall-clock dates. They must never be treated as UTC instants.
internal data class GuestSchedule(
    val start: LocalDate? = null,
    val due: LocalDate? = null,
    val startTime: LocalTime? = null,
    val dueTime: LocalTime? = null,
    val allDay: Boolean = false,
) {
    fun includes(day: LocalDate): Boolean {
        val first = start ?: due ?: return false
        val last = due ?: first
        return day in first..last
    }
    fun valid(): Boolean {
        if (start == null || due == null) return true
        if (start != due || allDay || startTime == null || dueTime == null) return !due.isBefore(start)
        return !dueTime.isBefore(startTime)
    }
    val from get() = format(start, startTime)
    val to get() = format(due, dueTime)
    private fun format(date: LocalDate?, time: LocalTime?): String {
        if (date == null) return ""
        return date.toString() + if (allDay || time == null) "" else " " + time.toString().take(5)
    }
    fun label(): String = when {
        start != null && due != null -> if (allDay && start == due) from + "・終日" else from + " ～ " + to
        start != null -> "開始　" + from
        due != null -> "期日　" + to
        else -> ""
    }
    fun put(row: JSONObject): JSONObject = row
        .put("start", start?.toString().orEmpty()).put("due", due?.toString().orEmpty())
        .put("startTime", startTime?.toString().orEmpty()).put("dueTime", dueTime?.toString().orEmpty())
        .put("allDay", allDay)

    companion object {
        fun read(row: JSONObject): GuestSchedule {
            fun day(key: String) = row.optString(key).takeIf { it.isNotEmpty() }?.let { LocalDate.parse(it) }
            fun time(key: String) = row.optString(key).takeIf { it.isNotEmpty() }?.let { LocalTime.parse(it) }
            return GuestSchedule(day("start"), day("due"), time("startTime"), time("dueTime"),
                row.optBoolean("allDay", !row.stringOrNull("due").isNullOrBlank()))
        }

        fun parse(from: String, to: String, allDay: Boolean): GuestSchedule? = runCatching {
            fun instant(raw: String): LocalDateTime? = when {
                raw.isBlank() -> null
                raw.length == 10 -> LocalDate.parse(raw).atStartOfDay()
                else -> LocalDateTime.parse(raw.replace(' ', 'T'), DateTimeFormatter.ISO_DATE_TIME)
            }
            val start = instant(from)
            val due = instant(to)
            val wholeDay = allDay || (start != null || due != null) && from.length <= 10 && to.length <= 10
            GuestSchedule(start?.toLocalDate(), due?.toLocalDate(),
                if (!wholeDay && from.length > 10) start?.toLocalTime() else null,
                if (!wholeDay && to.length > 10) due?.toLocalTime() else null,
                wholeDay)
        }.getOrNull()
    }
}

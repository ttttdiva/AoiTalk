package com.aoitalk.mobile

import androidx.compose.runtime.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONObject
import java.time.Duration
import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.temporal.ChronoUnit

internal fun mobilePeriodFilter(project: String?, space: String?): Map<String, String> = when {
    !project.isNullOrBlank() -> mapOf("project_id" to project)
    !space.isNullOrBlank() -> mapOf("space_id" to space)
    else -> emptyMap()
}

internal fun periodRowMatches(row: JSONObject, filter: Map<String, String>): Boolean = when {
    !row.isNull("archived_at") || !row.isNull("deleted_at") -> false
    "project_id" in filter -> row.stringOrNull("project_id") == filter["project_id"]
    "space_id" in filter -> row.stringOrNull("space_id") == filter["space_id"]
    else -> true
}

// Calendar fields are wall times. Moving a day must preserve the time and
// sub-minute precision even when the timezone changes during that week.
internal fun calendarMove(row: JSONObject, to: LocalDate): JSONObject {
    val from = dateOf(row) ?: throw ProtocolError()
    val days = ChronoUnit.DAYS.between(from, to)
    require(days != 0L)
    val values = JSONObject()
    for (field in listOf("start_at", "end_at")) {
        val raw = row.stringOrNull(field) ?: continue
        values.put(field, LocalDate.parse(raw.take(10)).plusDays(days).toString() + raw.drop(10))
    }
    if (row.optBoolean("occurrence")) {
        values.put("mode", "single").put("all_day", row.optBoolean("all_day"))
            .put("original_start_at", row.stringOrNull("original_start_at") ?: row.text("start_at"))
    }
    return values
}

internal fun reportBounds(first: LocalDate, last: LocalDate, zone: ZoneId = ZoneId.systemDefault()): Map<String, String> {
    require(!last.isBefore(first))
    return mapOf("date_from" to first.atStartOfDay(zone).toInstant().toString(),
        "date_to" to last.plusDays(1).atStartOfDay(zone).toInstant().minusMillis(1).toString())
}

// Timer API values identify instants. Local snapshots from older clients may
// still contain unzoned wall times.
internal fun timerInstant(value: String?, zone: ZoneId = ZoneId.systemDefault()): Instant? {
    if (value.isNullOrBlank()) return null
    val raw = value.trim().replace(' ', 'T')
    return runCatching { OffsetDateTime.parse(raw).toInstant() }.getOrNull() ?: runCatching {
        val wall = LocalDateTime.parse(raw)
        wall.atZone(zone).takeIf { it.toLocalDateTime() == wall }?.toInstant()
    }.getOrNull()
}

private val timeInputFormat = DateTimeFormatter.ofPattern("uuuu-MM-dd HH:mm")
internal fun timerInput(value: Instant?, zone: ZoneId = ZoneId.systemDefault()): String =
    value?.atZone(zone)?.format(timeInputFormat).orEmpty()

internal fun timerChanges(
    original: JSONObject?, start: String, end: String, note: String, zone: ZoneId = ZoneId.systemDefault(),
): JSONObject {
    val beforeStart = timerInstant(original?.stringOrNull("started_at"), zone)
    val beforeEnd = timerInstant(original?.stringOrNull("ended_at"), zone)
    val from = if (beforeStart != null && start == timerInput(beforeStart, zone)) beforeStart
        else requireNotNull(timerInstant(start, zone))
    val until = when {
        original != null && original.isNull("ended_at") -> null
        beforeEnd != null && end == timerInput(beforeEnd, zone) -> beforeEnd
        else -> requireNotNull(timerInstant(end, zone))
    }
    require(until == null || until > from)
    val change = JSONObject().put("note", note)
    if (beforeStart != from) change.put("started_at", from.toString())
    if (until != null && until != beforeEnd) change.put("ended_at", until.toString())
    return change
}

internal fun elapsedSeconds(entry: JSONObject, now: Instant): Long {
    if (!entry.isNull("ended_at") && !entry.isNull("duration_seconds")) return entry.optLong("duration_seconds").coerceAtLeast(0)
    val from = timerInstant(entry.stringOrNull("started_at")) ?: return 0
    val end = if (entry.isNull("ended_at")) now else timerInstant(entry.stringOrNull("ended_at")) ?: return 0
    return Duration.between(from, end).seconds.coerceAtLeast(0)
}

internal fun timerClock(seconds: Long): String {
    val n = seconds.coerceAtLeast(0)
    val remainder = (n % 60).toString().padStart(2, '0')
    val minutes = (n % 3600 / 60).toString()
    return if (n >= 3600) "${n / 3600}:${minutes.padStart(2, '0')}:$remainder" else "$minutes:$remainder"
}

internal fun workDuration(seconds: Long): String {
    val n = seconds.coerceAtLeast(0)
    return when {
        n >= 3600 -> "${n / 3600}時間${n % 3600 / 60}分"
        n >= 60 || n == 0L -> "${n / 60}分"
        else -> "${n}秒"
    }
}

internal suspend fun MobileClient.periodWriters(): Set<String> =
    get("/api/projects", cache = true).rows("projects").filter { row ->
        row.opt("is_participating") != false && row.opt("can_write") != false &&
            seriesWriter(row, row.label("id"), userId, role)
    }.mapNotNull { it.stringOrNull("id") }.toSet()

// Each preference object is shared with the Web client. Preserve its other
// keys and write only after an explicit interaction, never on first load.
@Composable
internal fun PeriodSettings(
    client: MobileClient, key: String, revision: Int, fields: () -> JSONObject, restore: (JSONObject) -> Unit,
) {
    val mutex = remember(client.scope) { Mutex() }
    var error by remember(client.scope, key) { mutableStateOf<String?>(null) }
    val current by rememberUpdatedState(revision)
    val currentFields by rememberUpdatedState(fields)
    val currentRestore by rememberUpdatedState(restore)
    LaunchedEffect(client.scope, key, revision) {
        if (revision > 0) {
            delay(350)
        }
        try {
            mutex.withLock {
                val prefs = client.get("/api/users/me/settings").obj().getJSONObject("settings").optJSONObject(key)
                    ?: JSONObject()
                if (revision != current) { return@withLock }
                if (revision == 0) currentRestore(prefs) else {
                    val patch = currentFields()
                    for (name in patch.keys()) prefs.put(name, patch.get(name))
                    client.send("PATCH", "/api/users/me/settings", JSONObject().put(key, prefs))
                }
                error = null
            }
        } catch (cancel: CancellationException) {
            throw cancel
        } catch (_: Exception) {
            if (revision > 0) error = "表示設定を保存できませんでした。"
        }
    }
    Notice(error)
}

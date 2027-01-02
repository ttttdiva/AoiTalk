package com.aoitalk.mobile

import com.aoitalk.mobile.notifications.unsyncedReminderTasks
import java.io.IOException
import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class TaskPagesTest {
    private fun item(i: Int) = JSONObject().put("id", "row-$i").put("project_id", "p")
        .put("title", "task $i").put("description_excerpt", if (i % 2 == 0) JSONObject.NULL else "")
        .put("updated_at", "v$i").put("status", "todo")
    private fun page(offset: Int, size: Int) = JSONArray(List(size) { item(offset + it) })

    @Test fun taskRangeKeepsBothTimesAndOnlyRepeatsTheYearWhenItChanges() {
        org.junit.Assert.assertEquals("2026-12-15 09:00–10:30",
            taskRangeLabel("2026-12-15T09:00:00", "2026-12-15T10:30:00", false))
        org.junit.Assert.assertEquals("2026-12-15〜12-16", taskRangeLabel("2026-12-15", "2026-12-16", true))
        org.junit.Assert.assertEquals("2026-12-31〜2027-01-01", taskRangeLabel("2026-12-31", "2027-01-01", true))
        org.junit.Assert.assertEquals("期限 2027-01-01", taskRangeLabel(null, "2027-01-01", true))
    }

    @Test fun summaryPagesPreserveFiltersAndDoNotTruncateExactMultiples() = runBlocking<Unit> {
        for (size in listOf(0, 1, 100, 101, 2100, 2139)) {
            val offsets = mutableListOf<Int>()
            val filters = mapOf("project_id" to "p", "search" to "text", "unfinished" to "true")
            val result = taskPages(filters) { query ->
                assertTrue(filters.all { (key, value) -> query[key] == value })
                assertEquals("compact", query["projection"])
                assertEquals("100", query["limit"])
                val offset = query.getValue("offset").toInt()
                offsets.add(offset)
                JsonReply(page(offset, minOf(size - offset, 100)))
            }
            assertEquals((0..size step 100).toList(), offsets)
            assertEquals((0 until size).map { "row-$it" }, result.array().objects().map { it.text("id") })
        }
    }

    @Test fun laterOccurrencesUseEffectiveDatesAndAllDayWithoutReplacingTheTemplate() {
        val now = java.time.LocalDateTime.parse("2026-12-15T10:00:00")
        val row = item(1).put("start_at", "2026-11-01T08:30").put("end_at", "2026-11-01T09:00")
            .put("all_day", true).put("effective_start_at", "2026-12-16T08:30")
            .put("effective_end_at", "2026-12-16T09:00").put("effective_all_day", false)
        assertEquals("2026-12-16T08:30", row.taskListDate("start_at"))
        assertEquals("2026-12-16T09:00", row.taskListDate("end_at"))
        assertFalse(row.taskListAllDay())
        assertFalse(TaskFilters().matches(row, now))
        assertTrue(TaskFilters(future = true, rules = listOf(TaskDateRule("start_at", "on", "tomorrow"),
            TaskDateRule("end_at", "on", "tomorrow"))).matches(row, now))
        assertFalse(TaskFilters(future = true, overdue = true).matches(row, now))
        assertTrue(TaskFilters(overdue = true).matches(row, now.plusDays(1)))
        row.put("effective_all_day", true)
        assertFalse(TaskFilters(overdue = true).matches(row, now.plusDays(1)))
        assertEquals("2026-11-01T08:30", row.text("start_at"))
        row.put("effective_start_at", JSONObject.NULL)
        assertEquals("2026-11-01T08:30", row.taskListDate("start_at"))
    }

    @Test fun offlineProjectionFiltersTheFullDescriptionAndKeepsOnlyListFields() {
        val description = "a".repeat(5000) + "移行確認"
        val row = item(1001).put("description", description).put("metadata", JSONObject().put("private", "text"))
            .put("effective_start_at","2026-12-15T12:34:00").put("effective_all_day",false)
        val project = "team" to "開発"
        val filtered = mapOf("space_id" to "team")
        val summary = requireNotNull(offlineTaskSummary("row-1001", row, project, filtered, "移行確認"))
        assertEquals(240, summary.text("description_excerpt").length)
        assertFalse(summary.has("metadata") || summary.has("description"))
        assertEquals("2026-12-15T12:34:00", summary.taskListDate("start_at"))
        assertNull(offlineTaskSummary("row-1001", row, project, mapOf("project_id" to "other"), ""))
        assertNull(offlineTaskSummary("row-1001", row, project, mapOf("space_id" to "other"), ""))
        assertNull(offlineTaskSummary("row-1001", row, null, filtered, ""))
        assertNotNull(offlineTaskSummary("row-1001", row, project, filtered, "開発"))
    }

    @Test fun futureVisibilityAndDateFiltersUseTheDeviceDay() {
        val now = java.time.LocalDateTime.parse("2026-12-15T09:00:00")
        val tomorrow = item(1).put("start_at", "2026-12-16T09:00:00")
        val earlier = item(2).put("end_at", "2026-12-15T08:00:00")
        val daily = item(3).put("end_at", "2026-12-15").put("all_day", true)
        assertFalse(TaskFilters().matches(tomorrow, now))
        assertTrue(TaskFilters(future = true).matches(tomorrow, now))
        assertTrue(TaskFilters(overdue = true).matches(earlier, now))
        assertFalse(TaskFilters(overdue = true).matches(daily, now))
        val dates = listOf(TaskDateRule("start_at", "set"), TaskDateRule("end_at", "on", "today"))
        assertFalse(TaskFilters(rules = dates).matches(earlier, now))
        assertTrue(TaskFilters(any = true, rules = dates).matches(earlier, now))
        val waiting = item(4).put("effective_status", "waiting_next_occurrence")
        assertFalse(TaskFilters().matches(waiting, now))
        assertTrue(TaskFilters(status = "including").matches(waiting, now))
        assertTrue(TaskFilters(status = "open").matches(item(5), now))
    }

    @Test fun repeatedPagesWrongProjectsAndMixedCachesAreNotReportedAsComplete() {
        assertThrows(ProtocolError::class.java) {
            runBlocking { taskPages(emptyMap()) { JsonReply(page(0, 100)) } }
        }
        assertThrows(ProtocolError::class.java) {
            runBlocking { taskPages(mapOf("project_id" to "elsewhere")) { JsonReply(page(0, 1)) } }
        }
        assertThrows(IOException::class.java) {
            runBlocking { taskPages(emptyMap()) { query ->
                if (query["offset"] == "0") JsonReply(page(0, 100)) else JsonReply(page(100, 2), offline = true)
            } }
        }
        assertThrows(RequestError::class.java) {
            runBlocking { taskPages(emptyMap()) { query ->
                if (query["offset"] == "0") JsonReply(page(0, 100)) else throw RequestError(403)
            } }
        }
    }

    @Test fun unsyncedAlarmsRespectExplicitOptOutOffsetsAndOccurrenceOwners() = runBlocking<Unit> {
        val rows = listOf(item(0), item(1).put("start_at","2026-12-15T09:00:00"),
            item(2).put("end_at","2026-12-15T13:00:00"), item(3), item(4).put("end_at","2026-12-15T17:00:00"))
        val repeats = listOf(JSONObject().put("task_id", "row-3"), JSONObject().put("task_id","unauthorized"))
        val reads = mutableListOf<String>()
        val result = unsyncedReminderTasks(rows, repeats, setOf("row-4")) { id ->
            reads.add(id)
            val index = id.removePrefix("row-").toInt()
            item(index).put("notifications_enabled", index != 1).put("reminder_offsets", JSONArray().put(17))
        }
        assertEquals(listOf("row-1", "row-2", "row-3"), reads)
        assertFalse(result.first().getBoolean("notifications_enabled"))
        assertEquals(17, result[1].getJSONArray("reminder_offsets").getInt(0))
        assertTrue(result.all { !it.has("description_excerpt") && !it.has("title") })
    }
}

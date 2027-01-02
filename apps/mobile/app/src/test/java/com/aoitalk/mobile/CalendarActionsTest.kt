package com.aoitalk.mobile

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.time.LocalDate
import java.util.UUID

class CalendarActionsTest {
    private val id = UUID.randomUUID().toString()
    private val task = JSONObject().put("id", "task").put("title", "移動済み")
        .put("start_at", "2026-12-12T10:00:00").put("recurrence_rule", JSONObject())
    private val slot get() = JSONObject().put("id", id).put("task_id", "task").put("project_id", "p")
        .put("source_kind", "ro:20261212T100000000").put("start_at", "2026-12-17T10:00:00")
        .put("original_start_at", "2026-12-12T10:00:00").put("updated_at", "2026-12-14T02:13:11.123456")
        .put("can_cancel_occurrence", true)

    @Test fun cancellationSendsExactOriginalIdentityAndVersion() {
        for (future in listOf(false, true)) {
            val body = cancellationPayload(slot, "task", future)
            assertEquals(4, body.length())
            assertEquals("2026-12-12T10:00:00", body.text("original_start_at"))
            assertEquals("2026-12-14T02:13:11.123456", body.text("expected_updated_at"))
            assertEquals(if (future) "future" else "single", body.text("mode"))
        }
        assertFalse(cancellable(slot.put("can_cancel_occurrence", "true"), "task"))
        assertFalse(cancellable(slot.apply { remove("can_cancel_occurrence") }, "task"))
        assertFalse(cancellable(slot.put("source_kind", "task"), "task"))
        assertFalse(cancellable(slot.put("updated_at", JSONObject.NULL), "task"))
        assertFalse(cancellable(slot, "different"))
    }

    @Test fun acknowledgementsAreBoundToTheRequestedSeriesAndSlot() {
        val body = cancellationPayload(slot, "task", true)
        val extra = UUID.randomUUID().toString()
        val result = JSONObject().put("task_id", "task").put("occurrence_id", id).put("mode", "future")
            .put("affected_occurrence_ids", JSONArray(listOf(id, extra)))
        assertEquals(setOf(id, extra), cancellationIds(result, body, id))
        assertThrows(ProtocolError::class.java) { cancellationIds(result, body, extra) }
        assertThrows(ProtocolError::class.java) { cancellationIds(result.put("mode", "single"), body, id) }
        result.put("mode", "future").put("affected_occurrence_ids", JSONArray(listOf(extra)))
        assertThrows(ProtocolError::class.java) { cancellationIds(result, body, id) }
    }

    @Test fun accountAndProjectMustMatchBeforeWriting() {
        val member = JSONObject().put("user_id", "actor").put("permissions", JSONObject().put("write",true))
        val project = JSONObject().put("id","p").put("membership", member).put("owner_id", "owner")
        assertTrue(seriesWriter(project,"p","actor","user"))
        assertFalse(seriesWriter(project,"p","another","user"))
        assertFalse(seriesWriter(project,"other","owner","admin"))
        member.getJSONObject("permissions").put("write","true")
        assertFalse(seriesWriter(project,"p","actor","user"))
        assertTrue(seriesWriter(project,"p","owner","user"))
    }

    @Test fun orphanedCancelledAndSkippedSlotsCannotResurrectTheSeriesBase() {
        assertTrue(calendarEntries(listOf(task), emptyList()).isEmpty())
        val skip = slot.put("source_kind", "recurrence_skip")
        assertTrue(calendarEntries(listOf(task), listOf(skip)).isEmpty())
        assertTrue(calendarEntries(listOf(task), listOf(slot.put("deleted_at","yesterday"))).isEmpty())
        assertTrue(calendarEntries(emptyList(), listOf(slot)).isEmpty())
        assertEquals(id, calendarEntries(listOf(task), listOf(skip,slot,slot)).single().text("id"))
        task.remove("recurrence_rule")
        assertEquals("task", calendarEntries(listOf(task), listOf(slot.put("source_kind","task_schedule"))).single().text("id"))
    }

    @Test fun multiDayRangesRespectWallClockAndExclusiveMidnight() {
        val row = slot.put("end_at","2026-12-19T00:00:00")
        assertTrue(calendarIncludes(row,LocalDate.parse("2026-12-18")))
        assertFalse(calendarIncludes(row,LocalDate.parse("2026-12-19")))
        assertTrue(calendarIncludes(row.put("all_day",true),LocalDate.parse("2026-12-19")))
    }
}

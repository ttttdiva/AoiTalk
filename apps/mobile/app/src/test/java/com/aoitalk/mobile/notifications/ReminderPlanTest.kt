package com.aoitalk.mobile.notifications

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.time.Instant
import java.time.LocalDateTime
import java.time.ZoneId
import java.util.UUID

class ReminderPlanTest {
    private val zone = ZoneId.of("Asia/Tokyo")
    private val now = Instant.parse("2026-12-13T00:00:00Z").toEpochMilli()
    private val id = UUID.randomUUID().toString()
    private val task get() = JSONObject().put("id", id).put("start_at", "2026-12-13T10:00:00")
        .put("status", "in_progress").put("notifications_enabled", true)
    private fun plan(row: JSONObject, repeats: List<JSONObject> = emptyList(), pending: Set<String> = emptySet()) =
        reminderPlan(sequenceOf(row), repeats.asSequence(), pending, 5, now, zone)

    @Test fun skippedSlotsNeverRearmEvenInLegacySnapshotsWithAnOpenStatus() {
        val skip = task.put("task_id", id).put("id", UUID.randomUUID().toString())
            .put("source_kind","recurrence_skip")
        assertTrue(plan(task, listOf(skip)).isEmpty())
    }

    @Test fun naiveTaskUsesDeviceTimeAndExplicitOffsetIsPreserved() {
        val local = plan(task).single()
        assertEquals(now + 55 * 60_000, local.due)
        assertEquals(local, plan(task.put("start_at", "2026-12-13T01:00:00Z")).single())
        assertEquals(local, plan(task.put("start_at", "2026-12-13T08:00:00+07:00")).single())
        assertEquals(local, plan(task.put("start_at", JSONObject.NULL)
            .put("end_at", "2026-12-13T10:00:00")).single())
        assertEquals(local, Reminder.from(local.json()))
    }

    @Test fun invalidDeletedAndClosedDoNotLeaveReminders() {
        for (state in listOf("done", "closed", "cancelled", "canceled", "completed", "skipped"))
            assertTrue(plan(task.put("status", state)).isEmpty())
        for (field in listOf("archived_at", "deleted_at")) assertTrue(plan(task.put(field, "changed")).isEmpty())
        assertTrue(plan(task.put("start_at", "missing")).isEmpty())
        assertTrue(plan(task.put("notifications_enabled", false)).isEmpty())
        assertTrue(plan(task.put("all_day", true)).isEmpty())
        assertTrue(plan(task.put("start_at", "2026-12-14T00:00:00")).isEmpty())
        assertTrue(plan(task.put("id", "../tasks/a")).isEmpty())
        assertTrue(plan(task, pending = setOf(id)).isEmpty())
    }

    @Test fun occurrenceOverridesSuppressOriginalAndHonorParentSetting() {
        val occur = task.put("task_id", id).put("id", UUID.randomUUID().toString())
            .put("reminder_offsets", JSONArray(listOf(7, 7, -1, 0)))
        val original = task.put("reminder_offsets", "[2,3]")
        val rows = plan(original, listOf(occur, occur))
        assertEquals(listOf(7, 0), rows.map { it.offset })
        assertEquals(occur.getString("id"), rows.first().occurrence)
        assertTrue(plan(original, listOf(JSONObject(occur.toString()).put("status", "done"))).isEmpty())
        assertTrue(plan(original.put("notifications_enabled", false), listOf(occur)).isEmpty())
    }

    @Test fun offsetFallbackAndFutureBoundAreDeterministic() {
        assertEquals(listOf(30, 10), plan(task.put("reminder_offsets", "[10,30,10,-1]")).map { it.offset })
        assertEquals(5, plan(task.put("reminder_offsets", "broken json")).single().offset)
        assertTrue(plan(task.put("start_at", "2026-12-13T09:04:59")).isEmpty())
        assertTrue(plan(task.put("start_at", "2027-03-13T10:00:00")).isEmpty())
        val rows = (1..1200).reversed().asSequence().map {
            task.put("id", UUID.randomUUID().toString())
                .put("start_at", LocalDateTime.parse("2026-12-13T10:00:00").plusMinutes(it.toLong()).toString())
        }
        val next = reminderPlan(rows, emptySequence(), emptySet(), 5, now, zone)
        assertEquals(MAX_REMINDERS, next.size)
        assertEquals(now + 56 * 60_000, next.first().due)
        assertEquals(now + 115 * 60_000, next.last().due)
    }

    @Test fun batchingKeepsAnUpcomingAppointmentPastTheOldFifteenMinuteLimit() {
        val scheduled = plan(task.put("reminder_offsets", "[50,25,5]"))
        val later = now + 41L * 60_000
        val first = dueReminders(scheduled.take(1), emptySet(), later)
        assertEquals(listOf(50), first.map { it.offset })
        val aggregate = dueReminders(scheduled, emptySet(), later)
        assertEquals(listOf(25), aggregate.map { it.offset })
        assertTrue(dueReminders(scheduled, aggregate.map { it.key }.toSet(), later).isEmpty())
        assertTrue(dueReminders(scheduled, aggregate.map { it.key }.toSet(), first.single().due).isEmpty())
        assertTrue(dueReminders(emptyList(), emptySet(), later).isEmpty())
    }

    @Test fun expiredAndCancelledSchedulesDoNotSurfaceAfterIdleOrClockChanges() {
        val meeting = plan(task.put("end_at", "2026-12-13T10:10:00")).single()
        assertEquals(meeting, Reminder.from(meeting.json()))
        assertTrue(dueReminders(listOf(meeting), emptySet(), meeting.due - 1).isEmpty())
        assertTrue(dueReminders(listOf(meeting), emptySet(), meeting.expires).isEmpty())
        val deadline = plan(task.put("start_at", JSONObject.NULL).put("end_at", "2026-12-13T10:00:00")).single()
        assertTrue(dueReminders(listOf(deadline), emptySet(), deadline.start).isEmpty())
        assertTrue(plan(task.put("end_at", "2026-12-13T09:00:00")).isEmpty())
        assertTrue(plan(task.put("end_at", "invalid")).isEmpty())
    }

    @Test fun foregroundRefreshProtectsOutstandingAlarmsButDoesNotBackfillOthers() {
        val active = task.put("end_at", "2026-12-13T10:50:00")
        val old = plan(active).single()
        val armed = setOf(old.key)
        val next = old.due + 25 * 60_000L
        fun refresh(row: JSONObject) = reminderPlan(sequenceOf(row), emptySequence(), emptySet(), 5,
            next, zone, previouslyArmed = armed)
        assertEquals(listOf(old), refresh(active))
        assertTrue(refresh(task.put("id", UUID.randomUUID().toString())).isEmpty())
        assertTrue(refresh(task.put("status", "closed")).isEmpty())
        assertTrue(refresh(task.put("notifications_enabled", false)).isEmpty())
        assertTrue(refresh(task.put("end_at", "2026-12-13T10:15:00")).isEmpty())
        assertTrue(refresh(task.put("start_at", "2026-12-13T10:14:00")).isEmpty())
    }

    @Test fun storedAlertDoesNotContainContentOrSurviveAnIdentityChange() {
        val item = plan(task.put("title", "sensitive-title").put("description", "sensitive-description")).single()
        assertFalse(item.json().toString().contains("sensitive"))
        val owner = Owner("server-and-person", "permissions", 8)
        val row = JSONObject().put("scope", owner.scope).put("generation", owner.generation).put("version", 8)
        assertTrue(owner.matches(row))
        assertFalse(owner.copy(version = 9).matches(row))
        assertFalse(owner.copy(scope = "other-server-or-user").matches(row))
        assertFalse(owner.copy(generation = "revoked").matches(row))
    }
}

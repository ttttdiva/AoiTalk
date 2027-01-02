package com.aoitalk.mobile

import com.aoitalk.mobile.notifications.dueReminders
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.LocalDateTime
import java.time.ZoneId

class GuestReminderTest {
    private val zone = ZoneId.of("Asia/Tokyo")
    private fun at(clock: String) = LocalDateTime.parse("2026-12-15T" + clock).atZone(zone).toInstant().toEpochMilli()
    private fun task(start: String = "2026-12-15 10:00", end: String = "2026-12-15 11:00") =
        requireNotNull(GuestSchedule.parse(start, end, false)).put(
            GuestAlerts().put(JSONObject().put("id","expo-task-123").put("done",false)))

    @Test fun localTasksUseStartOrDeadlineWithFiveMinuteDefault() {
        val planned = guestReminderPlan(JSONArray().put(task()), at("08:00"), zone)
        assertEquals(at("09:55"), planned.single().due)
        assertFalse(planned.single().task.contains("expo-task"))
        assertEquals(at("10:55"),guestReminderPlan(JSONArray().put(task(start="")), at("08:00"), zone).single().due)
    }

    @Test fun completedDisabledDateOnlyAndExpiredTasksNeverNotify() {
        val tasks = JSONArray().put(task().put("done",true)).put(task().put("notifications",false))
            .put(task().put("allDay",true)).put(task().put("startTime","").put("dueTime",""))
        assertTrue(guestReminderPlan(tasks, at("08:00"), zone).isEmpty())
        assertTrue(guestReminderPlan(JSONArray().put(task()),at("11:01"),zone).isEmpty())
    }

    @Test fun guestScheduleSurvivesImportAndDeliveryIsNotReplayed() {
        val old = JSONObject().put("notifications_enabled",1L).put("reminder_offsets","[5,15,5,30]")
        val restored = GuestAlerts.read(old,expo=true).put(task())
        assertEquals(listOf(5,15,30), GuestAlerts.read(restored).offsets)
        val tasks = JSONArray().put(restored)
        val original = guestReminderPlan(tasks,at("08:00"),zone)
        assertEquals(listOf(at("09:30"),at("09:45"),at("09:55")),original.map { it.due })
        val late = guestReminderPlan(tasks,at("09:46"),zone,original.map { it.key }.toSet())
        val delivered = dueReminders(late,emptySet(),at("09:46"))
        assertEquals(15,delivered.single().offset)
        assertTrue(dueReminders(late, setOf(delivered.single().key), at("09:46")).isEmpty())
        assertFalse(GuestAlerts.read(old.put("notifications_enabled",0),expo=true).enabled)
        assertFalse(GuestAlerts.read(JSONObject()).enabled)
    }
}

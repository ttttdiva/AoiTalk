package com.aoitalk.mobile

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.time.Instant
import java.time.LocalDate
import java.time.YearMonth
import java.time.ZoneId

class MobilePeriodsTest {
    private val tokyo = ZoneId.of("Asia/Tokyo")
    private val date = LocalDate.of(2026, 12, 15)

    @Test fun projectIsNarrowerThanSpaceAndDeletedItemsStayExcluded() {
        val project = mobilePeriodFilter("p", "s")
        assertEquals(mapOf("project_id" to "p"), project)
        val row = JSONObject().put("project_id", "p")
        assertTrue(periodRowMatches(row, project))
        assertFalse(periodRowMatches(row, mobilePeriodFilter(null, "s")))
        assertTrue(periodRowMatches(row.put("space_id", "s"), mobilePeriodFilter(null, "s")))
        assertFalse(periodRowMatches(row.put("project_id", "other"), project))
        assertFalse(periodRowMatches(row.put("deleted_at", "yesterday"), emptyMap()))
    }

    @Test fun monthStartsOnSundayAndMidnightBelongsToThePreviousDay() {
        val task = JSONObject().put("id", "t").put("start_at", "2026-11-29T10:00:00")
            .put("end_at", "2026-12-02T00:00:00").put("all_day", false)
        val days = monthIndex(YearMonth.of(2026,12), listOf(task))
        assertEquals(listOf("2026-11-29", "2026-11-30", "2026-12-01"), days.keys.map { it.toString() })
        val allDay = monthIndex(YearMonth.of(2026,12), listOf(task.put("all_day", true)))
        assertTrue(LocalDate.of(2026,12,2) in allDay)
    }

    @Test fun moveOnlyTheSelectedOccurrenceAndKeepOriginalIdentity() {
        val task = JSONObject().put("start_at", "2026-12-11T23:14:12.123456")
            .put("end_at", "2026-12-12T01:14:12.123456").put("occurrence", true)
            .put("original_start_at", "2026-12-09T10:00:00")
        val payload = calendarMove(task, date)
        assertEquals("single", payload.getString("mode"))
        assertEquals("2026-12-09T10:00:00", payload.getString("original_start_at"))
        assertEquals("2026-12-15T23:14:12.123456", payload.getString("start_at"))
        assertEquals("2026-12-16T01:14:12.123456", payload.getString("end_at"))
        val deadline = calendarMove(JSONObject().put("end_at", "2026-11-05"), date)
        assertEquals("2026-12-15", deadline.getString("end_at"))
        assertFalse(deadline.has("start_at"))
    }

    @Test fun reportBoundsUseExplicitOffsetsAndStopBeforeTomorrow() {
        val range = reportBounds(date.minusDays(6), date, tokyo)
        assertEquals("2026-12-08T15:00:00Z", range["date_from"])
        assertEquals("2026-12-15T14:59:59.999Z", range["date_to"])
        assertThrows(IllegalArgumentException::class.java) { reportBounds(date, date.minusDays(1), tokyo) }
    }

    @Test fun updatingANotePreservesTheOriginalInstantAndFractionalSeconds() {
        val row = JSONObject().put("started_at", "2026-12-15T10:00:23.123456+09:00")
            .put("ended_at", "2026-12-15T02:00:24Z")
        val changes = timerChanges(row, "2026-12-15 10:00", "2026-12-15 11:00", "更新", tokyo)
        assertEquals(1, changes.length())
        assertEquals("更新", changes.getString("note"))
        val move = timerChanges(row, "2026-12-15 10:00", "2026-12-15 12:00", "更新", tokyo)
        assertFalse(move.has("started_at"))
        assertEquals("2026-12-15T03:00:00Z", move.getString("ended_at"))
    }

    @Test fun clockRetainsSecondsAcrossMinuteAndHourBoundaries() {
        assertEquals("0:00", timerClock(0))
        assertEquals("1:05", timerClock(65))
        assertEquals("27:03:01", timerClock(27 * 3600L + 181))
    }

    @Test fun runningTimersNeverAcquireAnEndFromAnEdit() {
        val row = JSONObject().put("started_at", "2026-12-15T10:00:00+09:00")
        val update = timerChanges(row, "2026-12-15 10:15", "2026-12-15 12:00", "", tokyo)
        assertFalse(update.has("ended_at"))
        assertEquals(60L, elapsedSeconds(row, Instant.parse("2026-12-15T01:01:00Z")))
        assertEquals(0L, elapsedSeconds(row, Instant.parse("2026-12-15T00:00:00Z")))
    }

    @Test fun reversedAndNonexistentLocalTimesAreRejected() {
        assertThrows(IllegalArgumentException::class.java) {
            timerChanges(null, "2026-12-15 11:00", "2026-12-15 10:00", "", tokyo)
        }
        assertNull(timerInstant("2026-03-08 02:30", ZoneId.of("America/New_York")))
        assertNull(timerInstant("2026-02-29 11:15", tokyo))
    }
}

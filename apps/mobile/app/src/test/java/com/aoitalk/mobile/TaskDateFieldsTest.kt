package com.aoitalk.mobile

import java.time.LocalDateTime
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class TaskDateFieldsTest {
    private val now = LocalDateTime.of(2026, 12, 15, 11, 0)

    @Test fun hiddenFutureRowsOfferOnlyMatchesWithoutResettingOtherFilters() {
        val rows = List(2139) { i ->
            JSONObject().put("id", i.toString()).put("start_at", "2026-12-16T09:00:00")
                .put("status", if (i == 0) "in_progress" else "todo")
        }
        val filters = TaskFilters()
        val (visible, hidden) = visibleTaskRows(rows, filters, now)
        assertTrue(visible.isEmpty())
        assertEquals(2139, hidden)
        assertEquals(1, visibleTaskRows(rows, filters.copy(status = "in_progress"), now).second)
        assertEquals(0, visibleTaskRows(rows, filters.copy(status = "on_hold"), now).second)
        assertEquals(2139, visibleTaskRows(rows, filters.copy(future = true), now).first.size)
    }

    private fun confirmUnchanged(rrule: String): String? {
        val parsed = parseRrule(rrule)
        val frequency = parsed.frequency.ifEmpty { RECURRENCE_KEEP }
        return buildRrule(frequency, parsed.interval, parsed.weekdays, rrule)
    }

    @Test fun confirmingUnchangedRecurrenceKeepsEveryParameter() {
        for (rrule in listOf(
            "FREQ=MONTHLY;BYMONTHDAY=15",
            "FREQ=MONTHLY;BYDAY=2MO",
            "FREQ=DAILY;COUNT=10",
            "FREQ=WEEKLY;BYDAY=FR,MO;UNTIL=20271231T000000Z",
            "FREQ=YEARLY;BYMONTH=3;BYMONTHDAY=1",
            "FREQ=HOURLY;INTERVAL=6",
        )) assertEquals(rrule, confirmUnchanged(rrule))
    }

    @Test fun editingIntervalOrWeekdaysCarriesUninterpretedParameters() {
        assertEquals("FREQ=MONTHLY;INTERVAL=2;BYMONTHDAY=15;COUNT=10",
            buildRrule("MONTHLY", 2, emptySet(), "FREQ=MONTHLY;BYMONTHDAY=15;COUNT=10"))
        assertEquals("FREQ=MONTHLY;INTERVAL=3;BYDAY=2MO;UNTIL=20271231T000000Z",
            buildRrule("MONTHLY", 3, emptySet(), "FREQ=MONTHLY;BYDAY=2MO;UNTIL=20271231T000000Z"))
        assertEquals("FREQ=WEEKLY;BYDAY=TU;COUNT=5;WKST=SU",
            buildRrule("WEEKLY", 1, setOf("TU"), "FREQ=WEEKLY;BYDAY=MO;COUNT=5;WKST=SU"))
        assertEquals("FREQ=DAILY;INTERVAL=2;BYDAY=MO,TU,WE,TH,FR",
            buildRrule("DAILY", 2, setOf("MO", "TU", "WE", "TH", "FR"), "FREQ=DAILY;BYDAY=MO,TU,WE,TH,FR"))
    }

    @Test fun changingFrequencyKeepsOnlyTheEndCondition() {
        assertEquals("FREQ=DAILY;COUNT=10",
            buildRrule("DAILY", 1, emptySet(), "FREQ=MONTHLY;BYMONTHDAY=15;COUNT=10"))
        assertEquals("FREQ=WEEKLY;BYDAY=WE;UNTIL=20271231T000000Z",
            buildRrule("WEEKLY", 1, setOf("WE"), "FREQ=MONTHLY;BYDAY=2MO;UNTIL=20271231T000000Z"))
        assertEquals("FREQ=DAILY;COUNT=3", buildRrule("DAILY", 1, emptySet(), "FREQ=HOURLY;COUNT=3"))
        assertNull(buildRrule("", 1, emptySet(), "FREQ=HOURLY"))
    }

    @Test fun pickerKeepsMinutesUntilTheStepperIsUsed() {
        val (date, time) = parseLocalDateAndTime("2026-12-22 10:07")
        assertEquals("2026-12-22 10:07", formatWallClock(date, time, false))
        assertEquals(10, stepMinute(7, up = true))
        assertEquals(5, stepMinute(7, up = false))
        assertEquals(0, stepMinute(5, up = false))
        assertEquals(55, stepMinute(0, up = false))
        assertEquals(0, stepMinute(58, up = true))
    }

    @Test fun notificationAndTagDraftSurvivesRoundTripWithoutRewritingExistingRules() {
        val draft = TaskExtras(notifications = false, offsets = listOf(5, 17), tags = listOf("tag"),
            frequency = "WEEKLY", interval = "2")
        val restored = TaskExtras.read(JSONObject(draft.draft().toString()))
        assertEquals(draft, restored)
        val fields = JSONObject().put("start_at", "2026-12-15T09:00").put("end_at", "2026-12-15T10:00")
        restored.fields(fields, null)
        assertEquals("FREQ=WEEKLY;INTERVAL=2", fields.getString("recurrence_rrule"))
        assertEquals("tag", fields.getJSONArray("tag_ids").getString(0))
        assertFalse(fields.getBoolean("notifications_enabled"))
        val task = JSONObject().put("reminder_offsets", JSONArray().put(5).put(17)).put("notifications_enabled", false)
        val patch = JSONObject()
        restored.fields(patch, task)
        assertEquals(0, patch.length())
    }

    @Test fun parseRecurrenceConfigReadsWebUiAlignedFields() {
        val rule = JSONObject()
            .put("rrule", "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,FR")
            .put("trigger_status", "closed")
            .put("reset_status_to", "in_progress")
            .put("create_new", true)
            .put("recur_forever", false)
            .put("end_count", 5)
            .put("end_date", "2027-03-31T23:59:59")
            .put("skip_weekend", true)
            .put("skip_holiday", true)
            .put("skip_mode", "omit")

        val cfg = parseRecurrenceConfig(rule, "")
        assertEquals("FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,FR", cfg.rrule)
        assertEquals("closed", cfg.triggerStatus)
        assertEquals("in_progress", cfg.resetStatusTo)
        assertTrue(cfg.createNew)
        assertFalse(cfg.recurForever)
        assertEquals(5, cfg.endCount)
        assertEquals("2027-03-31", cfg.endDate)
        assertTrue(cfg.skipWeekend)
        assertTrue(cfg.skipHoliday)
        assertEquals("omit", cfg.skipMode)
    }

    @Test fun parseRecurrenceConfigDefaultsWhenNull() {
        val cfg = parseRecurrenceConfig(null, "FREQ=DAILY")
        assertEquals("FREQ=DAILY", cfg.rrule)
        assertEquals("closed", cfg.triggerStatus)
        assertEquals("open", cfg.resetStatusTo)
        assertFalse(cfg.createNew)
        assertTrue(cfg.recurForever)
        assertNull(cfg.endCount)
        assertNull(cfg.endDate)
        assertFalse(cfg.skipWeekend)
        assertFalse(cfg.skipHoliday)
        assertEquals("shift_forward", cfg.skipMode)
    }
}

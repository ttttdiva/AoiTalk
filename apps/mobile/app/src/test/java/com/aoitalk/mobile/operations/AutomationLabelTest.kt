package com.aoitalk.mobile.operations

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Test

class AutomationLabelTest {
    private fun row(trigger: String) = JSONObject().put("trigger", JSONObject(trigger))

    @Test
    fun intervalsReadAsHoursAndDays() {
        assertEquals(listOf("2日ごと", "1時間ごと", "90分ごと", "一定間隔"),
            listOf("2880", "60", "90", "0").map(::intervalLabel))
    }

    @Test
    fun deviceZoneIsOmittedAndOtherZonesAndWindowsAreShown() {
        val weekly = row("""{"kind":"schedule","mode":"weekly","weekdays":[4,0,2],"time":"09:30",
            "timezone":"Asia/Tokyo","window_start":"08:00","window_end":"18:00"}""")
        assertEquals("毎週 月・水・金 09:30  ·  08:00〜18:00のみ", triggerLabel(weekly, "Asia/Tokyo"))
        val monthly = row("""{"kind":"schedule","mode":"monthly","month_day":-1,"time":"17:00","timezone":"Asia/Tokyo"}""")
        assertEquals("毎月 末日 17:00  ·  Asia/Tokyo", triggerLabel(monthly, "UTC"))
        val interval = row("""{"kind":"schedule","mode":"interval","interval_minutes":1440,"timezone":"Asia/Tokyo",
            "window_start":null,"window_end":null}""")
        assertEquals("1日ごと", triggerLabel(interval, "Asia/Tokyo"))
        assertEquals("1日ごと", triggerLabel(interval, "UTC"))
        val once = row("""{"kind":"schedule","mode":"once","at":"2027-03-01T10:00:00+09:00","timezone":"Asia/Tokyo"}""")
        assertEquals("一度のみ 2027/03/01 10:00  ·  Asia/Tokyo", triggerLabel(once, "UTC"))
    }
}

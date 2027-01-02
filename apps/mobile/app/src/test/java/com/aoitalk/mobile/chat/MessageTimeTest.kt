package com.aoitalk.mobile.chat

import org.junit.Assert.assertEquals
import org.junit.Test
import java.time.Instant
import java.time.ZoneId

class MessageTimeTest {
    private val tokyo = ZoneId.of("Asia/Tokyo")
    // 2026-12-19 17:49 JST
    private val now = Instant.parse("2026-12-19T08:49:00Z")

    @Test fun todayShowsClockOnly() {
        assertEquals("11:49", messageTime("2026-12-19T02:49:00Z", tokyo, now))
    }

    @Test fun naiveTimestampIsUtcNotLocal() {
        // Stored created_at values are naive UTC; 02:49 UTC is 11:49 in Tokyo.
        assertEquals("11:49", messageTime("2026-12-19T02:49:00", tokyo, now))
        assertEquals("11:49", messageTime("2026-12-19T02:49:00.123456", tokyo, now))
    }

    @Test fun offsetTimestampIsConverted() {
        assertEquals("11:49", messageTime("2026-12-19T11:49:00+09:00", tokyo, now))
        assertEquals("02:49", messageTime("2026-12-19T02:49:00Z", ZoneId.of("UTC"), now))
    }

    @Test fun otherDayKeepsDateAndTime() {
        assertEquals("12/18 11:49", messageTime("2026-12-18T02:49:00Z", tokyo, now))
    }

    @Test fun otherYearKeepsYear() {
        assertEquals("2025/12/18 11:49", messageTime("2025-12-18T02:49:00Z", tokyo, now))
    }

    @Test fun missingOrInvalidShowsNothing() {
        assertEquals("", messageTime(null, tokyo, now))
        assertEquals("", messageTime("", tokyo, now))
        assertEquals("", messageTime("not-a-time", tokyo, now))
    }
}

package com.aoitalk.mobile.work

import com.aoitalk.mobile.R
import java.time.ZonedDateTime
import org.junit.Assert.assertEquals
import org.junit.Test

class FaceAndTimeTest {
    private val now = ZonedDateTime.parse("2026-12-30T07:57:00+09:00[Asia/Tokyo]")

    @Test fun messageAndListUseLocalTime() {
        val at = now.minusMinutes(3)
        assertEquals("7:54", workStamp(at, now))
        assertEquals("今日", workStamp(at, now, day = true))
        assertEquals("7:56", workStamp(now.minusSeconds(59), now))
        assertEquals("6:57", workStamp(now.minusHours(1), now))
        assertEquals("7:58", workStamp(now.plusMinutes(1), now))
    }

    @Test fun yesterdayFollowsLocalMidnightEvenAcrossNewYear() {
        val newYear = now.plusDays(2).withHour(0).withMinute(0)
        assertEquals("昨日", workStamp(newYear.minusSeconds(1), newYear))
        assertEquals("昨日", workStamp(now.minusDays(1), now))
        assertEquals("12/28", workStamp(now.minusDays(2), now))
        assertEquals("2025/12/30", workStamp(now.minusYears(1), now))
    }

    @Test fun useProviderBeforeHandleAndNeverInventAnUnknownBrand() {
        assertEquals(R.drawable.provider_aoitalk, providerMark("AoiDots", "codex-cli"))
        assertEquals(R.drawable.provider_codex, providerMark("Codex", ""))
        assertEquals(R.drawable.provider_antigravity, providerMark("Antigravity", ""))
        assertEquals(R.drawable.provider_claudecode, providerMark("Claude2", "claude-cli"))
        assertEquals(R.drawable.provider_claude, providerMark("Sonnet", "anthropic"))
        assertEquals(R.drawable.provider_unknown, providerMark("Codex2", "unknown"))
    }
}

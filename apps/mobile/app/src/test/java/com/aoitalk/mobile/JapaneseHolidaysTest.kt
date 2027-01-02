package com.aoitalk.mobile

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.LocalDate

class JapaneseHolidaysTest {

    @Test
    fun fixedAndHappyMondayHolidays2026() {
        assertEquals("元日", JapaneseHolidays.holidayName(LocalDate.of(2026, 1, 1)))
        assertEquals("成人の日", JapaneseHolidays.holidayName(LocalDate.of(2026, 1, 12)))
        assertEquals("建国記念の日", JapaneseHolidays.holidayName(LocalDate.of(2026, 2, 11)))
        assertEquals("天皇誕生日", JapaneseHolidays.holidayName(LocalDate.of(2026, 2, 23)))
        assertEquals("春分の日", JapaneseHolidays.holidayName(LocalDate.of(2026, 3, 20)))
        assertEquals("昭和の日", JapaneseHolidays.holidayName(LocalDate.of(2026, 4, 29)))
        assertEquals("憲法記念日", JapaneseHolidays.holidayName(LocalDate.of(2026, 5, 3)))
        assertEquals("みどりの日", JapaneseHolidays.holidayName(LocalDate.of(2026, 5, 4)))
        assertEquals("こどもの日", JapaneseHolidays.holidayName(LocalDate.of(2026, 5, 5)))
        assertEquals("海の日", JapaneseHolidays.holidayName(LocalDate.of(2026, 7, 20)))
        assertEquals("山の日", JapaneseHolidays.holidayName(LocalDate.of(2026, 8, 11)))
        assertEquals("敬老の日", JapaneseHolidays.holidayName(LocalDate.of(2026, 9, 21)))
        assertEquals("秋分の日", JapaneseHolidays.holidayName(LocalDate.of(2026, 9, 23)))
        assertEquals("スポーツの日", JapaneseHolidays.holidayName(LocalDate.of(2026, 10, 12)))
        assertEquals("文化の日", JapaneseHolidays.holidayName(LocalDate.of(2026, 11, 3)))
        assertEquals("勤労感謝の日", JapaneseHolidays.holidayName(LocalDate.of(2026, 11, 23)))
    }

    @Test
    fun substituteHolidaysIncludeSingleSundayAndGoldenWeekMultiDayShift() {
        // 2026-05-03 (憲法記念日) is Sunday -> 5/4 みどりの日, 5/5 こどもの日 -> 振替休日 shifts to 2026-05-06 (Wed)
        assertEquals("振替休日", JapaneseHolidays.holidayName(LocalDate.of(2026, 5, 6)))
        // 2025-02-23 (天皇誕生日) is Sunday -> 振替休日 on 2025-02-24 (Mon)
        assertEquals("振替休日", JapaneseHolidays.holidayName(LocalDate.of(2025, 2, 24)))
        // 2025-11-23 (勤労感謝の日) is Sunday -> 振替休日 on 2025-11-24 (Mon)
        assertEquals("振替休日", JapaneseHolidays.holidayName(LocalDate.of(2025, 11, 24)))
        // 2027-03-21 (春分の日) is Sunday -> 振替休日 on 2027-03-22 (Mon)
        assertEquals("振替休日", JapaneseHolidays.holidayName(LocalDate.of(2027, 3, 22)))
        // 2028-05-03 is Wed, 5/4 Thu, 5/5 Fri -> no substitute holiday on 5/6
        assertNull(JapaneseHolidays.holidayName(LocalDate.of(2028, 5, 6)))
    }

    @Test
    fun citizensHolidaysBetweenTwoNationalHolidays() {
        // 2026: 9/21 敬老の日 (Mon), 9/23 秋分の日 (Wed) -> 9/22 (Tue) is 国民の休日
        assertEquals("国民の休日", JapaneseHolidays.holidayName(LocalDate.of(2026, 9, 22)))
        // 2032: 9/20 敬老の日 (Mon), 9/22 秋分の日 (Wed) -> 9/21 (Tue) is 国民の休日
        assertEquals("国民の休日", JapaneseHolidays.holidayName(LocalDate.of(2032, 9, 21)))
        // 2037: 9/21 敬老の日 (Mon), 9/23 秋分の日 (Wed) -> 9/22 (Tue) is 国民の休日
        assertEquals("国民の休日", JapaneseHolidays.holidayName(LocalDate.of(2037, 9, 22)))
        // 2025: 9/15 敬老の日, 9/23 秋分の日 -> not sandwiched
        assertNull(JapaneseHolidays.holidayName(LocalDate.of(2025, 9, 22)))
    }

    @Test
    fun equinoxesCalculatedDynamicallyAcrossYears() {
        // Known official Vernal Equinox dates
        assertEquals("春分の日", JapaneseHolidays.holidayName(LocalDate.of(2024, 3, 20)))
        assertEquals("春分の日", JapaneseHolidays.holidayName(LocalDate.of(2025, 3, 20)))
        assertEquals("春分の日", JapaneseHolidays.holidayName(LocalDate.of(2026, 3, 20)))
        assertEquals("春分の日", JapaneseHolidays.holidayName(LocalDate.of(2027, 3, 21)))
        assertEquals("春分の日", JapaneseHolidays.holidayName(LocalDate.of(2030, 3, 20)))
        // Known official Autumnal Equinox dates
        assertEquals("秋分の日", JapaneseHolidays.holidayName(LocalDate.of(2024, 9, 22)))
        assertEquals("秋分の日", JapaneseHolidays.holidayName(LocalDate.of(2025, 9, 23)))
        assertEquals("秋分の日", JapaneseHolidays.holidayName(LocalDate.of(2026, 9, 23)))
        assertEquals("秋分の日", JapaneseHolidays.holidayName(LocalDate.of(2027, 9, 23)))
        assertEquals("秋分の日", JapaneseHolidays.holidayName(LocalDate.of(2028, 9, 22)))
        // Future year sanity check (not hardcoded to a single year)
        val holidays2040 = JapaneseHolidays.holidaysForYear(2040)
        assertTrue(holidays2040.values.contains("春分の日"))
        assertTrue(holidays2040.values.contains("秋分の日"))
        assertEquals("元日", holidays2040[LocalDate.of(2040, 1, 1)])
    }

    @Test
    fun olympicSpecialYears2020And2021() {
        assertEquals("海の日", JapaneseHolidays.holidayName(LocalDate.of(2020, 7, 23)))
        assertEquals("スポーツの日", JapaneseHolidays.holidayName(LocalDate.of(2020, 7, 24)))
        assertEquals("山の日", JapaneseHolidays.holidayName(LocalDate.of(2020, 8, 10)))
        assertNull(JapaneseHolidays.holidayName(LocalDate.of(2020, 10, 12)))

        assertEquals("海の日", JapaneseHolidays.holidayName(LocalDate.of(2021, 7, 22)))
        assertEquals("スポーツの日", JapaneseHolidays.holidayName(LocalDate.of(2021, 7, 23)))
        assertEquals("山の日", JapaneseHolidays.holidayName(LocalDate.of(2021, 8, 8)))
        assertEquals("振替休日", JapaneseHolidays.holidayName(LocalDate.of(2021, 8, 9)))
        assertNull(JapaneseHolidays.holidayName(LocalDate.of(2021, 8, 11)))
    }

    @Test
    fun regularDaysReturnNull() {
        assertNull(JapaneseHolidays.holidayName(LocalDate.of(2026, 1, 2)))
        assertNull(JapaneseHolidays.holidayName(LocalDate.of(2026, 6, 15)))
        assertNull(JapaneseHolidays.holidayName(LocalDate.of(2026, 12, 24)))
        assertNull(JapaneseHolidays.holidayName(LocalDate.of(2026, 12, 25)))
    }
}

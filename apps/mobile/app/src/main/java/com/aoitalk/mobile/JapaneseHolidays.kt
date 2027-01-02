package com.aoitalk.mobile

import java.time.DayOfWeek
import java.time.LocalDate
import java.time.temporal.TemporalAdjusters
import java.util.concurrent.ConcurrentHashMap
import kotlin.math.floor

/**
 * Pure Kotlin calculator for Japanese national holidays under the
 * Act on National Holidays (国民の祝日に関する法律), including:
 * - Fixed-date holidays
 * - Happy Monday holidays
 * - Vernal / Autumnal Equinox Day (astronomical approximation for 1900–2150)
 * - Substitute holidays (振替休日)
 * - Citizens' holidays (国民の休日, e.g. 2026-09-22)
 *
 * Requires no network or sync state.
 */
internal object JapaneseHolidays {
    private val cache = ConcurrentHashMap<Int, Map<LocalDate, String>>()

    fun holidayName(date: LocalDate): String? = holidaysForYear(date.year)[date]

    fun isHoliday(date: LocalDate): Boolean = holidayName(date) != null

    fun holidaysForYear(year: Int): Map<LocalDate, String> =
        cache.computeIfAbsent(year, ::computeYearHolidays)

    private fun computeYearHolidays(year: Int): Map<LocalDate, String> {
        val base = linkedMapOf<LocalDate, String>()

        // 1. Fixed holidays
        base[LocalDate.of(year, 1, 1)] = "元日"
        base[LocalDate.of(year, 2, 11)] = "建国記念の日"
        if (year >= 2020) {
            base[LocalDate.of(year, 2, 23)] = "天皇誕生日"
        } else if (year in 1989..2018) {
            base[LocalDate.of(year, 12, 23)] = "天皇誕生日"
        }
        base[LocalDate.of(year, 4, 29)] = "昭和の日"
        base[LocalDate.of(year, 5, 3)] = "憲法記念日"
        base[LocalDate.of(year, 5, 4)] = "みどりの日"
        base[LocalDate.of(year, 5, 5)] = "こどもの日"
        base[LocalDate.of(year, 11, 3)] = "文化の日"
        base[LocalDate.of(year, 11, 23)] = "勤労感謝の日"

        // 2. Happy Monday & Olympic special-law holidays (2020, 2021)
        base[nthMonday(year, 1, 2)] = "成人の日"
        when (year) {
            2020 -> {
                base[LocalDate.of(2020, 7, 23)] = "海の日"
                base[LocalDate.of(2020, 7, 24)] = "スポーツの日"
                base[LocalDate.of(2020, 8, 10)] = "山の日"
            }
            2021 -> {
                base[LocalDate.of(2021, 7, 22)] = "海の日"
                base[LocalDate.of(2021, 7, 23)] = "スポーツの日"
                base[LocalDate.of(2021, 8, 8)] = "山の日"
            }
            else -> {
                base[nthMonday(year, 7, 3)] = "海の日"
                if (year >= 2016) {
                    base[LocalDate.of(year, 8, 11)] = "山の日"
                }
                base[nthMonday(year, 10, 2)] = "スポーツの日"
            }
        }
        base[nthMonday(year, 9, 3)] = "敬老の日"

        // 3. Vernal & Autumnal Equinox Day
        vernalEquinoxDay(year)?.let { day ->
            base[LocalDate.of(year, 3, day)] = "春分の日"
        }
        autumnalEquinoxDay(year)?.let { day ->
            base[LocalDate.of(year, 9, day)] = "秋分の日"
        }

        // 4. Substitute holidays (振替休日):
        // When a national holiday falls on Sunday, the next day that is not
        // itself a national holiday becomes a substitute holiday.
        val all = linkedMapOf<LocalDate, String>()
        all.putAll(base)
        for (holidayDate in base.keys.sorted()) {
            if (holidayDate.dayOfWeek == DayOfWeek.SUNDAY) {
                var sub = holidayDate.plusDays(1)
                while (sub in base) {
                    sub = sub.plusDays(1)
                }
                if (sub.year == year && sub !in all) {
                    all[sub] = "振替休日"
                }
            }
        }

        // 5. Citizens' holidays (国民の休日):
        // A day sandwiched between two national holidays (and not itself a
        // national holiday or substitute holiday) becomes a citizens' holiday.
        val sortedBase = base.keys.sorted()
        for (i in 0 until sortedBase.size - 1) {
            val prev = sortedBase[i]
            val next = sortedBase[i + 1]
            if (prev.plusDays(2) == next) {
                val between = prev.plusDays(1)
                if (between !in all) {
                    all[between] = "国民の休日"
                }
            }
        }

        return all.toSortedMap()
    }

    private fun nthMonday(year: Int, month: Int, n: Int): LocalDate =
        LocalDate.of(year, month, 1).with(TemporalAdjusters.dayOfWeekInMonth(n, DayOfWeek.MONDAY))

    internal fun vernalEquinoxDay(year: Int): Int? = when (year) {
        in 1900..1979 -> floor(20.8357 + 0.242194 * (year - 1980) - floor((year - 1983) / 4.0)).toInt()
        in 1980..2099 -> floor(20.8431 + 0.242194 * (year - 1980) - floor((year - 1980) / 4.0)).toInt()
        in 2100..2150 -> floor(21.8510 + 0.242194 * (year - 1980) - floor((year - 1980) / 4.0)).toInt()
        else -> null
    }

    internal fun autumnalEquinoxDay(year: Int): Int? = when (year) {
        in 1900..1979 -> floor(23.2588 + 0.242194 * (year - 1980) - floor((year - 1983) / 4.0)).toInt()
        in 1980..2099 -> floor(23.2488 + 0.242194 * (year - 1980) - floor((year - 1980) / 4.0)).toInt()
        in 2100..2150 -> floor(24.2488 + 0.242194 * (year - 1980) - floor((year - 1980) / 4.0)).toInt()
        else -> null
    }
}

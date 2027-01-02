package com.aoitalk.mobile

import java.time.YearMonth
import org.junit.Assert.*
import org.junit.Test

class TabStateTest {
    @Test fun returningToAnotherTabReusesTheSameRowsUntilReplaced() {
        val session = WorkspaceScreenState()
        val rows = session.localCatalog
        val old = org.json.JSONObject().put("files", "before") to false
        val key = listOf("user", 1L, "device")
        rows.store(key, old, "version", now = 100)
        assertTrue(rows.fresh(key, "version", now = 101))
        assertFalse(rows.fresh(key, "version", now = 30_000_000_100))
        assertFalse(rows.fresh(key, "new-version", now = 102))
        assertSame(old, rows.read(key))
        rows.invalidate()
        assertFalse(rows.fresh(key, "version", now = 103))
        assertSame(old, rows.read(key))
        val new = org.json.JSONObject().put("files", "after") to false
        rows.store(key, new, "new-version", now = 104)
        assertSame(new, rows.read(key))
        assertNull(rows.read(listOf("user", 2L, "device")))
        assertNull(rows.read(listOf("user", 1L, "another-folder")))
        assertNull(WorkspaceScreenState().localCatalog.read(key))
        rows.clear()
        assertNull(rows.read(key))
    }

    @Test fun nextPageCannotReplaceNewerDataOrExtendFreshness() {
        val slot = TabSlot<List<Int>>()
        val first = listOf(1)
        val second = listOf(1, 2)
        slot.store("scope", first, now = 0)
        slot.extend(first, second)
        assertSame(second, slot.read("scope"))
        assertFalse(slot.fresh("scope", null, now = 30_000_000_000L))
        slot.store("scope", listOf(3))
        slot.extend(second, listOf(1, 2, 4))
        assertEquals(listOf(3), slot.read("scope"))
    }

    @Test fun selectedDateAndFiltersSurviveSwitchesWithinOneSession() {
        val session = WorkspaceScreenState()
        val key = listOf("project", "space", 1L)
        val options = TaskTabOptions()
        options.filters.value = TaskFilters(future = true)
        options.query.value = "会議"
        session.taskOptions.store(key, options)
        session.calendar.date.value = "2027-01-23"
        assertEquals("会議", session.taskOptions.read(key)?.query?.value)
        assertTrue(session.taskOptions.read(key)!!.filters.value.future)
        assertEquals("2027-01-23", session.calendar.date.value)
        assertNull(session.taskOptions.read(listOf("other", "space", 1L)))
        assertNull(WorkspaceScreenState().taskOptions.read(key))
    }

    @Test fun calendarShowsAnExpiredMonthWhileRevalidatingButNeverSharesSessions() {
        val month = YearMonth.of(2027, 1)
        val cache = WorkspaceScreenState().calendar
        val day = month.atDay(5)
        fun entries(title: String) = mapOf(day to listOf(org.json.JSONObject().put("title", title)))
        val snapshot = CalendarSnapshot(month, entries("更新前"), false, 42L, 1_000L, 3)
        cache.put("month", snapshot)
        assertTrue(snapshot.isFresh(42, 3, true, null, 30_999))
        assertFalse(snapshot.isFresh(42, 3, true, null, 31_000))
        assertFalse(snapshot.isFresh(42, 4, true, null, 1_001))
        assertFalse(snapshot.isFresh(42, 3, true, 1_001, 1_002))
        assertFalse(snapshot.isFresh(43, 3, true, null, 1_001))
        assertFalse(snapshot.copy(offline = true).isFresh(42, 3, true, null, 1_001))
        assertSame(snapshot, cache.get("month"))
        // The pending refresh does not evict the existing visible appointments.
        assertEquals("更新前", cache.get("month")!!.entries.getValue(day).single().getString("title"))
        cache.put("month", snapshot.copy(entries = entries("更新後"), fetchedAt = 32_000L))
        assertEquals("更新後", cache.get("month")!!.entries.getValue(day).single().getString("title"))
        assertNull(WorkspaceScreenState().calendar.get("month"))
        cache.remove("month")
        assertNull(cache.get("month"))
    }
}

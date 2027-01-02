package com.aoitalk.mobile

import java.time.LocalDate
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class TaskScopeCountsTest {
    private val day = LocalDate.parse("2026-12-31")

    @Test fun countsUseOneUnscopedQueryWithTheListDefaults() {
        val query = TaskCountRequest(TaskFilters(), "予定").parameters(day)
        assertEquals(setOf("projection", "counts", "limit", "unfinished", "hide_future", "search", "day", "rules"), query.keys)
        assertEquals("compact", query["projection"])
        assertEquals("true", query["counts"])
        assertEquals("1", query["limit"])
        assertEquals("true", query["unfinished"])
        assertEquals("true", query["hide_future"])
        assertEquals("予定", query["search"])
        val conditions = JSONObject(query.getValue("rules"))
        assertEquals("and", conditions.getString("logic"))
        val excluded = conditions.getJSONArray("excluded_statuses")
        assertEquals(closedStates + "waiting_next_occurrence", (0 until excluded.length()).map { excluded.getString(it) }.toSet())
    }

    @Test fun statusIsSeparateFromTheDateAlternativesAndInclusiveBoundsSpanYears() {
        val filters = TaskFilters(status = "open", future = true, overdue = true, any = true,
            rules = listOf(TaskDateRule(), TaskDateRule("start_at", "afterOrOn", "tomorrow"),
                TaskDateRule("end_at", "unset")))
        val query = TaskCountRequest(filters, "").parameters(day)
        assertFalse(query.containsKey("hide_future"))
        assertFalse(query.containsKey("search"))
        assertEquals("true", query["overdue"])
        val conditions = JSONObject(query.getValue("rules"))
        assertEquals("or", conditions.getString("logic"))
        assertEquals("""["open","todo"]""", conditions.getJSONArray("statuses").toString())
        val rules = conditions.getJSONArray("rules")
        assertEquals("before", rules.getJSONObject(0).getString("op"))
        assertEquals("2027-01-01", rules.getJSONObject(0).getString("value"))
        assertEquals("after", rules.getJSONObject(1).getString("op"))
        assertEquals("2026-12-31", rules.getJSONObject(1).getString("value"))
        assertEquals("is_not_set", rules.getJSONObject(2).getString("op"))
    }

    @Test fun includingCompletedDoesNotRestrictEffectiveStatus() {
        val query = TaskCountRequest(TaskFilters(status = "including"), "").parameters(day)
        assertFalse(query.containsKey("unfinished"))
        val conditions = JSONObject(query.getValue("rules"))
        assertFalse(conditions.has("statuses"))
        assertFalse(conditions.has("excluded_statuses"))
    }

    @Test fun useServerTotalsAndZeroForAbsentGroupsWithoutSummingNestedRows() {
        val counts = TaskScopeCounts(JSONObject(
            """{"total":8,"spaces":{"s":5,"other":2},"projects":{"p":3,"q":2,"r":2,"ungrouped":1}}"""))
        assertEquals(8, counts.total)
        assertEquals(5, counts.space("s"))
        assertEquals(2, counts.space("other"))
        assertEquals(3, counts.project("p"))
        assertEquals(0, counts.project("empty"))
        assertEquals(0, counts.space("empty"))
    }
}

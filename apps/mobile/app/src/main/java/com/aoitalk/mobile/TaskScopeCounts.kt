package com.aoitalk.mobile

import org.json.JSONArray
import org.json.JSONObject
import java.time.LocalDate

internal data class TaskCountRequest(val filters: TaskFilters, val search: String) {
    fun parameters(day: LocalDate): Map<String, String> = buildMap {
        put("projection", "compact")
        put("counts", "true")
        put("limit", "1")
        if (filters.unfinished) put("unfinished", "true")
        if (!filters.future) put("hide_future", "true")
        if (filters.overdue) put("overdue", "true")
        if (search.isNotEmpty()) put("search", search)
        put("day", day.toString())
        val rules = JSONArray()
        for (rule in filters.rules) {
            val date = rule.boundary(day)
            // The API has strict before/after boundaries. Shift inclusive dates by one day.
            val (op, value) = when (rule.op) {
                "set" -> "is_set" to ""
                "unset" -> "is_not_set" to ""
                "beforeOrOn" -> "before" to date?.plusDays(1)
                "afterOrOn" -> "after" to date?.minusDays(1)
                else -> rule.op to date
            }
            rules.put(JSONObject().put("field", rule.field).put("op", op).put("value", value?.toString().orEmpty()))
        }
        val conditions = JSONObject().put("logic", if (filters.any) "or" else "and").put("rules", rules)
        // Status is always ANDed with the date group, including when dates use OR.
        when (filters.status) {
            "all" -> conditions.put("excluded_statuses", JSONArray(closedStates + "waiting_next_occurrence"))
            "including" -> Unit
            "open" -> conditions.put("statuses", JSONArray(listOf("open", "todo")))
            "closed" -> conditions.put("statuses", JSONArray(closedStates))
            else -> conditions.put("statuses", JSONArray(listOf(filters.status)))
        }
        put("rules", conditions.toString())
    }
}

internal class TaskScopeCounts(response: JSONObject) {
    private val projects = response.getJSONObject("projects")
    private val spaces = response.getJSONObject("spaces")
    val total = response.getInt("total")
    fun project(id: String) = projects.optInt(id, 0)
    fun space(id: String) = spaces.optInt(id, 0)
}

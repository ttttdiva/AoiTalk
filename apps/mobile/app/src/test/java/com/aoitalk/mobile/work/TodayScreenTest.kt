package com.aoitalk.mobile.work

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class TodayScreenTest {
    private fun report(id: Int, vararg kinds: String, mime: String? = null) = Look(JSONObject()
        .put("chat_id", "$id").put("title", "仕事$id").put("summary", "完了しました。").put("at", "now")
        .put("made", JSONArray(kinds.mapIndexed { index, kind ->
            JSONObject().put("id", "$id-$index").put("kind", kind).put("mime", mime)
                .put("title", "成果").put("chat_id", "$id").put("chat_title", "仕事$id")
                .put("key", "k").put("version", 1).put("at", "now")
        })))

    @Test fun firstFiveReportsStayInServerOrderAndRefillAfterReading() {
        val rows = (7 downTo 1).map { report(it) }
        assertTrue(visibleReports(emptyList(), expanded = false).isEmpty())
        assertEquals(rows.take(5), visibleReports(rows, expanded = false))
        assertEquals(rows, visibleReports(rows, expanded = true))
        assertEquals(rows.slice(1..5), visibleReports(rows.drop(1), expanded = false))
        assertEquals(rows.drop(2), visibleReports(rows.drop(2), expanded = false))
    }

    @Test fun plainReportsKeepOneRowWhileVisualResultsHavePreviews() {
        assertFalse(report(1).needsPreview())
        assertFalse(report(2, "file", "doc", "link").needsPreview())
        assertTrue(report(3, "file", "diff").needsPreview())
        assertTrue(report(4, "screen").needsPreview())
        assertTrue(report(5, "image").needsPreview())
        assertTrue(report(6, "file", mime = "image/png").needsPreview())
    }
}

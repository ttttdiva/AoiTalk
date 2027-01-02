package com.aoitalk.mobile.work

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class WorkNoticesTest {
    private fun line(id: Int, kind: String, text: String = "担当を選び直します。", by: String = "note") =
        ChatMessage(JSONObject().put("id", "$id").put("kind", kind).put("text", text).put("at", "")
            .put("by", by).put("run_id", "turn-$id"))

    @Test fun consecutiveNoticesKeepEveryInterruptedTurnAndRespectUnread() {
        val messages = List(4) { line(it, "note") }
        val all = timelineRows(messages, null)
        assertEquals(listOf(0..3), all)
        assertEquals(listOf("turn-0", "turn-1", "turn-2", "turn-3"), all.single().map { messages[it].runId })
        assertEquals(listOf(0..1, 2..3), timelineRows(messages, "1"))
    }

    @Test fun repeatedQuestionUsesOneRowWithoutCombiningOtherReplies() {
        val ask = line(1, "ask", "何部ですか？", "a")
        val answer = line(2, "say", "何部ですか？", "a")
        assertEquals(listOf(0..1), timelineRows(listOf(ask, answer), null))
        assertEquals(listOf(0..0, 1..1), timelineRows(listOf(ask, answer), ask.id))
        assertEquals(listOf(0..0, 1..1), timelineRows(listOf(ask, line(3, "say", ask.text, "b")), null))
    }

    @Test fun ordinarySpeechAndDistinctNoticesAreNeverCollapsedTogether() {
        val messages = listOf(line(0, "note"), line(1, "say"), line(2, "say"),
            line(3, "note"), line(4, "note", by = "other"), line(5, "note", "再開します。"))
        assertEquals(messages.indices.map { it..it }, timelineRows(messages, null))
        assertTrue(timelineRows(emptyList(), null).isEmpty())
    }

    @Test fun migratedRecordsFoldAcrossAuthorsWithoutLosingDeepLinks() {
        val messages = listOf(line(0, "say"), line(1, "record", "長い文".repeat(15000)),
            line(2, "record", "作業の記録", "次の人"), line(3, "note"), line(4, "record"))
        val rows = timelineRows(messages, null)
        assertEquals(listOf(0..0, 1..2, 3..3, 4..4), rows)
        assertEquals(1, rows.indexOfFirst { 2 in it })
    }

    @Test fun missingFolderIsOptionalAndItsAnswerIsSentAsText() {
        val json = JSONObject("""{"id":"a","chat_id":"c","chat_title":"題","kind":"text","question":"選び直してください","state":"open","version":2,"at":""}""")
        assertNull(Ask(json).folder)
        val ask = Ask(json.put("folder", "前の場所"))
        assertEquals("前の場所", ask.folder)
        assertEquals("新しい場所", AskAnswer(ask.version, text = "新しい場所").json().getString("text"))
    }

    @Test fun readingLongRecordsPreservesNewlinesAndEmojiAcrossParts() {
        val text = "あ".repeat(1599) + "📂" + "文".repeat(1500) + "\n" + "続き".repeat(650)
        val parts = (0..2).map { recordPart(text, it) }
        assertTrue(parts[0].endsWith("📂"))
        assertTrue(parts[1].endsWith("\n"))
        assertEquals(text, parts.joinToString(""))
    }
}

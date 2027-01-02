package com.aoitalk.mobile.chat

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class DeskCardTest {
    private fun utterance() = JSONObject().put("id", "m").put("role", "assistant").put("kind", "report")
        .put("content", "取り込みが終わりました。").put("model", "Sonnet 5.6 · high")
        .put("cards", JSONArray()
            .put(JSONObject().put("type", "card").put("id", "k1").put("title", "取り込み").put("status", "done"))
            .put(JSONObject().put("type", "task").put("id", "t1").put("title", "書類整理").put("status", "in_progress"))
            .put(JSONObject().put("type", "doc").put("id", "d1").put("title", "手順"))
            .put(JSONObject().put("type", "other").put("id", "x")))

    @Test fun cardsAndModelSurviveTheEncryptedCache() {
        val line = Line.decode(utterance(), "s")
        assertEquals("Sonnet 5.6 · high", line.model)
        assertEquals(listOf("card", "task", "doc"), line.cards.map { it.type })
        val restored = Line.decode(line.json(), "s")
        assertEquals(line.cards, restored.cards)
        assertEquals(line.model, restored.model)
    }

    @Test fun eachCardOpensItsOwnScreen() {
        val cards = Line.decode(utterance(), "s").cards
        assertEquals(listOf("work/k1", "tasks/t1", "docs/d1"), cards.map(::deskCardRoute))
        assertEquals("work/new", deskCardRoute(DeskCard.decode(JSONObject("""{"id":"new","type":"chat"}"""))!!))
        assertEquals("完了", deskCardNote(cards[0]))
        assertEquals("タスク・進行中", deskCardNote(cards[1]))
        assertEquals("Docs", deskCardNote(cards[2]))
        assertNull(deskCardRoute(DeskCard("card", "")))
    }

    @Test fun theChosenModelIsNamedAndNothingIsAutomatic() {
        val data = JSONObject().put("session_id", "s").put("selected", JSONObject.NULL)
            .put("models", JSONArray().put(JSONObject().put("id", "a|b|").put("label", "上位モデル")))
        assertEquals("自動", DeskModels.parse(data).label)
        assertEquals("上位モデル", DeskModels.parse(data.put("selected", "a|b|")).label)
        assertEquals("指定中", DeskModels.parse(data.put("selected", "gone|x|")).label)
    }

    @Test fun aTaskDispatchNeverWaitsAndAReportSettlesNothing() {
        fun line(id: String, role: String, kind: String, client: String? = null, reply: String? = null) =
            Line(id, role, id, "2026-12-23T00:00:00Z", clientId = client, kind = kind, replyTo = reply)
        assertEquals(0, waitingForDots(listOf(line("u", "user", "task_dispatch", client = "task-dispatch:1"))))
        val asked = line("q", "user", "message", client = "1")
        assertEquals(1, waitingForDots(listOf(asked, line("r", "assistant", "report", reply = "1"))))
        assertEquals(0, waitingForDots(listOf(asked, line("a", "assistant", "message", reply = "1"))))
    }

    @Test fun oneReplySettlesEveryRequestItAnswers() {
        val rows = listOf("1", "2").map { Line("q$it", "user", it, "2026-12-29T00:00:0${it}Z", clientId = it) }
        assertEquals(java.time.Instant.parse("2026-12-29T00:00:01Z"), waitingSince(rows))
        val answer = Line.decode(JSONObject().put("id", "a").put("role", "assistant").put("content", "両方")
            .put("reply_to_client_message_id", "2").put("reply_to_client_message_ids", JSONArray(listOf("1", "2"))), "s")
        assertEquals(0, waitingForDots(rows + answer))
        assertEquals(null, waitingSince(rows + answer))
    }

    @Test fun aRequestCanBeOnlyFiles() {
        val file = Attachment("a.png", "_users/user_1/attachments/a.png", "image/png", 3, false)
        val sent = Pending.dots("s", "", files = listOf(file))
        assertEquals("_users/user_1/attachments/a.png", sent.body.getJSONArray("attachments").getJSONObject(0).getString("path"))
        assertEquals(listOf("a.png"), sent.line().attachments.map { it.name })
    }
}

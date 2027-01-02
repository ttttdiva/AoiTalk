package com.aoitalk.mobile.work

import androidx.compose.ui.geometry.Rect
import com.aoitalk.mobile.safeNotice
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class WorkScreenTest {
    @Test fun graphEditsAreBoundToTheDisplayedSession() {
        val snapshot = JSONObject("""{"editable":true,"member_id":"current","graph":{"graph_id":"KT"}}""")
        val action = JSONObject("""{"member_id":"other","session":"KT","action":"stop","args":{"creature":"node"}}""")
        val sent = graphAction(snapshot, action)
        assertEquals("current", sent.getString("member_id"))
        assertEquals("KT", sent.getString("session_id"))
        assertThrows(IllegalArgumentException::class.java) { graphAction(snapshot, action.put("session", "old")) }
        assertThrows(IllegalArgumentException::class.java) {
            graphAction(snapshot.put("editable", false), action.put("session", "KT"))
        }
    }

    private fun job(id: String, status: String, asks: Int = 0) = ChatRow(JSONObject()
        .put("id", id).put("card_id", "card$id").put("title", "同じ名前").put("status", status)
        .put("project_id", "p").put("created_at", "2026-12-01").put("updated_at", "2026-12-02").put("asks", asks))

    @Test fun unifiedListKeepsQuestionsFirstAndStableIdentities() {
        val jobs = (1..500).map { job("$it", if (it == 9) "running" else "done", if (it == 25) 1 else 0) }
        val rows = jobs.map(::InboxRow) + InboxRow("chat/1", "同じ名前", "本文", "2026-12-04", pinned = true)
        assertEquals(listOf("work/25", "work/9", "chat/1"), inbox(rows, "", null, "").take(3).map { it.route })
        assertEquals(500, inbox(rows, "work", "p", "同じ").size)
        assertEquals("chat/1", inbox(rows, "", null, "本文").single().route)
        assertTrue(inbox(rows, "", null, "空").isEmpty())
        assertEquals(jobs.toSet(), columns(jobs.groupBy { it.status }).flatMap { it.second }.toSet())
    }

    @Test fun mixedHistoryKeepsDeskFirstAndComparesInstantsAcrossZones() {
        val rows = listOf(
            InboxRow("chat/a", "会話", "", "2026-12-05T08:00:00+09:00"),
            InboxRow("work/b", "仕事", "", "2026-12-04T23:01:00Z"),
            InboxRow("dots", "AoiDots", "", ""),
            InboxRow(job("c", "blocked", 1)),
        )
        assertEquals(listOf("dots", "work/c", "work/b", "chat/a"), inbox(rows, "", null, "").map { it.route })
        assertEquals("chat/a", inbox(rows, "chat", null, "").single().route)
        assertEquals(listOf("work/c", "work/b"), inbox(rows, "work", null, "").map { it.route })
    }

    @Test fun blockedJobsWithoutQuestionsStayInRecent() {
        assertEquals(2, InboxRow(job("c", "blocked")).section)
        assertEquals(0, InboxRow(job("c", "blocked", 1)).section)
        assertEquals("止まっている", statusLabel("blocked", 0))
        assertEquals("返事待ち", statusLabel("blocked"))
    }

    @Test fun summaryKeepsTheFirstSentenceWithoutMarkupOrRuntimeErrors() {
        assertEquals("表示を直しました。", workSummary("## 直したこと\n担当: CLI\n- **表示**を直しました。確認しました。"))
        assertEquals("案内を更新", workSummary("1. [案内](https://example.com)を更新"))
        assertFalse(safeNotice("AgentAuthorityDeniedError: 許可なし").contains("Error"))
        assertEquals("フォルダがありません", safeNotice("フォルダがありません"))
    }

    @Test fun mentionsUseCaretAndIgnoreMail() {
        assertEquals(3, tokenAt("はい ＠Co 続き", 6))
        assertNull(tokenAt("a@b", 3))
        assertNull(tokenAt("@完了 次", 5))
        assertEquals(0, tokenAt("@", 1))
    }

    @Test fun nowDoesNotClaimReceiptWhenMemberCannotHearYet() {
        val member = ChatMember(JSONObject("""{"id":"c","handle":"C","kind":"worker","label":"C","state":"running","hears":"after"}"""))
        assertEquals("C 返信後", readingLabel(listOf("c" to "now"), listOf(member)))
        val window = ChatMember(JSONObject("""{"id":"w","handle":"W","kind":"window","label":"窓","state":"resting","hears":"asks"}"""))
        assertEquals("窓 確認時", pendingLabel(listOf("w" to "now"), listOf(window), false))
        assertEquals("未読", pendingLabel(listOf("w" to "later"), listOf(window), false))
    }

    @Test fun lastUnreadSurvivesLaterRecords() {
        val owner = ChatMessage(JSONObject("""{"id":"1","by":"owner","at":"","text":"確認","reads":[{"member_id":"w","state":"now"}]}"""))
        val record = ChatMessage(JSONObject("""{"id":"2","by":"w","at":"","text":"記録","kind":"record"}"""))
        assertEquals(owner, lastUnread(listOf(owner, record)))
    }

    @Test fun restoredDraftRetainsReplyReferencesAttachmentsAndIdempotency() {
        val draft = WorkDraft()
        draft.append("これを確認")
        draft.files = listOf(AoidotsAttachment(JSONObject("""{"name":"添付","path":"a"}""")))
        draft.refs = listOf(Ref(JSONObject("""{"kind":"task","task_id":"a","label":"作業"}""")))
        draft.reply = ReplyTo(JSONObject("""{"id":"a","handle":"C","text":"質問"}"""))
        draft.target = "c"
        draft.folder = "会場"
        draft.assignee = "worker"
        draft.model = "model"
        val next = WorkDraft().apply { restore(JSONObject(draft.snapshot().toString())) }
        assertEquals(draft.say().json().toString(), next.say().json().toString())
        assertEquals("c", next.target)
        assertEquals("会場", next.folder)
        assertEquals("worker", next.assignee)
        assertEquals("model", next.model)
        next.clear()
        assertTrue(next.folder.isEmpty() && next.assignee == null && next.model == null)
        assertNotEquals(draft.request, next.request)
        assertTrue(next.refs.isEmpty() && next.files.isEmpty() && next.reply == null && next.field.text.isEmpty())
    }

    @Test fun overlappingPagesPreferRefreshedRows() {
        fun message(id: String) = ChatMessage(JSONObject().put("id", id).put("at", "").put("text", "").put("by", "owner"))
        val current = message("2")
        val list = mergePages(listOf(message("1"), message("2")), listOf(current, message("3")), listOf(message("3"), message("4")))
        assertEquals(listOf("1","2","3","4"), list.map { it.id })
        assertSame(current, list[1])
    }

    @Test fun olderSpeechKeepsItsResultEvenBehindFoldedRecords() {
        fun result(id: String, message: String? = null) = Made(JSONObject()
            .put("id", id).put("chat_id", "room").put("chat_title", "仕事").put("message_id", message)
            .put("kind", "diff").put("key", id).put("version", 1).put("title", "差分").put("at", ""))
        val messages = List(9) { index ->
            ChatMessage(JSONObject().put("id", index.toString()).put("at", "").put("by", "担当")
                .put("text", "作業").put("kind", if (index == 0) "say" else "record")
                .put("made", if (index == 0) org.json.JSONArray().put("shown") else null))
        }
        assertEquals(listOf(0..0, 1..8), timelineRows(messages, null))
        val made = listOf(result("shown"), result("earlier", "previous-page"))
        assertNull(unlinkedResult(made, messages))
        val unlinked = result("other")
        assertSame(unlinked, unlinkedResult(made + unlinked, messages))
    }

    @Test fun linkedExcerptCanContinueAfterNewMessagesArrive() {
        val excerpt = ChatMessages(emptyList(), moreBefore = true, moreAfter = true)
        assertTrue(excerpt.hasNextPage(false, "60", "90"))
        assertFalse(excerpt.hasNextPage(true, "90", "90"))
        assertTrue(excerpt.hasNextPage(true, "90", "92"))
        assertFalse(excerpt.hasNextPage(true, "92", "92"))
        val recent = ChatMessages(emptyList(), moreBefore = true, moreAfter = false)
        assertFalse(recent.hasNextPage(false, "92", "90"))
    }

    @Test fun pointingPreservesOldOrNewSideEvenForReverseSelection() {
        fun line(old: Int?, new: Int?, text: String) = DiffLine(JSONObject().put("kind", if (new == null) "del" else "add")
            .put("old", old).put("new", new).put("text", text))
        val rows = listOf(line(12, null, "古"), line(null, 13, "改"), line(null, 14, "新"))
        val ref = lineRef("a", "src/a", rows, 2, 1)!!
        assertEquals(13, ref.line)
        assertEquals(14, ref.end)
        assertEquals("改\n新", ref.quote)
        assertEquals("old", lineRef("a", "a", rows, 0, 0)?.side)
        assertNull(lineRef("a", "a", rows, 0, 2))
    }

    @Test fun serverScreenUsesPixelsButPicturesUseFractions() {
        fun made(kind: String) = Made(JSONObject("""{"kind":"$kind","id":"a","chat_id":"b","chat_title":"題","key":"k","version":1,"title":"画面","at":"now"}"""))
        val area = Rect(.25f, .5f, .75f, 1f)
        val screen = imageRef(made("screen"), area, 800, 400)
        assertEquals(listOf(200.0, 200.0, 400.0, 200.0), screen.box)
        assertEquals(listOf(800.0, 400.0), screen.window)
        assertEquals(listOf(.25, .5, .5, .5), imageRef(made("image"), area, 800, 400).area)
    }
}

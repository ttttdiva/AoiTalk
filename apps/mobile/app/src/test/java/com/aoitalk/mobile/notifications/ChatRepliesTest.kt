package com.aoitalk.mobile.notifications

import com.aoitalk.mobile.chat.Attachment
import com.aoitalk.mobile.chat.Thread
import com.aoitalk.mobile.work.Ask
import com.aoitalk.mobile.work.AskAnswer
import com.aoitalk.mobile.work.ChatMessage
import com.aoitalk.mobile.work.ChatMessages
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class ChatRepliesTest {
    private fun ask(version: Int = 7, kind: String = "choice") = Ask(JSONObject("""
        {"id":"a","chat_id":"c","chat_title":"販売ページ","kind":"$kind","question":"値段は？",
         "choices":[{"id":"x","label":"4,980円"},{"id":"y","label":"2,980円"}],
         "state":"open","version":$version,"at":"2026-12-30T00:00:00Z"}
    """))

    @Test fun notificationTargetsTheLatestQuestionOrItsOpenRoom() {
        fun message(id: String, kind: String, question: String) = ChatMessage(JSONObject()
            .put("id", id).put("kind", kind).put("ask_id", question)
            .put("by", "member").put("at", "now").put("text", "質問"))
        val page = ChatMessages(listOf(message("1", "ask", "a"), message("2", "ask", "a"),
            message("3", "answer", "a"), message("4", "ask", "b")), true, false)
        assertEquals("work/c/2", ask().destination(page))
        assertEquals("work/c", ask().destination(null))
        assertEquals("work/c", ask().destination(ChatMessages(emptyList(), true, false)))
        val desk = ask().json.put("place", "desk")
        assertEquals("dots", Ask(desk).destination(page))
        assertEquals("operations", Ask(desk.put("url", "/#/operations/actions/123")).destination(null))
    }

    @Test fun firstAnswerSurvivesRestartAndDoubleTap() {
        val box = ChatMail()
        assertTrue(box.stage(ask(), AskAnswer(7, "x")))
        val restored = ChatMail(JSONObject(box.json.toString()))
        assertFalse(restored.stage(ask(), AskAnswer(7, text = "別の答え")))
        assertFalse(restored.stage(ask(8), AskAnswer(8, "y")))
        assertEquals("x", restored.find("a")!!.reply!!.choice)
        assertEquals(box.find("a")!!.token, restored.find("a")!!.token)
    }

    @Test fun onlyActualOptionsAndCurrentVersionsAreAccepted() {
        val box = ChatMail()
        box.put(Envelope(ask()))
        assertFalse(box.stage(ask(6), AskAnswer(6, "x")))
        assertFalse(box.stage(ask(), AskAnswer(6, "x")))
        assertFalse(box.stage(ask(), AskAnswer(7, "4,980円")))
        assertFalse(box.stage(ask(), AskAnswer(7, text = "  ")))
        assertFalse(box.stage(ask(), AskAnswer(7, text = "あ".repeat(20001))))
        assertTrue(box.stage(ask(), AskAnswer(7, text = "あ".repeat(20000))))
    }

    @Test fun permissionsAndExternalActionsCannotBeApprovedByText() {
        val permission = ask(kind = "permission")
        assertFalse(Envelope(permission).stage(AskAnswer(7, text = "許可")))
        assertTrue(Envelope(permission).stage(AskAnswer(7, "x")))
        val operation = Ask(permission.json.put("place", "desk").put("url", "/#/operations/actions/123"))
        assertFalse(Envelope(operation).stage(AskAnswer(7, "x")))
    }

    @Test fun reconcileOnlyAnAttemptedAndMatchingRevision() {
        val item = Envelope(ask())
        item.stage(AskAnswer(7, "x"))
        val response = ask(8).json.put("state", "answered").put("choice", "x").put("answer", "4,980円")
        assertFalse(item.acceptedBy(Ask(response)))
        item.json.put("attempted", true)
        assertTrue(item.acceptedBy(Ask(response)))
        assertFalse(item.acceptedBy(Ask(response.put("version", 10))))
        assertFalse(item.acceptedBy(Ask(response.put("version", 8).put("choice", "y"))))
    }

    @Test fun groupDefaultRespectsSavedChoicesIncludingLegacyOffAndPeriodic() {
        val unset = ChatOptions.read(null)
        assertEquals(ReceiveMode.Off, unset.mode)
        assertEquals(ReceiveMode.Live, unset.forGroup().mode)
        assertFalse(ChatOptions.read(unset.copy(hide = false).json()).forGroup().hide)
        for (mode in ReceiveMode.entries) {
            val legacy = JSONObject().put("mode", mode.name)
            assertEquals(mode, ChatOptions.read(legacy).forGroup().mode)
            val chosen = unset.copy(mode = mode, chosen = true)
            assertEquals(chosen, ChatOptions.read(chosen.json()).forGroup())
        }
    }

    @Test fun onlyGroupsWithAnotherUserGetTheLiveDefault() {
        val group = Thread("c", "会話", "", "me", group = true)
        val participant = JSONObject("""{"participant_type":"character","participant_id":"other","status":"joined"}""")
        val response = group.json().put("participants", org.json.JSONArray().put(participant))
        assertFalse(Thread.decode(response).withPeople("me"))
        participant.put("participant_type", "user")
        val shared = Thread.decode(response)
        assertTrue(shared.withPeople("me"))
        assertTrue(Thread.decode(shared.json(), localStorage = true).withPeople("me"))
        assertTrue(group.withPeople("invited"))
        participant.put("status", "left")
        assertFalse(Thread.decode(response).withPeople("me"))
        assertFalse(shared.copy(local = true).withPeople("me"))
    }

    @Test fun messageIdsSurviveRestartAndEitherDeliveryOrder() {
        val data = JSONObject("""{"id":"n","conversation_id":"c","message_id":"m","title":"青 — 部屋","message":"新着"}""")
        val live = requireNotNull(MessageAlert.event(JSONObject().put("type", "chat.notify").put("notification", data)))
        val item = JSONObject(data.toString()).put("notification_type", "conversation_message")
            .put("created_at", "1970-01-01T00:00:02").put("payload", JSONObject().put("session_id", "c"))
        val polled = requireNotNull(MessageAlert.unread(item))
        assertNull(MessageAlert.unread(item.put("notification_type", "task")))
        for ((first, second) in listOf(live to polled, polled to live)) {
            val inbox = MessageInbox(JSONObject().put("since", 1000L))
            assertEquals(AlertAction.Ignore, inbox.decide(polled.copy(created = 900), null, true))
            assertEquals(AlertAction.Post, inbox.decide(first, null, true))
            val token = inbox.token(first.room)
            val restored = MessageInbox(JSONObject(inbox.json.toString()))
            assertEquals(AlertAction.Ignore, restored.decide(second, null, true))
            assertEquals(AlertAction.Post, restored.decide(live.copy(id = "other"), "different", true))
            assertEquals(token, restored.token("c"))
            assertEquals("c", restored.resolve(token))
            restored.enter("c", 2500)
            assertNull(restored.resolve(token))
            assertEquals(AlertAction.Read, restored.decide(polled, null, false))
            assertEquals(AlertAction.Read, restored.decide(live.copy(id = "in-room"), "c", true))
            restored.markThrough("c", 2800)
            assertEquals(AlertAction.Read, restored.decide(polled.copy(id = "between", created = 2700), null, true))
            assertEquals(AlertAction.Post, restored.decide(polled.copy(id = "next", created = 3000), null, true))
        }
    }

    @Test fun loginAndPermissionChangesIsolateMail() {
        val owner = Owner("a", "1", 3)
        assertNotEquals(owner.mailKey, owner.copy(scope = "b").mailKey)
        assertNotEquals(owner.mailKey, owner.copy(version = 4).mailKey)
        assertNotEquals(owner.mailKey, owner.copy(generation = "2").mailKey)
        assertEquals(ChatOptions(), ChatOptions.read(null))
        val options = ChatOptions(ReceiveMode.Live, false)
        assertEquals(options, ChatOptions.read(options.json()))
    }

    @Test fun messageAlertExtractsMetadataAndFormatsBodyPreviews() {
        val live = requireNotNull(MessageAlert.event(JSONObject("""
            {"type":"chat.notify","notification":{"id":"n1","conversation_id":"c1","message_id":"m1","title":"青 — 部屋","message":"新しいメッセージが届きました"}}
        """)))
        assertEquals("m1", live.messageId)
        assertEquals("青", live.displaySender)
        assertEquals("部屋", live.displayRoomTitle)

        val polled = requireNotNull(MessageAlert.unread(JSONObject("""
            {"id":"n2","notification_type":"conversation_message","title":"fallback","message":"新しいメッセージが届きました",
             "created_at":"2026-12-31T00:00:00Z",
             "payload":{"session_id":"c1","message_id":"m2","sender_display_name":"緑","session_title":"開発室"}}
        """)))
        assertEquals("m2", polled.messageId)
        assertEquals("緑", polled.displaySender)
        assertEquals("開発室", polled.displayRoomTitle)

        val img = Attachment("photo.png", null, "image/png", 12, false)
        val doc = Attachment("spec.pdf", null, "application/pdf", 34, false)
        assertEquals("こんにちは", formatMessagePreview("  こんにちは  ", listOf(img)))
        assertEquals("画像を送りました", formatMessagePreview("", listOf(img)))
        assertEquals("画像を2枚送りました", formatMessagePreview("", listOf(img, img.copy(name = "b.jpg"))))
        assertEquals("spec.pdf", formatMessagePreview("", listOf(doc)))
        assertEquals("spec.pdf ほか1件", formatMessagePreview("", listOf(doc, doc.copy(name = "notes.txt"))))
        assertNull(formatMessagePreview("   ", emptyList()))
    }

    @Test fun inboxKeepsBoundedRecentPreviewsPerRoomAndClearsOnEnter() {
        val inbox = MessageInbox(JSONObject().put("since", 1000L))
        repeat(10) { i ->
            inbox.recordRecent("room", InboxPreview("n$i", "青", "msg $i", 1000L + i, "u1"))
        }
        val restored = MessageInbox(JSONObject(inbox.json.toString()))
        val recent = restored.recent("room")
        assertEquals(8, recent.size)
        assertEquals("n2", recent.first().id)
        assertEquals("n9", recent.last().id)

        restored.recordRecent("room", InboxPreview("n9", "青", "msg 9 updated", 1009L, "u1"))
        assertEquals(8, restored.recent("room").size)
        assertEquals("msg 9 updated", restored.recent("room").last().text)

        restored.enter("room", 2000L)
        assertTrue(restored.recent("room").isEmpty())
    }
}

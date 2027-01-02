package com.aoitalk.mobile.work

import com.aoitalk.mobile.RequestError
import com.aoitalk.mobile.docs.browse
import com.aoitalk.mobile.docs.findDocs
import com.aoitalk.mobile.operations.AppRef
import com.aoitalk.mobile.operations.Declaration
import com.aoitalk.mobile.taskSummaries
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Test

class WorkDemoTest {
    @Test
    fun sampleChatsAndVersionedAnswers() = runBlocking {
        val api = WorkApi(DemoServer().client)
        val today = api.today()
        assertEquals(2, today.asks.size)
        assertEquals(2, today.look.size)
        assertEquals(4, today.diary.size)
        assertEquals(7, api.chats().chats.size)
        val chat = api.detail(today.look.first().chatId)
        assertEquals(3, chat.membersFull.size)
        assertEquals(7, api.messages(chat.id).messages.size)
        val window = api.messages(chat.id, around = "m4", limit = 3)
        assertEquals(listOf("m3", "m4", "m5"), window.messages.map { it.id })
        assertTrue(window.moreBefore && window.moreAfter)
        assertEquals("m2", api.messages(chat.id, before = "m3", limit = 1).messages.single().id)
        assertEquals("m6", api.messages(chat.id, after = "m5").messages.single().id)
        val ask = today.asks.first()
        val answer = AskAnswer(ask.version, ask.choices.first().id)
        assertEquals("answered", api.answer(ask.id, answer).state)
        assertEquals(1, api.today().asks.size)
        assertEquals(409, (runCatching { api.answer(ask.id, answer) }.exceptionOrNull() as RequestError).status)
        assertEquals("open", api.reopen(ask.id).state)
        val input = ChatSay("続けて", "demo")
        api.say(chat.id, input)
        api.say(chat.id, input)
        assertEquals(8, api.messages(chat.id).messages.size)
    }

    @Test
    fun referencesOpenInContextAndResumeOnlyTheirAuthor() = runBlocking {
        val api = WorkApi(DemoServer().client)
        val day = api.today()
        assertEquals("failed", day.failed.single().status)
        assertNotNull(day.queued.single().waitsUntil)
        val made = day.look.first().made.single { it.kind == "diff" }
        val id = made.chatId
        assertTrue(api.messages(id).messages.single { it.id == made.messageId }.made.contains(made.id))
        val file = api.diff(made.id).files.single()
        val lines = file.hunks.single().lines
        val ref = requireNotNull(lineRef(made.id, file.path, lines, 3, 5))
        assertEquals(18, ref.line)
        assertEquals(20, ref.end)
        assertTrue(api.stop(id).membersFull.all { it.state == "stopped" })
        val answer = api.say(id, ChatSay("ここを直して", "point", refs = listOf(ref)))
        assertEquals(made.memberId, answer.reads.single { it.state == "now" }.memberId)
        assertEquals(made.memberId, api.detail(id).membersFull.single { it.state == "running" }.id)
        assertEquals("undone", api.undo(made.id).undoState)
        assertTrue(api.redo(made.id).canUndo)
        assertEquals(listOf(2, 1), api.versions("page").made.map { it.version })
        assertEquals("running", api.again(day.failed.single().id).status)
        assertEquals("undone", api.undoEntry(day.diary.first().id).state)
    }

    @Test
    fun duplicateStartAndReconnectDoNotDuplicateMessages() = runBlocking {
        val demo = DemoServer()
        val api = WorkApi(demo.client)
        val file = AoidotsAttachment(org.json.JSONObject().put("name", "写真.jpg").put("path", "demo/写真.jpg"))
        val request = ChatStart("販売ページを作って", "start", taskId = "t1", attachments = listOf(file))
        val chat = api.start(request)
        assertEquals(chat.id, api.start(request).id)
        assertEquals("写真.jpg", api.messages(chat.id).messages.single().attachments.single().name)
        assertEquals(2, api.chats(taskId = "t1").chats.size)
        val added = api.invite(chat.id, MemberIn("G"))
        val input = ChatSay("@Antigravity 確かめて", "mention")
        demo.online.value = false
        assertTrue(runCatching { api.say(chat.id, input) }.exceptionOrNull() is java.io.IOException)
        demo.online.value = true
        val message = api.say(chat.id, input)
        assertEquals(added.id, message.reads.single { it.state == "now" }.memberId)
        api.say(chat.id, input)
        assertEquals(2, api.messages(chat.id).messages.size)
    }

    @Test
    fun demoSourcesResolveBackToTheirChats() = runBlocking {
        val client = DemoServer().client
        val api = WorkApi(client)
        val task = client.taskSummaries(mapOf("search" to "クリップ"), true).array().getJSONObject(0)
        val row = api.chats(taskId = task.getString("id")).chats.single()
        assertEquals(row.id, api.detail(row.cardId).id)
        val reference = api.messages(row.id).messages.first().refs.single()
        val node = client.browse(reference.nodeId, null).parent
        assertEquals(reference.nodeId, node?.id)
        assertEquals(node?.title, client.findDocs("クリップ", null).items.single().getString("title"))
        val app = client.get("/api/apps").obj().getJSONArray("apps").getJSONObject(0)
        val ref = AppRef(app.getString("id"), app.getString("name"), app.getString("permission"), null)
        assertTrue(Declaration(ref, client.get(ref.path + "/runtime").obj()).available)
    }

    @Test
    fun benchmarkIncludesFullDatasetWithoutNotifications() = runBlocking {
        val api = WorkApi(DemoServer(benchmark = true).client)
        assertTrue(api.today().asks.isEmpty())
        assertEquals(500, api.chats().chats.size)
        assertEquals(3000, api.messages("1").messages.size)
    }
}

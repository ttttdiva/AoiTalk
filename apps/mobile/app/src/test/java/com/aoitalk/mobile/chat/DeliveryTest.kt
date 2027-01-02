package com.aoitalk.mobile.chat

import android.net.Uri
import com.aoitalk.mobile.JsonReply
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.RequestError
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.*
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.io.IOException

internal class SyntheticClient(override val scope: String = "account/server") : MobileClient {
    override val userId = "u"
    override val username = "fixture"
    override val role = "user"
    override val server = "https://server.example.test"
    override val online = MutableStateFlow(false)
    override val events = MutableSharedFlow<JSONObject>()
    override val projectId = MutableStateFlow<String?>(null)
    override val spaceId = MutableStateFlow<String?>(null)
    override val dotsPending = MutableStateFlow(false)
    override val permissionRevision = MutableStateFlow(0L)
    override fun setDotsPending(pending: Boolean) { dotsPending.value = pending }
    var socket: (String) -> Flow<JSONObject> = { events }
    override fun sessionEvents(sessionId: String) = socket(sessionId)
    override fun sendEvent(sessionId: String, payload: JSONObject): Boolean = error("unplanned socket send")
    override suspend fun selectProject(id: String?, spaceId: String?) = error("unplanned selection")
    override suspend fun localTasks(): List<JSONObject> = emptyList()
    override suspend fun localRows(table: String, limit: Int): List<JSONObject> = emptyList()
    override suspend fun queueEdit(table: String, action: String, entityId: String, patch: JSONObject, baseUpdatedAt: String?): String =
        error("No Chat operation belongs in the shared outbox")
    override suspend fun flushEdits() = error("No unscheduled writes")
    override suspend fun readSecret(name: String): String? = error("no real credentials")
    override suspend fun writeSecret(name: String, value: String?) = error("no real credentials")
    val records = linkedMapOf<String, String>()
    var diskFull = false
    override suspend fun readLocal(key: String) = records[key]?.let(::JSONObject)
    override suspend fun writeLocal(key: String, value: JSONObject?) {
        if (diskFull) throw IOException()
        if (value == null) records.remove(key) else records[key] = value.toString()
    }
    val log = mutableListOf<String>()
    var read: suspend (String, Map<String, String>) -> JSONObject = { _, _ -> error("unexpected GET") }
    var write: suspend (String, String, JSONObject?) -> JSONObject = { _, _, _ -> error("unexpected write") }
    override suspend fun get(path: String, query: Map<String, String>, cache: Boolean): JsonReply {
        log.add("GET $path")
        return JsonReply(read(path, query))
    }
    override suspend fun send(method: String, path: String, body: JSONObject?, query: Map<String, String>,
                              expectedUpdatedAt: String?, idempotencyKey: String?): JsonReply {
        log.add("$method $path")
        return JsonReply(write(method, path, body), status = 202)
    }
    override suspend fun upload(path: String, uri: Uri, field: String, fields: Map<String, String>,
                                query: Map<String, String>): JsonReply = error("no uploads")
    override suspend fun mediaBytes(path: String, maxBytes: Int, query: Map<String, String>) = error("no media")
    override suspend fun postMediaBytes(path: String, body: JSONObject, maxBytes: Int): ByteArray =
        error("unexpected binary response")
    override suspend fun clearHttpCache() = error("unexpected HTTP cache purge")
    override fun mediaGeneration(): String = error("unexpected media generation")
    override suspend fun streamMedia(path: String, query: Map<String, String>, consume: (java.io.InputStream) -> Unit) = error("unexpected media stream")
    override fun sealMedia(slot: String, bytes: ByteArray): ByteArray = error("unexpected media seal")
    override fun openMedia(slot: String, bytes: ByteArray): ByteArray = error("unexpected media read")
    override suspend fun download(path: String, uri: Uri, query: Map<String, String>) = error("no downloads")
}

class DeliveryTest {
    @Test fun explicitPickSurvivesNewConversationAndIsUsedForCreationAndDelivery() = runBlocking {
        val client = SyntheticClient()
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        try {
            withTimeout(5000) {
                val chat = Conversations(client, scope)
                chat.outbox.ready.first { it }
                chat.ensureDraft()
                val original = chat.room.first { it?.unsent == true }!!
                chat.send("未選択")
                assertTrue(chat.outbox.pending.value.isEmpty())
                assertTrue(chat.room.value!!.error!!.contains("モデル"))
                val selected = ModelChoice("alpha", "x", "モデル", listOf("low", "high"), "low", false)
                chat.selectModel(Composer(model = selected, effort = "high"))
                chat.ensureDraft(forceNew = true)
                val next = chat.room.first { it != null && it.thread.id != original.thread.id }!!
                assertEquals("alpha", next.draft.model?.provider)
                assertEquals("high", next.draft.effort)
                chat.send("質問")
                val steps = chat.outbox.pending.value
                val route = steps.single { it.op == Action.PROMOTE }.body.getJSONObject("main_route")
                assertEquals("x", route.getString("model"))
                assertEquals("high", route.getString("effort"))
                val target = steps.single { it.op == Action.DISPATCH }.body.getJSONObject("response_model")
                assertEquals("alpha", target.getString("provider"))
                assertEquals("x", target.getString("model"))
                assertEquals("high", target.getString("reasoning_effort"))
            }
        } finally { scope.coroutineContext.job.cancelAndJoin() }
    }

    @Test fun onlyExplicitLocalSelectionStartsRuntimeAndPollsWithoutSavingSettings() = runBlocking {
        val client = SyntheticClient()
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        val chat = Conversations(client, scope)
        val local = thread.copy(id = "local", local = true, character = "")
        val draft = Composer("text", model = ModelChoice(LOCAL_LLM, "q4", "Qwen4", emptyList(), null, false, "stopped", true))
        val requests = mutableListOf<JSONObject>()
        client.write = { method, path, body ->
            assertEquals("PUT", method)
            assertEquals("/api/llm/session-settings", path)
            requests.add(requireNotNull(body))
            JSONObject().put("runtime_state", if (requests.size == 1) "starting" else "ready")
        }
        try {
            withTimeout(6000) {
                chat.outbox.ready.first { it }
                chat.archive.remember(local)
                chat.archive.saveDraft(local, draft)
                chat.open(local.id)
                chat.room.first { it?.loading == false }
                chat.compose(draft)
                yield()
                assertTrue(requests.isEmpty())
                chat.selectModel(draft)
                chat.room.first { it?.draft?.model?.runtime == "ready" }
                assertEquals(2, requests.size)
                assertEquals("q4", requests.first().getString("start_local_model"))
                assertEquals("q4", requests.last().getString("local_model_status"))
                assertTrue(requests.all { it.length() == 1 })
            }
        } finally { scope.coroutineContext.job.cancelAndJoin() }
    }

    @Test fun rapidForegroundSharesRequestsOnlyWithinOnePermissionRevision() = runBlocking {
        val client = SyntheticClient()
        val archive = Archive(client, this, ChatOutbox(client, this, false) {}) {}
        val gate = CompletableDeferred<Unit>()
        client.read = { _, _ -> gate.await(); JSONObject() }
        try {
            repeat(5) { archive.loadChoices {} }
            withTimeout(3000) { while (client.log.size < 3) yield() }
            assertEquals(3, client.log.distinct().size)
            client.permissionRevision.value++
            archive.loadChoices {}
            withTimeout(3000) { while (client.log.size < 6) yield() }
        } finally {
            gate.complete(Unit)
        }
        coroutineContext.job.children.toList().joinAll()
        assertEquals(6, client.log.size)
    }

    private val thread = Thread("c", "sample", "project_manager", "u", projectId = "p")
    private fun dto(target: Thread) = JSONObject().put("session", target.json())
    private fun reply(session: String, request: String) = JSONObject()
        .put("session_id", session).put("client_message_id", request)
        .put("message_id", "accepted").put("queued", false)
    private fun deskReply(body: JSONObject) = JSONObject().put("accepted", true)
        .put("session_id", body.getString("session_id"))
        .put("user_message", JSONObject().put("id", "u-" + body.getString("client_message_id"))
            .put("role", "user").put("client_message_id", body.getString("client_message_id"))
            .put("content", body.getString("content")))

    @Test fun noNetworkBeforeDurableWriteAndOfflineReplaysOneTime() = runBlocking {
        val client = SyntheticClient()
        val completed = mutableListOf<Accepted>()
        val outbox = ChatOutbox(client, this, false) { completed.add(it) }
        val worker = launch { outbox.start() }
        try {
            withTimeout(3000) {
                outbox.ready.first { it }
                val item = Pending.dispatch(thread, "予定")
                client.diskFull = true
                outbox.stage(listOf(item))
                outbox.warning.first { it != null }
                assertTrue(client.log.isEmpty())
                client.diskFull = false
                outbox.retryStorage()
                outbox.warning.first { it == null }
                assertTrue(client.records.values.single().contains(item.request))
                client.read = { path, _ -> assertEquals("/api/conversations/c", path); dto(thread) }
                client.write = { method, path, body ->
                    assertTrue(client.records.values.single().contains("SENDING"))
                    assertEquals("POST", method)
                    assertEquals("/api/conversations/c/dispatch", path)
                    assertEquals(item.request, body?.getString("client_message_id"))
                    reply("c", item.request)
                }
                client.online.value = true
                outbox.pending.first { it.isEmpty() }
                assertEquals(item.request, completed.single().step.request)
                assertEquals(1, client.log.count { it.startsWith("POST") })
                assertTrue(client.records.isEmpty())
            }
        } finally { worker.cancelAndJoin() }
    }

    @Test fun imageOnlyMessageSurvivesPendingRestoreAndExplicitRefusal() = runBlocking {
        val client = SyntheticClient()
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        val chat = Conversations(client, scope)
        val room = thread.copy(group = true, projectId = null, ownerId = "other")
        val photo = Attachment("photo.jpg", "_users/user_u/attachments/photo.jpg", "image/jpeg", 4, false)
        client.read = { path, _ ->
            when {
                path.endsWith("/messages") -> JSONObject().put("messages", org.json.JSONArray())
                path.endsWith("/status") -> JSONObject().put("session_id", room.id).put("running", false)
                path.endsWith("/notification-mute") -> JSONObject().put("muted", false)
                else -> dto(room)
            }
        }
        client.write = { _, path, body ->
            if (path.endsWith("/dispatch")) {
                assertEquals("", requireNotNull(body).getString("message"))
                throw RequestError(422, detail = "この画像を読めません")
            }
            JSONObject().put("success", true)
        }
        try {
            withTimeout(4000) {
                chat.outbox.ready.first { it }
                chat.open(room.id)
                chat.room.first { it?.loading == false }
                assertFalse(chat.room.value!!.canSubmit(true))
                chat.compose(Composer(files = listOf(photo), model = ModelChoice("provider", "picked", "返信", emptyList(), null, false)))
                assertTrue(chat.room.value!!.canSubmit(true))
                chat.send()
                val staged = chat.outbox.pending.value.single()
                assertEquals(listOf(photo), Pending.decode(staged.json()).line().attachments)
                assertTrue(chat.room.value!!.draft.files.isEmpty())
                client.online.value = true
                chat.outbox.pending.first { it.isEmpty() }
                assertEquals("この画像を読めません", chat.room.value!!.error)
                assertEquals(listOf(photo), chat.archive.draft(room).files)
                assertEquals(1, client.log.count { it.endsWith("/dispatch") })
            }
        } finally { scope.coroutineContext.job.cancelAndJoin() }
    }

    @Test fun directImageUsesOwnedBytesWithoutForwardingPathOrAddingText() = runBlocking {
        val client = object : MobileClient by SyntheticClient() {
            override suspend fun streamMedia(path: String, query: Map<String, String>, consume: (java.io.InputStream) -> Unit) {
                if (path == "/api/explorer/image-thumbnail") {
                    assertEquals("_projects/project_p/photo.jpg", query["path"])
                    assertEquals("1024", query["size"])
                } else {
                    assertEquals("/api/explorer/download", path)
                    assertEquals("_projects/project_p/test.pdf", query["path"])
                }
                consume(byteArrayOf(1, 2, 3).inputStream())
            }
        }
        val file = Attachment("photo.jpg", "photo.jpg", "image/jpeg", 3, true)
        val pdf = Attachment("test.pdf", "test.pdf", "application/pdf", 3, true)
        val line = Line("pending", "user", "", "", attachments = listOf(file, pdf))
        val body = DirectReply.attachmentBody(client, thread.copy(local = true), line, "model", org.json.JSONArray())
        val sink = okio.Buffer()
        body.writeTo(sink)
        val parts = JSONObject(sink.readUtf8()).getJSONArray("messages").getJSONObject(0).getJSONArray("content")
        assertEquals(2, parts.length())
        assertEquals("data:application/pdf;base64,AQID", parts.getJSONObject(1).getJSONObject("file").getString("file_data"))
        assertEquals("data:image/jpeg;base64,AQID", parts.getJSONObject(0).getJSONObject("image_url").getString("url"))
    }

    @Test fun interruptedReceiptReconcilesHistoryWithoutGeneratingAgain() = runBlocking {
        val client = SyntheticClient()
        val request = Pending.dispatch(thread, "送信テスト")
        client.read = { path, _ ->
            when {
                path.endsWith("/messages") -> JSONObject().put("messages", jsonList(listOf(
                    request.line().copy(id = "stored", senderId = "u").json()
                )))
                else -> dto(thread)
            }
        }
        val record = ChatWire(client).deliver(request, true)
        assertEquals("stored", record.lines.single().id)
        assertFalse(client.log.any { it.startsWith("POST") })
    }

    @Test fun projectOrBindingChangeNeverReplaysToAnotherTarget() = runBlocking {
        val client = SyntheticClient()
        for (other in listOf(thread.copy(projectId = "elsewhere"), thread.copy(agentId = "new"))) {
            client.read = { _, _ -> dto(other) }
            val delivery = runCatching { ChatWire(client).deliver(Pending.dispatch(thread, "秘密"), false) }
            assertTrue(delivery.exceptionOrNull() is DeliveryError)
        }
        assertFalse(client.log.any { it.startsWith("POST") })
    }

    @Test fun pendingCancellationFencesNewDelivery() = runBlocking {
        val client = SyntheticClient()
        client.read = { path, _ ->
            if (path.endsWith("/status")) JSONObject().put("session_id", "c").put("running", true)
                .put("agent_run_id", "run") else dto(thread)
        }
        client.write = { _, path, _ ->
            assertTrue(path.endsWith("/stop"))
            JSONObject().put("success", true).put("status", "cancellation_pending").put("session_id", "c")
        }
        val input = Pending.dispatch(thread, "次の操作", interrupt = "run")
        assertTrue(runCatching { ChatWire(client).deliver(input, false) }.exceptionOrNull() is DeliveryError)
        assertFalse(client.log.any { it.endsWith("/dispatch") })
    }

    @Test fun offlineLocalSessionIsPromotedAndMessagesImportWithoutDispatch() = runBlocking {
        val client = SyntheticClient()
        val local = thread.copy(id = "local", local = true)
        val first = Line("one", "user", "前の質問", "")
        val second = Line("two", "assistant", "記録済みの回答", "")
        val upload = Pending.promotion(local, listOf(first, second)) + Pending.dispatch(local, "次の質問")
        val destination = thread.copy(agentId = "owner", implicit = true)
        client.read = { path, _ -> if (path.endsWith("/messages")) {
            JSONObject().put("messages", jsonList(listOf(first.copy(clientId="one").json(), second.copy(clientId="two").json())))
        } else dto(destination) }
        client.write = { method, path, body ->
            requireNotNull(body)
            when {
                path.endsWith("/client/local") -> { assertEquals("PUT", method); dto(destination) }
                path.endsWith("/messages") -> JSONObject().put("message", body.put("id", id()))
                path.endsWith("/dispatch") -> {
                    assertEquals("次の質問", body.getString("message"))
                    assertEquals("owner", body.getString("expected_agent_id"))
                    reply("c", body.getString("client_message_id"))
                }
                else -> error("unexpected write")
            }
        }
        val box = ChatOutbox(client, this, false) {}
        val worker = launch { box.start() }
        try {
            withTimeout(3000) {
                box.ready.first { it }
                box.stage(upload)
                client.online.value = true
                box.pending.first { it.isEmpty() }
            }
            assertEquals(1, client.log.count { it.endsWith("/dispatch") })
            assertEquals(1, client.log.count { it.endsWith("/local-import/messages") })
            assertTrue(client.log.indexOf("POST /api/conversations/c/messages") <
                client.log.indexOf("POST /api/conversations/c/local-import/messages"))
        } finally { worker.cancelAndJoin() }
    }

    @Test fun deskRetryPreservesOriginAndOrderAndResetParksDrafts() = runBlocking {
        val client = SyntheticClient()
        val ids = mutableListOf<String>()
        client.write = { _, _, body ->
            requireNotNull(body)
            assertEquals("old", body.getString("session_id"))
            ids.add(body.getString("client_message_id"))
            if (ids.size == 1) throw RequestError(500)
            deskReply(body)
        }
        val queue = ChatOutbox(client, this, true) {}
        val worker = launch { queue.start() }
        try {
            withTimeout(3000) {
                queue.ready.first { it }
                val first = Pending.dots("old", "先")
                val second = Pending.dots("old", "後")
                queue.stage(listOf(first, second))
                client.online.value = true
                queue.pending.first { rows -> rows.firstOrNull()?.state == Delivery.FAILED }
                assertEquals(listOf(first.request), ids)
                queue.retry(first.request)
                queue.pending.first { it.isEmpty() }
                assertEquals(listOf(first.request, first.request, second.request), ids)
                client.online.value = false
                queue.stage(listOf(Pending.dots("old", "下書き")))
                queue.retireDots("new")
                assertEquals(Delivery.DRAFT, queue.pending.value.single().state)
            }
        } finally { worker.cancelAndJoin() }
    }

    @Test fun movedProjectAndAccessLossInvalidateOnlyRemoteHistory() = runBlocking {
        val client = SyntheticClient()
        val outbox = ChatOutbox(client, this, false) {}
        val archive = Archive(client, this, outbox) {}
        archive.initialize()
        val local = thread.copy(id = "local", local = true)
        val sample = Line("sample", "user", "secret", "")
        for (item in listOf(thread, local)) {
            archive.remember(item)
            archive.saveRows(item, listOf(sample))
            archive.saveDraft(item, Composer("old draft"))
        }
        assertEquals("secret", archive.rows(thread.id)?.single()?.text)
        val moved = thread.copy(projectId = "foreign")
        archive.remember(moved)
        assertNull(archive.rows(moved.id))
        assertEquals("", archive.draft(moved).text)
        archive.revokeRemote()
        val reopened = Archive(client, this, outbox) {}
        reopened.initialize()
        assertEquals(listOf("local"), reopened.index.value.threads.map(Thread::id))
        assertNull(reopened.rows(thread.id))
        assertEquals("secret", reopened.rows("local")?.single()?.text)
        assertEquals("old draft", reopened.draft(local).text)
        assertFalse(client.records.containsKey("chat.messages.c"))
    }

    @Test fun revocationHidesQueuedMessagesRemoteTextAndLocalDraftsWithoutLosingOriginals() = runBlocking {
        val client = SyntheticClient()
        val outbox = ChatOutbox(client, this, false) {}
        val archive = Archive(client, this, outbox) {}
        val worker = launch { outbox.start() }
        try {
            withTimeout(3000) {
                outbox.ready.first { it }
                archive.initialize()
                val local = thread.copy(id = "local", local = true)
                for (row in listOf(thread, local)) {
                    archive.remember(row)
                    archive.saveRows(row, listOf(Line("source", "user", "保護する会話", "")))
                    archive.saveDraft(row, Composer("保持する原稿"))
                }
                outbox.stage(listOf(Pending.dispatch(thread, "元の利用者の未送信入力")))
                archive.hideProjects(setOf("p"))
                assertTrue(archive.index.value.threads.isEmpty())
                assertNull(archive.rows(local.id))
                assertEquals("", archive.draft(local).text)
                assertFalse(client.records.containsKey("chat.messages.c"))
                assertTrue(client.records.containsKey("chat.messages.local"))
                assertTrue(client.records.containsKey("chat.draft.c"))
                assertEquals(Delivery.FAILED, outbox.pending.value.single().state)
                val reopened = Archive(client, this@runBlocking, outbox) {}
                reopened.initialize()
                assertTrue(reopened.index.value.threads.isEmpty())
                reopened.restoreProjects(setOf("p"))
                assertEquals("local", reopened.index.value.threads.single().id)
                assertEquals("保持する原稿", reopened.draft(local).text)
                assertEquals("保護する会話", reopened.rows(local.id)?.single()?.text)
                assertEquals(Delivery.FAILED, outbox.pending.value.single().state)
                assertTrue(client.log.isEmpty())
            }
        } finally { worker.cancelAndJoin() }
    }

    @Test fun socketRefusalDiscardsLateDeskSnapshotAndCurrentStatus() = runBlocking {
        val client = SyntheticClient()
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        val revoke = CompletableDeferred<Unit>()
        val late = CompletableDeferred<Unit>()
        val reading = CompletableDeferred<Unit>()
        val threadBody = JSONObject().put("session_id", "desk").put("messages", jsonList(listOf(
            Line("body", "assistant", "保護する発言", "").json())))
        var hold = false
        client.read = { path, _ ->
            when (path) {
                "/api/aoidots/thread" -> {
                    if (hold) {
                        reading.complete(Unit)
                        withContext(NonCancellable) { late.await() }
                    }
                    threadBody
                }
                "/api/aoidots/desk-model" -> throw IOException()
                else -> error("unexpected path")
            }
        }
        client.socket = { flow { revoke.await(); throw RequestError(403) } }
        try {
            withTimeout(3000) {
                val desk = Desk(client, scope)
                desk.foreground(true)
                desk.view.first { it.lines.isNotEmpty() && !it.busy }
                hold = true
                desk.refresh()
                reading.await()
                revoke.complete(Unit)
                desk.view.first { it.id == null && it.error != null }
                late.complete(Unit)
                yield()
                assertTrue(desk.view.value.lines.isEmpty())
                assertFalse(client.records.containsKey("chat.desk.v2"))
            }
        } finally { late.complete(Unit); scope.coroutineContext.job.cancelAndJoin() }
    }

    @Test fun deskRetryRestartsSleepingSocketAndClearsSeparateFailures() = runBlocking {
        val client = SyntheticClient()
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        var recovered = false
        var failing = false
        client.read = { path, _ ->
            when (path) {
                "/api/aoidots/thread" -> if (recovered || !failing) JSONObject().put("session_id", "desk").put("messages", org.json.JSONArray())
                    else throw RequestError(503)
                else -> JSONObject()
            }
        }
        client.socket = { flow {
            emit(if (recovered) JSONObject().put("type", "socket_connected")
                else JSONObject().put("type", "socket_disconnected").put("http_status", 502))
            awaitCancellation()
        } }
        try {
            withTimeout(3000) {
                val desk = Desk(client, scope)
                desk.foreground(true)
                val failed = desk.view.first { it.socketError != null }
                failing = true
                desk.refresh()
                val stale = desk.view.first { it.error != null && !it.busy }
                assertTrue(failed.socketError!!.contains("HTTP 502"))
                assertTrue(stale.error!!.contains("HTTP 503"))
                recovered = true
                desk.retry()
                val connected = desk.view.first { it.connected && it.error == null && !it.busy }
                assertNull(connected.error)
                assertNull(connected.socketError)
            }
        } finally { scope.coroutineContext.job.cancelAndJoin() }
    }

    @Test fun socketRefusalFencesAPendingRoomReadAndDeletesCachedTranscript() = runBlocking {
        val client = SyntheticClient()
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        val revoke = CompletableDeferred<Unit>()
        val late = CompletableDeferred<Unit>()
        val reading = CompletableDeferred<Unit>()
        var hold = false
        client.socket = { flow { revoke.await(); throw RequestError(403) } }
        client.read = { path, _ ->
            when (path) {
                "/api/conversations/c" -> dto(thread)
                "/api/conversations/c/messages" -> {
                    if (hold) {
                        reading.complete(Unit)
                        withContext(NonCancellable) { late.await() }
                    }
                    JSONObject().put("messages", jsonList(listOf(Line("m", "user", "非公開", "").json())))
                }
                "/api/conversations" -> JSONObject().put("conversations", jsonList(emptyList()))
                "/api/conversations/c/generation/status" -> JSONObject().put("session_id", "c").put("running", false)
                "/api/conversations/c/notification-mute" -> JSONObject().put("muted", false)
                else -> throw IOException()
            }
        }
        client.write = { _, _, _ -> JSONObject().put("success", true) }
        try {
            withTimeout(4000) {
                val conversations = Conversations(client, scope)
                conversations.archive.index.first { it.ready }
                conversations.foreground(true)
                conversations.open("c")
                conversations.room.first { it?.lines?.singleOrNull()?.text == "非公開" }
                conversations.archive.index.first { it.threads.isNotEmpty() }
                hold = true
                conversations.refreshRoom()
                reading.await()
                revoke.complete(Unit)
                conversations.room.first { it == null }
                late.complete(Unit)
                conversations.archive.index.first { it.threads.isEmpty() }
                yield()
                assertNull(conversations.room.value)
                assertFalse(client.records.containsKey("chat.messages.c"))
            }
        } finally { late.complete(Unit); scope.coroutineContext.job.cancelAndJoin() }
    }

    @Test fun catalogRevocationKeepsRemainingProjectAndSpace() = runBlocking {
        val client = SyntheticClient()
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        val chat = Conversations(client, scope)
        client.read = { path, _ ->
            when (path) {
                "/api/projects" -> {
                    client.permissionRevision.value++
                    JSONObject().put("projects", jsonList(listOf(
                        JSONObject().put("id", "p").put("name", "資料").put("space_id", "s"))))
                }
                "/api/spaces" -> JSONObject().put("spaces", jsonList(listOf(
                    JSONObject().put("id", "s").put("name", "制作"))))
                else -> JSONObject()
            }
        }
        try {
            withTimeout(4000) {
                chat.archive.index.first { it.ready }
                chat.archive.loadChoices {}
                val index = chat.archive.index.first { "p" in it.projects }
                assertEquals(mapOf("p" to "資料"), index.projects)
                assertEquals("スペース 制作", index.projectSpaces["p"])
            }
        } finally { scope.coroutineContext.job.cancelAndJoin() }
    }

    @Test fun modeSwitchCannotCancelPendingDirectReply() = runBlocking {
        val client = SyntheticClient()
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        val reply = CompletableDeferred<Line>()
        val chat = Conversations(client, scope) { _, _, _, _ -> reply.await() }
        try {
            withTimeout(4000) {
                chat.outbox.ready.first { it }
                chat.ensureDraft()
                chat.room.first { it?.unsent == true }
                chat.direct(true)
                chat.compose(Composer("質問"))
                chat.send()
                assertFalse(chat.room.value!!.canSwitchMode)
                chat.switchMode(ChatMode.CHARACTER)
                assertEquals(ChatMode.AGENT, chat.mode.value)
                reply.complete(Line("a", "assistant", "回答", ""))
                chat.room.first { it?.lines?.lastOrNull()?.text == "回答" }
                assertTrue(chat.room.value!!.canSwitchMode)
            }
        } finally { scope.coroutineContext.job.cancelAndJoin() }
    }

    @Test fun firstDirectReplyFinishesIndexingBeforeModeSwitch() = runBlocking {
        val storage = SyntheticClient()
        val indexing = CompletableDeferred<Unit>()
        val resume = CompletableDeferred<Unit>()
        val client = object : MobileClient by storage {
            override suspend fun writeLocal(key: String, value: JSONObject?) {
                if (key == "chat.index") {
                    indexing.complete(Unit)
                    resume.await()
                }
                storage.writeLocal(key, value)
            }
        }
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        val chat = Conversations(client, scope) { _, _, _, _ -> Line("a", "assistant", "回答", "") }
        try {
            withTimeout(5000) {
                chat.outbox.ready.first { it }
                chat.ensureDraft()
                val original = chat.room.first { it?.unsent == true }!!.thread.id
                chat.direct(true)
                chat.compose(Composer("質問"))
                chat.send()
                indexing.await()
                chat.switchMode(ChatMode.CHARACTER)
                assertEquals(ChatMode.AGENT, chat.mode.value)
                resume.complete(Unit)
                chat.room.first { it?.lines?.lastOrNull()?.text == "回答" }
                assertNull(chat.archive.loadUnsent(ChatMode.AGENT))
                chat.switchMode(ChatMode.CHARACTER)
                chat.room.first { it?.thread?.mode == ChatMode.CHARACTER }
                chat.switchMode(ChatMode.AGENT)
                val fresh = chat.room.first { it?.thread?.mode == ChatMode.AGENT }!!
                assertNotEquals(original, fresh.thread.id)
                assertEquals(listOf("質問", "回答"), chat.archive.rows(original)?.map { it.text })
            }
        } finally {
            resume.complete(Unit)
            scope.coroutineContext.job.cancelAndJoin()
        }
    }

    @Test fun directDraftSurvivesModeRoundTripUntilFirstReply() = runBlocking {
        val client = SyntheticClient()
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        val chat = Conversations(client, scope) { _, _, _, _ -> Line("a", "assistant", "回答", "") }
        try {
            withTimeout(4000) {
                chat.outbox.ready.first { it }
                chat.ensureDraft()
                val draft = chat.room.first { it?.unsent == true }!!
                chat.direct(true)
                chat.compose(Composer("未送信"))
                chat.switchMode(ChatMode.CHARACTER)
                chat.room.first { it?.thread?.mode == ChatMode.CHARACTER }
                chat.switchMode(ChatMode.AGENT)
                val restored = chat.room.first { it?.thread?.id == draft.thread.id }!!
                assertTrue(restored.direct)
                assertEquals("未送信", restored.draft.text)
                chat.send()
                chat.archive.index.first { index -> index.threads.any { it.id == draft.thread.id && it.count == 2 } }
                assertFalse(chat.room.value!!.unsent)
                assertNull(chat.archive.loadUnsent(ChatMode.AGENT))
                assertNotNull(chat.archive.loadUnsent(ChatMode.CHARACTER))
            }
        } finally { scope.coroutineContext.job.cancelAndJoin() }
    }

    @Test fun directFailureSurvivesReopenAndRetriesWithoutDuplicatingOrDispatching() = runBlocking {
        val client = SyntheticClient()
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        val inputs = mutableListOf<List<String>>()
        val local = thread.copy(id = "local", local = true, character = "")
        val chat = Conversations(client, scope) { _, _, _, rows ->
            inputs.add(rows.map(Line::text))
            if (inputs.size == 1) throw IOException()
            Line("a", "assistant", "回答", "", "receipt")
        }
        try {
            withTimeout(4000) {
                chat.outbox.ready.first { it }
                chat.archive.remember(local)
                chat.archive.saveRows(local, listOf(Line("old", "assistant", "前の履歴", "")))
                chat.open(local.id)
                chat.room.first { it?.loading == false }
                chat.direct(true)
                chat.compose(Composer("依頼"))
                chat.send()
                val failure = requireNotNull(chat.room.first { it?.error != null })
                assertEquals("依頼", failure.draft.text)
                assertEquals(listOf("前の履歴"), failure.lines.map(Line::text))
                yield()
                chat.closeRoom()
                chat.open(local.id)
                val restored = requireNotNull(chat.room.first { it?.loading == false })
                assertTrue(restored.direct)
                assertEquals("依頼", restored.draft.text)
                assertEquals(failure.error, restored.error)
                chat.send()
                chat.send()
                val complete = requireNotNull(chat.room.first { it?.lines?.lastOrNull()?.text == "回答" })
                assertEquals(listOf("前の履歴", "依頼", "回答"), complete.lines.map(Line::text))
                assertEquals(listOf(listOf("前の履歴", "依頼"), listOf("前の履歴", "依頼")), inputs)
                assertTrue(complete.draft.text.isEmpty())
                assertNull(complete.error)
                val token = requireNotNull(complete.lines[1].clientId)
                val interrupted = Composer("依頼", direct = DirectDraft(token, "前回の入力"))
                assertEquals("", interrupted.recoverDirect(complete.lines).text)
                assertEquals("依頼", interrupted.recoverDirect(failure.lines).text)
                client.online.value = true
                yield()
                assertTrue(chat.outbox.pending.value.isEmpty())
                assertTrue(client.log.isEmpty())
            }
        } finally { scope.coroutineContext.job.cancelAndJoin() }
    }

    @Test fun unavailableDeskNeverShowsOrAutomaticallyResendsLocalDrafts() = runBlocking {
        val client = SyntheticClient()
        val queue = ChatOutbox(client, this, true) {}
        val worker = launch { queue.start() }
        try {
            withTimeout(3000) {
                queue.ready.first { it }
                val active = Pending.dots("desk", "要確認")
                queue.stage(listOf(active))
                queue.pauseDots()
                assertEquals(Delivery.FAILED, queue.pending.value.single().state)
                assertTrue(DeskState().visiblePending(queue.pending.value).isEmpty())
                assertTrue(DeskState(id = "other").visiblePending(queue.pending.value).isEmpty())
                queue.retireDots("desk")
                client.online.value = true
                yield()
                assertTrue(client.log.isEmpty())
                assertEquals(active.request, DeskState(id = "desk").visiblePending(queue.pending.value).single().request)
                client.write = { _, _, body -> deskReply(requireNotNull(body)) }
                queue.retry(active.request)
                queue.pending.first { it.isEmpty() }
                assertEquals(1, client.log.size)
            }
        } finally { worker.cancelAndJoin() }
    }

    @Test fun foreignLedgerDoesNotSendOrDropItsContents() = runBlocking {
        val client = SyntheticClient()
        val foreign = JSONObject().put("scope", "other")
            .put("operations", jsonList(listOf(Pending.dots("old", "private").json()))).toString()
        client.records["chat.desk.queue.v2"] = foreign
        client.online.value = true
        val outbox = ChatOutbox(client, this, true) {}
        outbox.start()
        assertFalse(outbox.ready.value)
        assertTrue(client.log.isEmpty())
        assertEquals(foreign, client.records.values.single())
    }

    @Test fun draftCreatesSessionOnlyOnFirstSendWithoutGreeting() = runBlocking {
        val client = SyntheticClient()
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        val chat = Conversations(client, scope)
        val destination = thread.copy(id = "remote", title = "", character = "", projectId = null,
            agentId = "owner", implicit = true)
        var creates = 0
        client.online.value = true
        client.read = { path, _ -> when {
            path.endsWith("/messages") -> JSONObject().put("messages", jsonList(emptyList()))
            path.endsWith("/generation/status") -> JSONObject().put("running", false)
                .put("session_id", "remote")
            path.endsWith("/notification-mute") -> JSONObject().put("muted", false)
            path == "/api/conversations/remote" -> dto(destination)
            else -> error("unexpected GET $path")
        } }
        client.write = { method, path, body ->
            when {
                path.startsWith("/api/conversations/client/") -> {
                    creates++
                    assertEquals("PUT", method)
                    assertEquals(false, body?.opt("initial_greeting"))
                    assertEquals("", body?.optString("character_name", ""))
                    dto(destination)
                }
                path == "/api/conversations/remote/dispatch" -> {
                    assertEquals("最初の質問", body?.getString("message"))
                    reply("remote", body!!.getString("client_message_id"))
                }
                else -> error("unexpected write $method $path")
            }
        }
        try {
            withTimeout(8000) {
                chat.outbox.ready.first { it }
                chat.foreground(true)
                // Startup draft: default character, no server session, no
                // archive entry, no greeting.
                chat.ensureDraft()
                val draft = chat.room.first { it?.unsent == true }!!
                assertEquals("", draft.thread.character)
                assertTrue(draft.lines.isEmpty())
                assertTrue(chat.archive.index.value.threads.isEmpty())
                assertTrue(client.log.none { it.startsWith("PUT") || it.contains("/dispatch") })
                // Re-ensuring and tab-style foreground cycles keep the draft.
                chat.selectModel(Composer("最初の質問", model = ModelChoice("provider", "picked", "返信", emptyList(), null, false)))
                chat.ensureDraft()
                chat.foreground(false); chat.foreground(true)
                assertEquals("最初の質問", chat.room.value!!.draft.text)
                assertEquals(draft.thread.id, chat.room.value!!.thread.id)
                // First send creates exactly one session, then dispatches.
                chat.send()
                chat.outbox.pending.first { it.isEmpty() }
                val room = chat.room.first { it?.thread?.id == "remote" }!!
                assertEquals(1, creates)
                assertEquals(1, client.log.count { it.contains("/dispatch") })
                assertTrue(room.lines.none { it.role == "assistant" })
                assertFalse(room.unsent)
            }
        } finally { scope.coroutineContext.job.cancelAndJoin() }
    }

    @Test fun openingEmptyLocalThreadDoesNotCreateServerSession() = runBlocking {
        val client = SyntheticClient()
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        val chat = Conversations(client, scope)
        val local = thread.copy(id = "local", local = true, title = "", projectId = null)
        client.online.value = true
        try {
            withTimeout(5000) {
                chat.outbox.ready.first { it }
                chat.foreground(true)
                chat.archive.remember(local)
                chat.archive.saveRows(local, emptyList())
                chat.open(local.id)
                val room = chat.room.first { it?.thread?.id == "local" && !it.loading }!!
                assertTrue(room.lines.isEmpty())
                delay(300)
                assertTrue(client.log.none { it.startsWith("PUT") || it.contains("/dispatch") })
                assertTrue(chat.outbox.pending.value.isEmpty())
            }
        } finally { scope.coroutineContext.job.cancelAndJoin() }
    }

    @Test fun greetingBeforeFirstMessageIsHiddenForDraftCreatedSessions() = runBlocking {
        val client = SyntheticClient()
        val archive = Archive(client, this, ChatOutbox(client, this, false) {}) {}
        archive.initialize()
        val greeting = Line("g", "assistant", "やっほー！", "2026-12-20T00:00:00Z")
        val user = Line("u1", "user", "質問", "2026-12-20T00:01:00Z")
        val lines = listOf(greeting, user)
        assertEquals(lines, archive.withoutGreeting("s1", lines))
        archive.markNoGreeting("s1")
        assertEquals(listOf(user), archive.withoutGreeting("s1", lines))
        assertEquals(lines, archive.withoutGreeting("other", lines))
        coroutineContext.job.children.toList().joinAll()
    }

    @Test fun gateway502KeepsConversationListAndMarksOffline() = runBlocking {
        val client = SyntheticClient()
        val archive = Archive(client, this, ChatOutbox(client, this, false) {}) {}
        client.read = { _, _ -> throw RequestError(502) }
        archive.initialize()
        archive.remember(thread)
        archive.refresh(force = true)
        withTimeout(3000) { archive.index.first { it.offline && !it.busy } }
        assertEquals(listOf(thread.id), archive.index.value.threads.map { it.id })
        assertTrue(archive.index.value.offline)
        coroutineContext.job.children.toList().joinAll()
    }
}

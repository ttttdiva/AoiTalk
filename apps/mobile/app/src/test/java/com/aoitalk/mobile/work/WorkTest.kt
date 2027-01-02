package com.aoitalk.mobile.work

import com.aoitalk.mobile.*
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.lang.reflect.Proxy

class WorkTest {
    @Test fun liveMessagesDoNotSkipInterveningPages() {
        fun message(id: String, text: String) = ChatMessage(JSONObject().put("id", id)
            .put("text", text).put("by", "owner").put("at", "now"))
        val first = message("1", "最初")
        val latest = message("3", "新着")
        val history = ChatMessages(listOf(first), false, true)
        assertSame(history, history.received(latest))
        assertEquals("訂正", history.received(message("1", "訂正")).messages.single().text)
        val tail = ChatMessages(listOf(first), true, false)
        assertEquals(listOf(first, latest), tail.received(latest).received(latest).messages)
    }

    @Test
    fun accessIsCheckedAfterResolvingSavedLinks() {
        for (route in listOf("work", "work/id/message", "kanban/id", "operations/kanban", "dots",
            "automations", "operations/crowdworks/id")) assertTrue(route, requiresWork(workspaceRoute(route)))
        for (route in listOf("today", "chat/id", "tasks", "docs", "apps", "settings", "filer"))
            assertFalse(route, requiresWork(route))
    }

    @Test
    fun routes() {
        val id = "11334567-89ab-cdef-0123-456789abcdef"
        val msg = "22334567-89ab-cdef-0123-456789abcdef"
        assertEquals(listOf("今日", "チャット", "タスク", "Docs", "ファイル", "Apps"), primaryTabs.values.toList())
        assertEquals("today", deepRoute("aoitalk://today"))
        assertEquals("chat/$id", deepRoute("aoitalk://chat/$id"))
        assertEquals("work/$id", deepRoute("aoitalk://work/$id"))
        assertEquals("work/$id/$msg", deepRoute("aoitalk://work/$id?message_id=$msg"))
        assertEquals("work/$id/$msg", deepRoute("aoitalk://work/$id/$msg"))
        assertEquals("work/$id", deepRoute("aoitalk://operations/kanban/$id"))
        assertEquals("work/$id", deepRoute("aoitalk://kanban/$id"))
        assertEquals("board", deepRoute("aoitalk:///kanban"))
        assertEquals("board", deepRoute("aoitalk://board"))
        assertEquals("work", deepRoute("aoitalk://work"))
        assertEquals("filer/made", deepRoute("aoitalk://files/made"))
        assertEquals("preferences/models", deepRoute("aoitalk://settings/ai-model"))
        assertEquals("preferences/models", deepRoute("aoitalk://operations/agents"))
        assertEquals("preferences/models", workspaceRoute("operations/resources"))
        assertNull(deepRoute("aoitalk://kanban/$id/stop"))
        assertNull(deepRoute("aoitalk://kanban/$id?start=true"))
        assertNull(deepRoute("aoitalk://kanban/bad"))
        assertEquals("work/$id", workspaceRoute("kanban/$id"))
        assertEquals("board", workspaceRoute("operations/kanban"))
        assertEquals("tasks", workspaceTab("calendar/$id"))
        assertEquals("chat", workspaceTab("work/$id"))
        for (suffix in listOf("bad", "$id?stop=true", "$id?message_id=$msg&x=y", "$id/../$msg", "$id%2F$msg")) {
            assertNull(deepRoute("aoitalk://work/$suffix"))
        }
        val caps = JSONObject("""{"profile":"personal","features":{"autonomous_agent_runtime":true}}""")
        assertTrue(allowsWork(caps))
        assertFalse(allowsWork(caps.put("profile", "enterprise")))
        assertFalse(allowsWork(caps.put("profile", "personal").put("features", JSONObject())))
    }

    @Test
    fun sharedRules() {
        val cases = requireNotNull(javaClass.getResourceAsStream("/chat_rules.json")).bufferedReader().use {
            JSONObject(it.readText()).getJSONArray("cases").objects()
        }
        assertTrue(cases.isNotEmpty())
        fun JSONObject.strings(key: String) = optJSONArray(key)?.let { rows -> List(rows.length()) { rows.getString(it) } }.orEmpty()
        for (case in cases) {
            val members = case.rows("members").map {
                Who(it.getString("id"), it.getString("handle"), it.optBoolean("lead"), it.optBoolean("stopped"))
            }
            val actual = Rules.readers(case.getString("sender"), case.getString("text"), members,
                case.strings("to"), case.stringOrNull("reply_to"), case.strings("makers"))
            val expected = case.getJSONObject("reads")
            assertEquals(case.getString("name"), Reading(expected.strings("now"), expected.strings("later"),
                expected.strings("unknown")), actual)
        }
    }

    private class Server {
        val online = MutableStateFlow(false)
        var canUpdate = false
        val local = mutableMapOf<String, String>()
        val sent = mutableListOf<String>()
        val requests = mutableListOf<String>()
        val row = JSONObject("""{"id":"room","card_id":"old","title":"仕事","status":"running","created_at":"a","updated_at":"b"}""")
        val messages = mutableListOf<JSONObject>()
        val client = Proxy.newProxyInstance(javaClass.classLoader, arrayOf(MobileClient::class.java)) { _, method, args ->
            when (method.name) {
                "getScope" -> "本人"
                "getOnline" -> online
                "mediaGeneration" -> "same"
                "readLocal" -> synchronized(local) { local[args[0]]?.let(::JSONObject) }
                "writeLocal" -> synchronized(local) {
                    if (args[1] == null) local.remove(args[0]) else local[args[0] as String] = args[1].toString()
                    Unit
                }
                "get" -> {
                    val path = args[0].toString().removePrefix("/api/aoidots/")
                    requests += path
                    JsonReply(when (path) {
                        "today" -> JSONObject("""{"asks":[],"look":[],"running":[],"queued":[],"failed":[],"diary":[]}""")
                        "chats" -> JSONObject().put("chats", org.json.JSONArray().put(row))
                        "kanban" -> JSONObject().put("can_update", canUpdate)
                        "chats/room", "chats/old" -> row
                        "chats/room/messages" -> JSONObject().put("messages", org.json.JSONArray(messages))
                        else -> error(path)
                    })
                }
                "send" -> {
                    assertEquals("POST", args[0])
                    assertEquals("/api/aoidots/chats/room/messages", args[1])
                    val input = args[2] as JSONObject
                    val request = input.getString("client_message_id")
                    sent += request
                    val message = JSONObject().put("id", request).put("client_message_id", request).put("at", "now")
                        .put("by", "owner").put("text", input.getString("text"))
                    messages += message
                    JsonReply(message)
                }
                else -> error(method.name)
            }
        } as MobileClient
    }

    @Test
    fun aHeldMessageNeverClaimsThatSomeoneIsReadingIt() {
        fun people(state: String) = listOf(ChatMember(JSONObject().put("id", "a").put("handle", "担当").put("kind", "worker").put("label", "担当").put("state", state)))
        val reads = listOf("a" to "now")
        assertEquals("未読", pendingLabel(reads, people("stopped"), false))
        assertEquals("未読", pendingLabel(reads, people("ready"), true))
        assertEquals("担当を選んでいます", pendingLabel(reads, people("ready"), false))
    }

    @Test
    fun overviewUsesHoursChatAndLimitAndPatchesOnlyTheChosenField() = runBlocking {
        val server = Server()
        val limits = JSONObject("""{"max_concurrent":2,"max_concurrent_limit":8,"paused":false,"can_update":true}""")
        val requests = mutableListOf<Pair<String, Map<String, String>>>()
        val api = WorkApi(object : MobileClient by server.client {
            override suspend fun get(path: String, query: Map<String, String>, cache: Boolean): JsonReply {
                requests.add(path to query)
                return JsonReply(when (path) {
                    "/api/aoidots/timeline" -> JSONObject("""{"since":"2026-12-28T01:00:00Z","chats":[]}""")
                    "/api/aoidots/log" -> JSONObject("""{"groups":[],"more":true}""")
                    "/api/aoidots/kanban" -> limits
                    else -> error(path)
                })
            }
            override suspend fun send(method: String, path: String, body: JSONObject?, query: Map<String, String>,
                                      expectedUpdatedAt: String?, idempotencyKey: String?): JsonReply {
                assertEquals("PATCH", method)
                assertEquals("/api/aoidots/kanban", path)
                val key = requireNotNull(body).keys().asSequence().single()
                return JsonReply(limits.put(key, body.get(key)))
            }
        })
        assertTrue(api.timeline(6).chats.isEmpty())
        assertTrue(api.log(null, 200).more)
        api.log("room", 2000)
        assertEquals(listOf(mapOf("hours" to "6"), mapOf("limit" to "200"),
            mapOf("chat_id" to "room", "limit" to "2000")), requests.map { it.second })
        assertEquals(8, api.limits().limit)
        assertTrue(api.updateLimits(paused = true).paused)
        assertEquals(3, api.updateLimits(concurrent = 3).concurrent)
        assertFalse(api.updateLimits(paused = false).paused)
    }

    @Test
    fun onlyPeopleAllowedToChangeTheLimitsCanResumeTheWork() = runBlocking {
        val server = Server()
        assertFalse(WorkApi(server.client).canResume())
        server.canUpdate = true
        assertTrue(WorkApi(server.client).canResume())
    }

    @Test
    fun requiredListsCannotMasqueradeAsEmpty() {
        assertTrue(runCatching { ChatList(JSONObject()) }.isFailure)
        assertTrue(runCatching { Today(JSONObject()) }.isFailure)
        assertTrue(runCatching { ChatMessages(JSONObject()) }.isFailure)
    }

    @Test
    fun linksToWithdrawnMessagesRecoverTheChatButNeverRetryDeniedAccess() = runBlocking {
        withTimeout(10000) {
            val server = Server()
            server.online.value = true
            val anchors = mutableListOf<String?>()
            val client = object : MobileClient by server.client {
                override suspend fun get(path: String, query: Map<String, String>, cache: Boolean): JsonReply {
                    if (path.endsWith("/messages")) {
                        val anchor = query["around"]
                        anchors += anchor
                        when (anchor) {
                            "withdrawn" -> throw RequestError(404)
                            "denied" -> throw RequestError(403)
                        }
                    }
                    return server.client.get(path, query, cache)
                }
            }
            val store = WorkStore(client, this)
            store.open("old", "withdrawn")
            val job = launch { store.run() }
            val state = store.state.first { it.page != null }
            assertEquals("room", state.detail?.id)
            assertNotNull(state.anchorNotice)
            assertNull(state.roomError)
            assertEquals(listOf("withdrawn", null), anchors.take(2))
            store.open("room", "denied")
            val denied = store.state.first { it.roomError != null }
            assertNull(denied.detail)
            assertNull(denied.page)
            assertNull(denied.anchorNotice)
            assertEquals("denied", anchors.last())
            job.cancelAndJoin()
        }
    }

    @Test
    fun reloadDropsInterruptedStreamButKeepsConcurrentRun() = runBlocking {
        withTimeout(10000) {
            val server = Server()
            val worker = JSONObject("""{"id":"live","handle":"C","kind":"worker","label":"C","state":"running","run_id":"live"}""")
            server.row.put("members_full", org.json.JSONArray().put(worker))
            server.online.value = true
            val store = WorkStore(server.client, this)
            val job = launch { store.run() }
            store.open("room")
            store.state.first { it.page != null }
            for (id in listOf("ended", "live")) {
                store.receive(JSONObject("""{"type":"chat.stream","chat_id":"room","run_id":"$id","member_id":"$id","delta":"途中"}"""))
            }
            assertEquals(2, store.state.value.streams.size)
            store.receive(JSONObject("""{"type":"chat.changed","chat_id":"room"}"""))
            val updated = store.state.first { it.streams.size != 2 }
            assertEquals(mapOf("live" to LiveText("live", "途中")), updated.streams)
            val stopped = JSONObject("""{"id":"live","handle":"C","kind":"worker","label":"C","state":"resting"}""")
            store.receive(JSONObject().put("type", "chat.member").put("chat_id", "room").put("member", stopped))
            assertTrue(store.state.value.streams.isEmpty())
            job.cancelAndJoin()
        }
    }

    @Test
    fun reconnect() = runBlocking {
        withTimeout(10000) {
            val server = Server()
            val store = WorkStore(server.client, this)
            val job = launch { store.run() }
            store.outbox.ready.first { it }
            store.open("old")
            assertTrue(store.send("room", ChatSay("一", "1")))
            assertTrue(store.send("room", ChatSay("一", "1")))
            assertTrue(store.send("room", ChatSay("二", "2")))
            yield()
            assertTrue(server.sent.isEmpty())
            assertEquals(2, store.outbox.pending.value.size)
            server.online.value = true
            store.outbox.pending.first { it.isEmpty() }
            store.state.first { it.page?.messages?.size == 2 && it.list != null }
            assertEquals(listOf("1", "2"), server.sent)
            store.receive(JSONObject("""{"type":"chat.stream","chat_id":"room","run_id":"r","delta":"途中"}"""))
            assertEquals("途中", store.state.value.streams["r"]?.text)
            val ask = JSONObject("""{"id":"q","chat_id":"room","chat_title":"仕事","kind":"text","question":"日付は？","state":"open","version":1,"at":"now"}""")
            store.receive(JSONObject().put("type", "chat.ask").put("data", JSONObject().put("ask", ask)))
            assertEquals("q", store.state.value.asks.single().id)
            store.receive(JSONObject().put("type", "chat.ask").put("ask", ask.put("state", "answered").put("version", 2)))
            assertTrue(store.state.value.asks.isEmpty())
            val message = JSONObject("""{"id":"3","at":"now","by":"a","text":"終わり","run_id":"r"}""")
            repeat(2) {
                store.receive(JSONObject().put("type", "chat.message").put("chat_id", "room").put("message", message))
            }
            assertTrue(store.state.value.streams.isEmpty())
            assertEquals(3, store.state.value.page?.messages?.size)
            store.receive(JSONObject("""{"type":"chat.gone","chat_id":"room","message_id":"3"}"""))
            assertEquals(2, store.state.value.page?.messages?.size)
            store.receive(JSONObject("""{"type":"socket_disconnected"}"""))
            assertTrue(store.state.value.streams.isEmpty())
            val count = server.requests.size
            store.receive(JSONObject("""{"type":"socket_connected"}"""))
            while (server.requests.size == count || synchronized(server.local) {
                    server.local["work.chat.old"]?.contains("二") != true || "work.home" !in server.local
                }) delay(10)
            job.cancelAndJoin()
            server.online.value = false
            val restored = WorkStore(server.client, this)
            val next = launch { restored.run() }
            restored.open("old")
            val state = restored.state.first { it.list != null && it.page != null }
            assertEquals("room", state.detail?.id)
            assertEquals(listOf("一", "二"), state.page?.messages?.map { it.text })
            next.cancelAndJoin()
        }
    }
}

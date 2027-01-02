package com.aoitalk.mobile.work

import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.RequestError
import com.aoitalk.mobile.chat.Action
import com.aoitalk.mobile.chat.ChatOutbox
import com.aoitalk.mobile.chat.Pending
import com.aoitalk.mobile.failureMessage
import com.aoitalk.mobile.isTransient
import kotlinx.coroutines.*
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.*
import org.json.JSONObject

internal fun ChatMessages.received(message: ChatMessage): ChatMessages {
    val index = messages.indexOfFirst { it.id == message.id }
    // Keep the next page cursor contiguous when reading a historical excerpt.
    if (index < 0 && moreAfter) return this
    val rows = if (index < 0) messages + message else messages.toMutableList().apply { set(index, message) }
    return ChatMessages(rows, moreBefore, moreAfter)
}

internal data class LiveText(val memberId: String?, val text: String)

internal data class WorkState(
    val list: ChatList? = null,
    val today: Today? = null,
    val detail: ChatDetail? = null,
    val page: ChatMessages? = null,
    val streams: Map<String, LiveText> = emptyMap(),
    val connected: Boolean = false,
    val loading: Boolean = true,
    val error: String? = null,
    val roomError: String? = null,
    val anchorNotice: String? = null,
) {
    val asks get() = today?.asks.orEmpty().filter { it.state == "open" }
}

internal fun allowsWork(caps: JSONObject) = caps.opt("profile") == "personal" &&
    caps.optJSONObject("features")?.opt("autonomous_agent_runtime") == true

/** One collector on the resident conversation's socket, even when a second room is visible. */
internal class WorkConnection(private val client: com.aoitalk.mobile.AuthenticatedClient) : MobileClient by client {
    val overview get() = client.workOverview(permissionRevision.value)
    val verified = MutableStateFlow(false)
    var store: WorkStore? = null
    private var desk: String? = null

    override suspend fun get(path: String, query: Map<String, String>, cache: Boolean): com.aoitalk.mobile.JsonReply {
        if (path == "/api/aoidots/thread") verified.first { it }
        return client.get(path, query, cache).also {
            if (path == "/api/aoidots/thread") desk = it.obj().getString("session_id")
        }
    }

    override suspend fun send(method: String, path: String, body: JSONObject?, query: Map<String, String>,
        expectedUpdatedAt: String?, idempotencyKey: String?): com.aoitalk.mobile.JsonReply {
        if (path.startsWith("/api/aoidots/")) verified.first { it }
        return client.send(method, path, body, query, expectedUpdatedAt, idempotencyKey)
    }

    override fun sessionEvents(sessionId: String) = client.sessionEvents(sessionId).onEach {
        if (sessionId == desk) store?.receive(it)
    }.onCompletion {
        if (sessionId == desk) store?.disconnect()
    }
}

/** Main-thread state, scoped to one authenticated account and permission generation. */
internal class WorkStore(private val client: MobileClient, private val scope: CoroutineScope) {
    val api = WorkApi(client)
    private val uploads = mutableMapOf<String, Pair<WorkDraft, com.aoitalk.mobile.Action>>()

    fun uploading(id: String) = uploads[id]

    fun upload(draft: WorkDraft, action: com.aoitalk.mobile.Action, work: suspend () -> Unit) {
        if (draft.id in uploads || action.busy) return
        uploads[draft.id] = draft to action
        action.runIn(scope) {
            try { work() } finally { uploads.remove(draft.id) }
        }
    }
    val overview = (client as? WorkConnection)?.overview ?: OverviewCache()
    val online = (client as? WorkConnection)?.verified ?: client.online
    private val current = MutableStateFlow(WorkState())
    val state = current.asStateFlow()
    val questionCount = state.map { it.today }.distinctUntilChanged()
        .map { today -> today?.asks?.count { it.state == "open" } ?: 0 }.distinctUntilChanged()
    val outbox = ChatOutbox(WorkDelivery(client, online, api, ::received), scope, true) { refresh() }
    private val reload = Channel<Unit>(Channel.CONFLATED)
    private val roomReload = Channel<Unit>(Channel.CONFLATED)
    private val room = MutableStateFlow<Pair<String, String?>?>(null)
    private val events = MutableSharedFlow<ChatEvent>(extraBufferCapacity = 64)
    val changes = events.asSharedFlow()
    private var revision = 0L
    private var retry: Job? = null
    private lateinit var grant: String

    suspend fun run() = coroutineScope {
        grant = withContext(Dispatchers.IO) { client.mediaGeneration() }
        launch { outbox.start() }
        launch {
            online.collect { if (it) refresh() else current.update { s -> s.copy(connected = false, loading = false, streams = emptyMap()) } }
        }
        launch {
            room.collectLatest { target ->
                current.update { it.copy(detail = null, page = null, streams = emptyMap(), roomError = null, anchorNotice = null) }
                if (target == null) return@collectLatest
                val (id, anchor) = target
                var around = anchor
                val key = "work.chat.$id"
                attempt(inRoom = true) { cached(key)?.let { showRoom(it, anchor) } }
                roomReload.trySend(Unit)
                for (signal in roomReload) {
                    if (!online.value) continue
                    attempt(inRoom = true) {
                        val version = revision
                        val knownRuns = state.value.streams.keys
                        val detail = api.detail(id)
                        val page = try {
                            api.messages(detail.id, around = around)
                        } catch (e: RequestError) {
                            if (e.status != 404 || around == null) throw e
                            // A withdrawn message must not break a link to an otherwise readable chat.
                            api.messages(detail.id).also { around = null }
                        }
                        checkGrant()
                        if (revision != version && state.value.detail != null) {
                            roomReload.trySend(Unit)
                        } else {
                            val ended = knownRuns - detail.membersFull.mapNotNull { it.runId }.toSet()
                            current.update { it.copy(detail = detail, page = page, streams = it.streams - ended, roomError = null,
                                anchorNotice = if (anchor != around) "指定した発言が見つからないため、最近の会話を表示しています。" else null) }
                            // A historical excerpt must not replace the latest offline transcript.
                            if (page.moreAfter) return@attempt
                            val data = JSONObject().put("detail", detail.json).put("page", page.json())
                            save(key, data)
                            if (detail.id != id) {
                                save("work.chat.${detail.id}", data)
                            }
                        }
                    }
                }
            }
        }
        attempt {
            cached("work.home")?.let { data ->
                val list = ChatList(data.getJSONObject("list"))
                val today = Today(data.getJSONObject("today"))
                current.update { it.copy(list = list, today = today, loading = false) }
            }
        }
        for (signal in reload) {
            if (!online.value) continue
            current.update { it.copy(loading = true) }
            attempt {
                val version = revision
                val today = api.today()
                val list = api.chats()
                checkGrant()
                if (version == revision || state.value.list == null) {
                    current.update { it.copy(list = list, today = today, error = null) }
                    save("work.home", JSONObject().put("list", list.json).put("today", today.json))
                } else reload.trySend(Unit)
            }
            current.update { it.copy(loading = false) }
        }
    }

    private suspend fun cached(key: String) = withContext(Dispatchers.IO) {
        client.readLocal(key)?.takeIf { it.optString("grant") == grant && grant == client.mediaGeneration() }
    }

    private suspend fun save(key: String, data: JSONObject) = withContext(Dispatchers.IO) {
        checkGrant()
        client.writeLocal(key, data.put("grant", grant))
    }

    private suspend fun checkGrant() = withContext(Dispatchers.IO) {
        if (grant != client.mediaGeneration()) throw RequestError(403)
    }

    private fun showRoom(data: JSONObject, anchor: String?) {
        val detail = ChatDetail(data.getJSONObject("detail"))
        val page = ChatMessages(data.getJSONObject("page"))
        val missing = anchor != null && page.messages.none { it.id == anchor }
        if (missing && online.value) return
        current.update { it.copy(detail = detail, page = page,
            anchorNotice = if (missing) "指定した発言は端末にありません。保存された会話を表示しています。" else null) }
    }

    private suspend fun attempt(inRoom: Boolean = false, action: suspend () -> Unit) {
        try {
            action()
        } catch (e: Exception) {
            currentCoroutineContext().ensureActive()
            if (e is RequestError && e.status in setOf(401, 403)) {
                current.value = WorkState(loading = false, error = failureMessage(e), roomError = failureMessage(e))
            } else {
                current.update {
                    when {
                        !inRoom -> it.copy(error = failureMessage(e))
                        e is RequestError && e.status == 404 -> it.copy(detail = null, page = null, roomError = failureMessage(e), anchorNotice = null)
                        else -> it.copy(roomError = failureMessage(e))
                    }
                }
                if (isTransient(e) && retry?.isActive != true) retry = scope.launch {
                    delay(5000)
                    if (state.value.error != null || state.value.roomError != null) refresh()
                }
            }
        }
    }

    fun open(id: String, messageId: String? = null) {
        if (!isOpen(id, messageId)) current.update { it.copy(detail = null, page = null, streams = emptyMap(), anchorNotice = null) }
        room.value = id to messageId
    }
    fun isOpen(id: String, messageId: String?) = room.value == (id to messageId)
    fun close() { room.value = null }

    fun refresh() {
        reload.trySend(Unit)
        if (room.value != null) roomReload.trySend(Unit)
    }

    fun send(id: String, input: ChatSay): Boolean {
        if (!outbox.ready.value || input.clientMessageId.isBlank() ||
            (input.text.isBlank() && input.refs.isEmpty() && input.attachments.isEmpty())) return false
        if (outbox.pending.value.any { it.request == input.clientMessageId }) return true
        outbox.stage(listOf(Pending(Action.DOTS, input.clientMessageId, id, input.json().toString())))
        return true
    }

    fun disconnect() { current.update { it.copy(connected = false, streams = emptyMap()) } }

    fun receive(raw: JSONObject) {
        when (raw.optString("type")) {
            "socket_connected" -> {
                current.update { it.copy(connected = true) }
                if (outbox.ready.value) outbox.retryStorage()
                refresh()
                return
            }
            "socket_disconnected" -> { disconnect(); return }
        }
        val data = raw.optJSONObject("data") ?: raw
        val type = data.optString("type", raw.optString("type"))
        if (!type.startsWith("chat.")) return
        val event = runCatching { ChatEvent(if (data.has("type")) data else JSONObject(data.toString()).put("type", type)) }
            .getOrElse { refresh(); return }
        events.tryEmit(event)
        val active = event.chatId != null && event.chatId == state.value.detail?.id
        if (event.type == "chat.stream") {
            val run = event.runId ?: return
            if (active) current.update { state ->
                if (state.detail?.id != event.chatId) return@update state
                val previous = state.streams[run]
                val line = LiveText(event.memberId ?: previous?.memberId, previous?.text.orEmpty() + event.delta.orEmpty())
                state.copy(streams = state.streams + (run to line))
            }
            return
        }
        revision++
        if (active && event.member != null) current.update { state ->
            val member = event.member
            state.copy(streams = state.streams.filterNot { (run, line) ->
                line.memberId == member.id && member.runId != run
            })
        }
        if (active && event.type == "chat.gone") updateMessages { it.filterNot { row -> row.id == event.messageId } }
        if (active && event.message != null) received(event.chatId, event.message)
        event.ask?.let { ask ->
            val today = state.value.today ?: return@let
            val asks = today.asks.filterNot { it.id == ask.id } + listOfNotNull(ask.takeIf { it.state == "open" })
            val updated = Today(JSONObject(today.json.toString()).put("asks", org.json.JSONArray(asks.map { it.json })))
            current.update { it.copy(today = updated) }
        }
        refresh()
    }

    private fun received(id: String, message: ChatMessage) {
        current.update { state ->
            if (state.detail?.id != id) return@update state
            state.copy(page = state.page?.received(message),
                streams = message.runId?.let { state.streams - it } ?: state.streams)
        }
    }

    private fun updateMessages(change: (List<ChatMessage>) -> List<ChatMessage>) {
        current.update { state ->
            val page = state.page ?: return@update state
            state.copy(page = ChatMessages(change(page.messages), page.moreBefore, page.moreAfter))
        }
    }
}

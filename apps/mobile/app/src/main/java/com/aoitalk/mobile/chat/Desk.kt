package com.aoitalk.mobile.chat

import android.net.Uri
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.RequestError
import com.aoitalk.mobile.UploadProgress
import com.aoitalk.mobile.modelDisabled
import com.aoitalk.mobile.modelLabel
import com.aoitalk.mobile.stringOrNull
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONObject
import java.io.IOException
import java.time.Instant

private const val MAX_FILES = 12

internal data class DeskModel(val id: String, val label: String, val disabled: Boolean)

/** The models the desk can use in one conversation. `selected` null is 自動. */
internal data class DeskModels(val selected: String?, val models: List<DeskModel>) {
    val label get() = if (selected == null) "自動" else models.firstOrNull { it.id == selected }?.label ?: "指定中"

    companion object {
        fun parse(data: JSONObject): DeskModels {
            val selected = data.stringOrNull("selected")
            return DeskModels(selected, data.objList("models").mapNotNull {
                val id = it.requiredStr("id")
                if (it.modelDisabled && id != selected) null
                else DeskModel(id, it.requiredStr("label").modelLabel(it.modelDisabled), it.modelDisabled)
            })
        }
    }
}

internal fun deskFailure(operation: String, error: Throwable): String {
    val message = description(error)
    val code = if (error is RequestError && !message.contains("HTTP ")) "（HTTP ${error.status}）" else ""
    return "$operation$code　$message"
}

internal fun socketFailure(event: JSONObject): String {
    val http = event.optInt("http_status")
    val code = event.optInt("close_code")
    val reason = when {
        http in 300..599 -> "接続失敗（HTTP $http）"
        code > 0 -> "切断（コード $code）"
        event.optString("failure") == "timeout" -> "タイムアウト"
        else -> "通信が切れました"
    }
    return "リアルタイム通知（WebSocket）　$reason"
}

internal data class DeskState(
    val id: String? = null,
    val lines: List<Line> = emptyList(),
    val streams: Map<String, String> = emptyMap(),
    val requests: List<ApprovalRequest> = emptyList(),
    val error: String? = null,
    val socketError: String? = null,
    val connected: Boolean = false,
    val offline: Boolean = false,
    val draft: String = "",
    val files: List<Attachment> = emptyList(),
    val attaching: Boolean = false,
    val uploadPercent: Int? = null,
    /** What the reply under way is doing now. */
    val doing: String? = null,
    val stopping: Boolean = false,
    val busy: Boolean = false,
    val reset: Boolean = false,
    val initialized: Boolean = false,
    val models: DeskModels? = null,
    val choosing: Boolean = false,
    val modelError: String? = null,
) {
    fun visiblePending(items: List<Pending>): List<Pending> =
        if (id == null) emptyList() else items.filter { it.session == id || it.state == Delivery.DRAFT }
}

internal class Desk(private val client: MobileClient, private val scope: CoroutineScope) {
    private val state = MutableStateFlow(DeskState())
    val view = state.asStateFlow()
    val reactions = MessageReactions(client, scope, ::applyReactions) { session, error ->
        state.update { if (it.id == session) it.copy(error = error) else it }
    }
    val queue = ChatOutbox(client, scope, true, ::accept)
    private val writeLock = Mutex()
    private var loading: Job? = null
    private var socket: Job? = null
    private var saving: Job? = null
    private val resolved = linkedSetOf<String>()
    private var version = 0L
    private var foreground = false

    init {
        scope.launch {
            try {
                val cached = client.readLocal("chat.desk.v2")
                if (cached != null) {
                    val id = cached.requiredStr("session_id")
                    state.value = DeskState(id, transcript(cached, id),
                        offline = true, draft = cached.textValue("draft"),
                        files = cached.children("files").mapNotNull(Attachment::decode), initialized = true)
                } else state.update { it.copy(initialized = true) }
                launch { queue.start() }
                launch {
                    combine(state, queue.pending) { desk, pending ->
                        if (desk.reset || desk.attaching || desk.draft.isNotEmpty() || desk.files.isNotEmpty()) null
                        else pending.firstOrNull { it.session == desk.id && it.state == Delivery.DRAFT }
                    }.distinctUntilChanged().collect { item ->
                        val desk = state.value
                        if (item != null && item.session == desk.id && item in queue.pending.value &&
                            !desk.reset && !desk.attaching && desk.draft.isEmpty() && desk.files.isEmpty()) {
                            state.value = desk.copy(draft = item.content, files = item.line().attachments, error = item.error)
                            if (save()) queue.discard(item.request)
                        }
                    }
                }
                launch {
                    combine(state, queue.pending) { desk, pending ->
                        desk.requests.isNotEmpty() || desk.streams.isNotEmpty() || desk.visiblePending(pending).isNotEmpty() ||
                            waitingForDots(desk.lines) > 0
                    }.collect(client::setDotsPending)
                }
                launch {
                    client.online.collect { online ->
                        if (foreground && online) refresh()
                        else if (!online) state.update { it.copy(offline = true) }
                    }
                }
                if (foreground) refresh()
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                state.update { it.copy(error = "保存された会話を確認できません。再ログインしてください。") }
            }
        }
    }

    fun foreground(active: Boolean) {
        if (active == foreground) return
        foreground = active
        if (active) refresh() else {
            saving?.cancel()
            persist()
            socket?.cancel()
            state.update { it.copy(connected = false, requests = emptyList(), streams = emptyMap()) }
        }
    }

    private suspend fun save(): Boolean = writeLock.withLock {
        val current = state.value
        val session = current.id ?: return@withLock false
        try {
            val payload = JSONObject().put("session_id", session)
                .put("messages", jsonList(current.lines.takeLast(200).map(Line::json)))
                .put("draft", current.draft).put("files", jsonList(current.files.map(Attachment::json)))
            client.writeLocal("chat.desk.v2", payload)
            true
        } catch (error: Exception) {
            if (error is CancellationException) throw error
            state.update { it.copy(error = "端末に AoiDots の履歴を保存できませんでした。") }
            false
        }
    }

    private fun persist() { scope.launch { save() } }

    fun draft(value: String) {
        state.update { it.copy(draft = value) }
        saving?.cancel()
        saving = scope.launch { delay(160); save() }
    }

    fun send() {
        val source = state.value
        val session = source.id ?: return
        if (source.reset || source.attaching || source.draft.isBlank() && source.files.isEmpty() || !queue.ready.value) return
        if (source.draft.length > DOTS_LENGTH) {
            state.update { it.copy(error = "10万文字以内にしてください。長い文書はファイルで添付できます。") }
            return
        }
        queue.stage(listOf(Pending.dots(session, source.draft.trim(), files = source.files)))
        state.update { it.copy(files = emptyList()) }
        draft("")
    }

    fun attach(uris: List<Uri>) {
        val room = MAX_FILES - state.value.files.size
        if (uris.isEmpty() || state.value.attaching) return
        state.update { it.copy(attaching = true, error = if (uris.size > room) "添付は${MAX_FILES}件までです。" else null) }
        scope.launch(UploadProgress { percent -> state.update { it.copy(uploadPercent = percent) } }) {
            try {
                for (uri in uris.take(room)) {
                    val saved = client.upload("/api/user/attachments", uri, "file").obj().checked()
                    val path = saved.requiredStr("path")
                    val file = Attachment(saved.stringOrNull("name") ?: path.substringAfterLast('/'), path,
                        saved.stringOrNull("mime_type"), (saved.opt("size") as? Number)?.toLong(), false)
                    state.update { it.copy(files = it.files + file) }
                    save()
                }
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                state.update { it.copy(error = deskFailure("ファイルの添付", e)) }
            } finally {
                state.update { it.copy(attaching = false) }
            }
        }
    }

    fun detach(file: Attachment) {
        state.update { it.copy(files = it.files - file) }
        persist()
    }

    fun stop() {
        val session = state.value.id ?: return
        if (state.value.stopping) return
        state.update { it.copy(stopping = true) }
        scope.launch {
            try {
                client.send("POST", "/api/aoidots/stop", JSONObject().put("session_id", session))
                refresh()
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                state.update { it.copy(error = deskFailure("返事の停止", e)) }
            } finally {
                state.update { it.copy(stopping = false) }
            }
        }
    }

    fun restore(item: Pending) {
        if (item.state != Delivery.DRAFT) return
        val files = (state.value.files + item.line().attachments).distinctBy(Attachment::path)
        if (files.size > MAX_FILES) {
            state.update { it.copy(error = "添付は${MAX_FILES}件までです。") }
            return
        }
        state.update { it.copy(files = files, error = item.error) }
        draft(listOf(state.value.draft, item.content).filter(String::isNotBlank).joinToString("\n"))
        scope.launch {
            if (save()) queue.discard(item.request)
        }
    }

    private suspend fun accept(result: Accepted) {
        if (result.step.session != state.value.id) return
        state.update { it.copy(lines = result.lines.fold(it.lines, ::mergeLine), error = null, offline = false) }
        save()
    }

    fun retry() {
        // sessionEvents can be alive but sleeping between connection attempts.
        if (!state.value.connected && foreground) {
            state.value.id?.let { listen(it) }
        }
        refresh()
    }

    fun refresh() {
        if (state.value.reset || !state.value.initialized) return
        val serial = ++version
        loading?.cancel()
        loading = scope.launch {
            state.update { it.copy(busy = true, error = null) }
            val old = state.value
            try {
                val (result, updates) = reactions.readHistory { client.get("/api/aoidots/thread").obj() }
                val session = result.requiredStr("session_id")
                val rows = transcript(result, session)
                if (serial != version) return@launch
                val additions = if (session == old.id) {
                    val known = old.lines.map { it.id }.toSet()
                    state.value.lines.filterNot { it.id in known }
                } else emptyList()
                val merged = updates.merge(session, additions.fold(rows, ::mergeLine))
                state.update {
                    it.copy(id = session, lines = merged, error = null, offline = false, doing = result.stringOrNull("doing"),
                        streams = if (it.id == session) it.streams - merged.map { row -> row.id }.toSet() else emptyMap(),
                        requests = if (it.id == session) it.requests else emptyList(),
                        models = if (it.id == session) it.models else null, modelError = null)
                }
                queue.retireDots(session)
                if (session != old.id || socket?.isActive != true) listen(session)
                loadModels()
                save()
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                if (serial == version) {
                    if (e is RequestError && e.status in setOf(401, 403, 404)) {
                        denyAccess(e, "会話の取得")
                    } else state.update { it.copy(error = deskFailure("会話の取得", e), offline = e is IOException) }
                }
            } finally {
                if (serial == version) state.update { it.copy(busy = false) }
            }
        }
    }

    fun loadModels() {
        val session = state.value.id ?: return
        scope.launch {
            try {
                val data = client.get("/api/aoidots/desk-model", mapOf("session_id" to session)).obj()
                val models = DeskModels.parse(data)
                if (state.value.id == session) state.update { it.copy(models = models, modelError = null) }
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                if (state.value.id == session) state.update { it.copy(modelError = description(e)) }
            }
        }
    }

    /** Only who writes to the owner in this conversation changes. */
    fun chooseModel(model: String?) {
        val session = state.value.id ?: return
        if (!client.online.value || state.value.choosing || state.value.reset) return
        state.update { it.copy(choosing = true, modelError = null) }
        scope.launch {
            try {
                val body = JSONObject().put("session_id", session).put("model", model ?: JSONObject.NULL)
                val models = DeskModels.parse(client.send("PUT", "/api/aoidots/desk-model", body).obj())
                if (state.value.id == session) state.update { it.copy(models = models) }
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                if (state.value.id == session) state.update { it.copy(modelError = description(e)) }
            } finally {
                state.update { it.copy(choosing = false) }
            }
        }
    }

    private fun denyAccess(error: RequestError, operation: String = "会話の切り替え") {
        version++
        state.value = DeskState(error = deskFailure(operation, error), initialized = true)
        queue.pauseDots()
        loading?.cancel()
        socket?.cancel()
        saving?.cancel()
        // A denied socket can race both a prior HTTP read and the previous encrypted write.
        scope.launch {
            writeLock.withLock {
                if (state.value.id == null) runCatching { client.writeLocal("chat.desk.v2", null) }
            }
        }
    }

    private fun listen(session: String) {
        socket?.cancel()
        if (!foreground) return
        socket = scope.launch {
            try {
                client.sessionEvents(session).collect { event ->
                    if (state.value.id != session || !foreground || state.value.reset) return@collect
                    if (event.stringOrNull("session_id")?.let { it != session } == true) return@collect
                    try { applyEvent(event, session) } catch (error: Exception) {
                        if (error is CancellationException) throw error
                        state.update { it.copy(error = "受け取った通知を読み取れません。再読み込みしてください。") }
                    }
                }
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                if (e is RequestError && e.status in setOf(401, 403, 404)) {
                    if (state.value.id == session) denyAccess(e, "リアルタイム通知（WebSocket）")
                } else state.update { it.copy(connected = false, requests = emptyList(),
                    socketError = deskFailure("リアルタイム通知（WebSocket）", e)) }
            }
        }
    }

    private fun applyEvent(event: JSONObject, session: String) {
        when (event.textValue("type")) {
            "message_reactions" -> reactions.receive(session, event)
            "socket_connected" -> {
                state.update { it.copy(connected = true, socketError = null) }
                if (!state.value.busy) refresh()
            }
            "socket_disconnected" -> state.update {
                it.copy(connected = false, requests = emptyList(), streams = emptyMap(), socketError = socketFailure(event))
            }
            "aoidots.message" -> {
                if (event.opt("session_id") != session) return
                val line = Line.decode(event.getJSONObject("message"), session)
                state.update { it.copy(lines = mergeLine(it.lines, line), streams = it.streams - line.id) }
                persist()
            }
            "aoidots.doing" -> {
                if (event.opt("session_id") != session) return
                state.update { it.copy(doing = event.stringOrNull("doing")) }
            }
            "aoidots.stream" -> {
                if (event.opt("session_id") != session) return
                val key = event.requiredStr("message_id")
                if (state.value.lines.any { it.id == key }) return
                val delta = event.textValue("delta")
                state.update { it.copy(streams = it.streams + (key to (it.streams[key].orEmpty() + delta))) }
            }
            "aoidots.permission_resolved", "external_llm_permission_resolved" -> {
                val data = event.optJSONObject("data") ?: return
                if (data.opt("session_id") != session) return
                val key = data.requiredStr("request_id")
                resolved.add(key)
                state.update { it.copy(requests = it.requests.filterNot { row -> row.key == key }) }
            }
            in ApprovalRequest.types -> {
                val request = ApprovalRequest.parse(event, session, Instant.now()) ?: return
                if (request.key !in resolved) state.update {
                    it.copy(requests = it.requests.filterNot { old -> old.key == request.key } + request)
                }
            }
        }
    }

    private fun applyReactions(session: String, message: String, items: List<MessageReaction>) {
        val desk = state.value.takeIf { it.id == session && !it.reset } ?: return
        val lines = desk.lines.replaceReactions(message, items)
        if (lines === desk.lines) return
        state.value = desk.copy(lines = lines)
        persist()
    }

    fun updateWorkRule(updated: WorkRuleProposal) {
        var changed = false
        state.update { current ->
            val nextLines = current.lines.updateWorkRule(updated)
            if (nextLines === current.lines) current
            else {
                changed = true
                current.copy(lines = nextLines)
            }
        }
        if (changed) persist()
    }

    fun respond(request: ApprovalRequest, approve: Boolean, remember: Boolean, content: String?) {
        val snapshot = state.value
        val session = snapshot.id ?: return
        if (request !in snapshot.requests || request.key in resolved || snapshot.reset || !snapshot.connected) return
        val event = request.answer(Instant.now(), session, approve, remember, content)
        if (event == null || !client.sendEvent(session, event)) {
            state.update { it.copy(error = "接続または確認期限を確認してください。") }
            return
        }
        resolved.add(request.key)
        state.update { it.copy(requests = it.requests - request) }
    }

    fun reset() {
        if (!client.online.value || state.value.reset || state.value.id == null ||
            queue.pending.value.any { it.state == Delivery.SENDING }) return
        val token = ++version
        loading?.cancel()
        state.update { it.copy(reset = true, error = null, busy = false) }
        scope.launch {
            try {
                val session = client.send("POST", "/api/aoidots/reset").obj().requiredStr("session_id")
                if (token != version) return@launch
                socket?.cancel()
                queue.retireDots(session)
                if (token != version) return@launch
                state.value = DeskState(session, draft = state.value.draft, files = state.value.files, initialized = true)
                save()
                listen(session)
                refresh()
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                if (token != version) return@launch
                if (e is RequestError && e.status in setOf(401, 403, 404)) {
                    denyAccess(e)
                    return@launch
                }
                state.update { it.copy(reset = false,
                    error = "会話の切り替え結果を確認できません。再読み込みしてください。") }
            }
        }
    }
}

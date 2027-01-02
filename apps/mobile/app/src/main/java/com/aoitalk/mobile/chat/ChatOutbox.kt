package com.aoitalk.mobile.chat

import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.RequestError
import com.aoitalk.mobile.isTransient
import com.aoitalk.mobile.safeNotice
import com.aoitalk.mobile.segment
import com.aoitalk.mobile.stringOrNull
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.collect
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.IOException
import java.time.Instant

internal const val DOTS_LENGTH = 100_000

/** Only operations with a server idempotency key or binding CAS belong here. */
internal enum class Action { PROMOTE, IMPORT, TITLE, VERIFY_IMPORT, BIND, DISPATCH, DOTS }
internal enum class Delivery { QUEUED, SENDING, UNCERTAIN, FAILED, DRAFT }

internal data class Pending(
    val op: Action,
    val request: String,
    val session: String,
    val payload: String,
    val observed: Thread? = null,
    val interruptedRun: String? = null,
    val time: String = Instant.now().toString(),
    val state: Delivery = Delivery.QUEUED,
    val error: String? = null,
) {
    val body get() = JSONObject(payload)
    val content get() = when (op) {
        Action.DISPATCH -> body.textValue("message")
        Action.DOTS -> if (body.has("content")) body.textValue("content") else body.textValue("text")
        Action.IMPORT -> body.textValue("content")
        Action.PROMOTE -> "会話を同期"
        Action.TITLE -> "タイトルを同期"
        Action.VERIFY_IMPORT -> "同期済みの履歴を確認"
        Action.BIND -> "Agent を変更"
    }

    fun line() = Line("pending:$request", "user", content, time, clientId = request,
        attachments = body.children("attachments").mapNotNull { Attachment.decode(it) })

    fun json() = JSONObject().put("op", op.name).put("request", request).put("session", session)
        .put("payload", body).put("time", time).put("observed", observed?.json()).put("run", interruptedRun)
        .put("state", state.name).put("error", error)

    val sourceSession get() = if (op == Action.VERIFY_IMPORT) body.stringOrNull("original") else null

    fun promoted(newThread: Thread): Pending {
        val original = observed ?: return this
        original.verifyProject(newThread)
        // A queued unbound input can adopt the server's marked default, never another Agent.
        if (original.explicitAgent != newThread.explicitAgent) {
            throw DeliveryError("同期先の Agent が異なります。送信を中断しました。")
        }
        val nextBody = body
        if (op == Action.DISPATCH || op == Action.BIND) {
            nextBody.put("expected_agent_id", newThread.agentId ?: JSONObject.NULL)
        }
        return copy(session = newThread.id, observed = newThread, payload = nextBody.toString())
    }

    companion object {
        fun decode(row: JSONObject): Pending {
            val previous = Delivery.valueOf(row.getString("state"))
            return Pending(
                Action.valueOf(row.requiredStr("op")), row.requiredStr("request"), row.requiredStr("session"),
                row.getJSONObject("payload").toString(), row.optJSONObject("observed")?.let { Thread.decode(it, true) },
                row.stringOrNull("run"), row.requiredStr("time"),
                if (previous == Delivery.SENDING) Delivery.UNCERTAIN else previous, row.stringOrNull("error"),
            )
        }

        fun dots(session: String, text: String, request: String = id(), files: List<Attachment> = emptyList()): Pending {
            require((text.isNotBlank() || files.isNotEmpty()) && text.length <= DOTS_LENGTH)
            val body = JSONObject().put("session_id", session).put("client_message_id", request).put("content", text)
            if (files.isNotEmpty()) body.put("attachments", jsonList(files.map {
                JSONObject().put("name", it.name).put("path", it.path).put("size", it.size).put("mime_type", it.type)
            }))
            return Pending(Action.DOTS, request, session, body.toString())
        }

        fun binding(thread: Thread, target: String?) = Pending(Action.BIND, id(), thread.id,
            JSONObject().put("agent_id", target ?: JSONObject.NULL)
                .put("expected_agent_id", thread.agentId ?: JSONObject.NULL).toString(), thread)

        fun dispatch(
            thread: Thread,
            text: String,
            model: JSONObject? = null,
            attachments: List<Attachment> = emptyList(),
            edit: String? = null,
            interrupt: String? = null,
            includeProject: Boolean = false,
            request: String = id(),
            actor: String = thread.ownerId,
            command: ComposerCommand? = null,
            mentions: List<ComposerMention> = emptyList(),
            // She speaks this answer beside the chat: it is asked for with little thinking.
            companion: Boolean = false,
            companionR18: Boolean = false,
        ): Pending {
            require((text.isNotBlank() || attachments.isNotEmpty()) && attachments.size <= 8)
            val data = JSONObject().put("message", text).put("client_message_id", request)
                .ifPresent("project_id", thread.projectId).ifPresent("app_id", thread.appId)
                .ifPresent("app_target_id", thread.targetId).put("include_project_context", includeProject)
                .put("expected_agent_id", thread.agentId ?: JSONObject.NULL)
                .ifPresent("edit_message_id", edit)
            if (companion) data.put("companion", true)
            if (companionR18) data.put("companion_r18", true)
            if (model != null) data.put("response_model", model.pick("provider", "model", "reasoning_effort"))
            command?.capability?.let { capability ->
                data.put("command_capabilities", org.json.JSONArray().put(capability)).put("tools_required", true)
            }
            if (mentions.isNotEmpty()) {
                data.put("mentions", jsonList(mentions.map(ComposerMention::json)))
            }
            if (attachments.isNotEmpty()) {
                val files = attachments.map { it.dispatch(actor, thread.projectId) }
                data.put("attachments", jsonList(files)).put("attachment_context", files.joinToString("\n") {
                    "[添付ファイル: " + it.getString("name") + "] " + it.getString("path")
                })
            }
            return Pending(Action.DISPATCH, request, thread.id, data.toString(), thread, interrupt)
        }

        fun promotion(thread: Thread, history: List<Line>, route: JSONObject? = null): List<Pending> {
            if (!thread.local || thread.group || thread.appId != null || (history.isNotEmpty() && thread.explicitAgent != null)) {
                throw DeliveryError("この会話は端末から同期できません。")
            }
            if (history.any { it.role !in setOf("user", "assistant") || it.attachments.isNotEmpty() }) {
                throw DeliveryError("システム発言や添付を含む会話は、内容を保つため端末内に残します。")
            }
            val create = JSONObject().put("character_name", thread.character).ifPresent("project_id", thread.projectId)
                .ifPresent("agent_id", thread.explicitAgent)
            // A draft created by its first send must not get the character
            // greeting inserted before that message. Syncing an existing
            // local history keeps the greeting as before.
            if (history.isEmpty()) create.put("initial_greeting", false)
            if (route != null) create.put("main_route", route)
            val items = mutableListOf(Pending(Action.PROMOTE, id(), thread.id, create.toString(), thread))
            for (line in history) {
                val key = line.clientId ?: line.id
                val body = JSONObject().put("role", line.role).put("content", line.text).put("client_message_id", key)
                items.add(Pending(Action.IMPORT, id(), thread.id, body.toString(), thread))
            }
            if (thread.title.isNotBlank()) {
                items.add(Pending(Action.TITLE, id(), thread.id, JSONObject().put("title", thread.title).toString(), thread))
            }
            // The local original is retained until every imported row is visible at the destination.
            if (history.isNotEmpty()) items.add(Pending(Action.VERIFY_IMPORT, id(), thread.id,
                JSONObject().put("original", thread.id).toString(), thread))
            return items
        }
    }
}

internal data class Accepted(
    val step: Pending,
    val updated: Thread? = null,
    val lines: List<Line> = emptyList(),
    val run: String? = null,
    val generating: Boolean = false,
    val notice: String? = null,
)

/** These are the only requests replayed. Binding changes and retries are re-authorized on the server. */
internal class ChatWire(private val client: MobileClient) {
    suspend fun thread(session: String): Thread {
        val value = client.get(threadPath(session)).obj().checked()
        return Thread.decode(value.getJSONObject("session")).also { if (it.id != session) throw ProtocolError() }
    }

    suspend fun history(session: String): List<Line> =
        transcript(client.get(threadPath(session) + "/messages").obj(), session)

    suspend fun state(session: String) = client.get(threadPath(session) + "/generation/status").obj().checked()
        .also { if (it.opt("running") !is Boolean || it.requiredStr("session_id") != session) throw ProtocolError() }

    suspend fun deleteMessage(session: String, messageId: String): Boolean {
        val response = client.send("DELETE", threadPath(session) + "/messages/" + segment(messageId)).obj()
        return response.opt("success") == true
    }

    suspend fun restoreMessage(session: String, messageId: String): Boolean {
        val response = client.send("POST", threadPath(session) + "/messages/" + segment(messageId) + "/restore").obj()
        return response.opt("success") == true
    }

    suspend fun stop(session: String, expectedRun: String?): Boolean {
        val previous = state(session)
        if (previous.optBoolean("persistence_failed") ||
            previous.opt("status") in setOf("cancellation_pending", "cancellation_failed")
        ) return false
        if (!previous.getBoolean("running")) return true
        if (expectedRun != null && previous.stringOrNull("agent_run_id") != expectedRun) {
            throw DeliveryError("別の応答が始まっています。現在の応答を確認してください。")
        }
        val result = client.send("POST", threadPath(session) + "/generation/stop").obj()
        if (result.opt("success") != true || result.requiredStr("session_id") != session ||
            result.opt("persistence_failed") == true || result.opt("status") !in setOf("cancelled", "idle")
        ) return false
        return state(session).getBoolean("running").not()
    }

    suspend fun deliver(item: Pending, reconcile: Boolean): Accepted {
        if (client is com.aoitalk.mobile.work.WorkDelivery) return client.deliver(item)
        val session = item.session
        val body = item.body
        if (item.op == Action.DOTS) {
            if (body.requiredStr("session_id") != session || body.requiredStr("client_message_id") != item.request) {
                throw ProtocolError()
            }
            val response = client.send("POST", "/api/aoidots/messages", body).obj().checked()
            if (response.opt("accepted") != true || response.requiredStr("session_id") != session) throw ProtocolError()
            val user = Line.decode(response.getJSONObject("user_message"), session)
            if (user.role != "user" || user.clientId != item.request || user.text != item.content) throw ProtocolError()
            return Accepted(item, lines = listOfNotNull(user, response.optJSONObject("reply_message")?.let {
                Line.decode(it, session)
            }))
        }
        val observed = item.observed ?: throw ProtocolError()
        if (observed.id != session) throw ProtocolError()
        if (item.op == Action.PROMOTE) {
            if (!observed.local || observed.ownerId != client.userId) throw ProtocolError()
            val response = client.send("PUT", "/api/conversations/client/" + segment(session), body).obj().checked()
            val remote = Thread.decode(response.getJSONObject("session"))
            observed.verifyProject(remote)
            if (remote.explicitAgent != observed.explicitAgent) throw DeliveryError("登録先の Agent を確認してください。")
            return Accepted(item, remote)
        }
        if (observed.local) throw DeliveryError("先に端末の会話を同期してください。")
        val base = threadPath(session)
        val live = thread(session)
        observed.verifyProject(live)
        if (item.op == Action.BIND) {
            val next = body.stringOrNull("agent_id")
            if (reconcile && live.agentId == next && !live.implicit) return Accepted(item, live)
            val result = client.send("PATCH", "$base/agent", body).obj().checked().getJSONObject("session")
            if (result.requiredStr("id") != session || result.stringOrNull("agent_id") != next) throw ProtocolError()
            return Accepted(item, live.copy(agentId = next, implicit = false))
        }
        if (live.agentId != observed.agentId) throw DeliveryError("送信待ちの間に Agent が変更されました。宛先を確認してください。")
        if (item.op == Action.TITLE) {
            if (live.title != body.requiredStr("title")) {
                client.send("PUT", base, body).obj().checked()
            }
            return Accepted(item, live.copy(title = body.getString("title")))
        }
        if (item.op == Action.IMPORT) {
            val suffix = when (body.requiredStr("role")) {
                "user" -> "messages"
                "assistant" -> "local-import/messages"
                else -> throw ProtocolError()
            }
            val result = client.send("POST", "$base/$suffix", body).obj().checked()
            val row = Line.decode(result.getJSONObject("message"), session)
            if (row.role != body.getString("role") || row.text != body.getString("content") ||
                row.clientId != body.requiredStr("client_message_id") || (row.senderId != null && row.senderId != client.userId)
            ) throw ProtocolError()
            return Accepted(item, lines = listOf(row))
        }
        if (item.op == Action.VERIFY_IMPORT) {
            return Accepted(item, updated = live, lines = history(session))
        }
        if (item.op != Action.DISPATCH || body.requiredStr("client_message_id") != item.request) throw ProtocolError()
        if (reconcile) {
            val found = history(session).firstOrNull { it.clientId == item.request && it.role == "user" }
            if (found != null) {
                if (found.text != item.content || found.senderId?.let { it != client.userId } == true) throw ProtocolError()
                return Accepted(item, lines = listOf(found))
            }
        }
        if (item.interruptedRun != null && !stop(session, item.interruptedRun)) {
            throw DeliveryError("前の応答の停止を確認できません。再読み込み後に再試行してください。")
        }
        val response = client.send("POST", "$base/dispatch", body).obj().checked()
        if (response.requiredStr("session_id") != session ||
            response.stringOrNull("client_message_id")?.let { it != item.request } == true
        ) throw ProtocolError()
        val serverId = response.stringOrNull("user_message_id") ?: response.requiredStr("message_id")
        val ai = response.optJSONObject("ai")
        return Accepted(item, lines = listOf(item.line().copy(id = serverId)), run = response.stringOrNull("agent_run_id")
            ?: ai?.stringOrNull("agent_run_id"), generating = response.opt("queued") == true,
            notice = when (ai?.opt("state")) {
                "skipped_unavailable" -> "発言は記録されましたが、AI は応答できませんでした。"
                "skipped_no_target" -> "発言を記録しました。応答先は指定されていません。"
                else -> null
            })
    }
}

/**
 * Ordered per conversation. An interrupted write is recovered from its original receipt key.
 * Storage is scoped by MobileClient; the scope is also checked inside the serialized ledger.
 */
internal class ChatOutbox(
    private val client: MobileClient,
    private val scope: CoroutineScope,
    private val dots: Boolean,
    private val accepted: suspend (Accepted) -> Unit,
) {
    private val key = if (dots) "chat.desk.queue.v2" else "chat.messages.queue.v2"
    private val wire = ChatWire(client)
    private val writes = Mutex()
    private val sending = Mutex()
    private var unavailable: Set<String> = emptySet()
    private var deskDenied = false

    fun hideProjects(ids: Set<String>) {
        if (ids.isEmpty() || dots) return
        unavailable += ids
        if (ready.value) {
            entries.value = entries.value.map(::checkGrant)
            schedule()
        }
    }

    fun projectsAvailable(ids: Set<String>) {
        // A later grant only permits an explicit retry. Never replay a previously blocked item automatically.
        unavailable -= ids
    }

    private fun checkGrant(item: Pending): Pending =
        if (deskDenied && item.state != Delivery.DRAFT)
            item.copy(state = Delivery.FAILED, error = "窓口へのアクセス権を再確認してください。")
        else if (item.observed?.projectId in unavailable && item.state != Delivery.DRAFT)
            item.copy(state = Delivery.FAILED, error = "プロジェクトの権限を再確認してください。")
        else item
    private val entries = MutableStateFlow<List<Pending>>(emptyList())
    val pending = entries.asStateFlow()
    val ready = MutableStateFlow(false)
    val warning = MutableStateFlow<String?>(null)

    suspend fun start() {
        try {
            val saved = client.readLocal(key)
            if (saved != null) {
                if (saved.requiredStr("scope") != client.scope) throw ProtocolError()
                entries.value = saved.objList("operations").map(Pending::decode).map(::checkGrant).also { rows ->
                    if (rows.any { (it.op == Action.DOTS) != dots } ||
                        rows.map { it.request }.distinct().size != rows.size
                    ) throw ProtocolError()
                }
            }
            ready.value = true
            client.online.collect { if (it) pump() }
        } catch (error: CancellationException) {
            throw error
        } catch (error: Exception) {
            warning.value = "送信履歴を復元できませんでした。再ログインして確認してください。"
        }
    }

    private suspend fun save(): Boolean = writes.withLock {
        try {
            val snapshot = entries.value
            client.writeLocal(key, if (snapshot.isEmpty()) null else JSONObject()
                .put("scope", client.scope).put("operations", jsonList(snapshot.map(Pending::json))))
            warning.value = null
            true
        } catch (error: CancellationException) {
            throw error
        } catch (_: Exception) {
            warning.value = "端末への保存に失敗しました。空き容量を確認して再試行してください。"
            false
        }
    }

    fun stage(operations: List<Pending>) {
        check(ready.value && operations.isNotEmpty())
        require(operations.all { (it.op == Action.DOTS) == dots })
        val known = entries.value.map { it.request }.toSet()
        require(operations.none { it.request in known })
        entries.value += operations.map(::checkGrant)
        schedule()
    }

    fun retry(request: String) {
        entries.value = entries.value.map {
            if (it.request == request && it.state in setOf(Delivery.FAILED, Delivery.UNCERTAIN)) {
                checkGrant(it.copy(state = Delivery.UNCERTAIN, error = null))
            } else it
        }
        schedule()
    }

    fun discard(request: String) {
        val row = entries.value.find { it.request == request } ?: return
        if (row.state == Delivery.SENDING || row.op in setOf(Action.IMPORT, Action.VERIFY_IMPORT)) return
        entries.value = entries.value.filterNot {
            it.request == request || (row.op == Action.PROMOTE && it.session == row.session)
        }
        schedule()
    }

    fun retryStorage() { if (ready.value) schedule() }

    fun pauseDots() {
        check(dots)
        deskDenied = true
        if (ready.value && entries.value.isNotEmpty()) {
            entries.value = entries.value.map(::checkGrant)
            schedule()
        }
    }

    fun retireDots(active: String) {
        check(dots)
        deskDenied = false
        if (!ready.value || entries.value.none { it.session != active && it.state != Delivery.DRAFT }) return
        entries.value = entries.value.map { if (it.session == active) it else it.copy(state = Delivery.DRAFT) }
        schedule()
    }

    private fun schedule() {
        scope.launch {
            // Capture the input even when the user switches tabs immediately.
            if (withContext(NonCancellable) { save() } && client.online.value) pump()
        }
    }

    private suspend fun pump() = sending.withLock {
        val failedThisPass = mutableSetOf<String>()
        while (client.online.value) {
            val next = entries.value.filter { it.state != Delivery.DRAFT }.distinctBy { it.session }.firstOrNull {
                it.state !in setOf(Delivery.FAILED, Delivery.SENDING) && it.session !in failedThisPass
            } ?: break
            val inFlight = next.copy(state = Delivery.SENDING, error = null)
            entries.value = entries.value.map { if (it.request == next.request) inFlight else it }
            if (!save()) {
                entries.value = entries.value.map { if (it.request == next.request) next else it }
                break
            }
            try {
                if (deskDenied || next.observed?.projectId in unavailable) continue
                val result = wire.deliver(next, next.state == Delivery.UNCERTAIN)
                if (deskDenied || next.observed?.projectId in unavailable) continue
                accepted(result)
                val current = entries.value.filterNot { it.request == next.request }
                entries.value = if (next.op == Action.PROMOTE) {
                    val remote = result.updated ?: throw ProtocolError()
                    current.map { if (it.session == next.session) it.promoted(remote) else it }
                } else current
            } catch (error: CancellationException) {
                entries.value = entries.value.map {
                    if (it.request == next.request) it.copy(state = Delivery.UNCERTAIN) else it
                }
                throw error
            } catch (error: Exception) {
                // A rejected message is editable. Keep it in the ledger until the
                // destination composer has persisted it, including across restarts.
                val state = when {
                    isTransient(error) -> Delivery.UNCERTAIN
                    error is RequestError && error.status in 400..499 &&
                        next.op in setOf(Action.DISPATCH, Action.DOTS) -> Delivery.DRAFT
                    else -> Delivery.FAILED
                }
                if (state != Delivery.DRAFT) failedThisPass += next.session
                val reason = if (state == Delivery.DRAFT && error is RequestError && error.detail != null)
                    safeNotice(error.detail) else description(error)
                entries.value = entries.value.map {
                    if (it.request == next.request && it.state == Delivery.SENDING) {
                        it.copy(state = state, error = reason)
                    } else it
                }
            }
            if (!save()) break
        }
    }
}

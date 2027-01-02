package com.aoitalk.mobile.chat

import com.aoitalk.mobile.stringOrNull
import org.json.JSONObject
import java.time.Instant

/** A request is live only on its originating authenticated socket. Never cache these contents. */
internal class ApprovalRequest private constructor(
    val session: String,
    val key: String,
    val caption: String,
    val description: String,
    val detail: String,
    val expires: Instant?,
    val canRemember: Boolean = false,
    val candidate: String? = null,
    private val material: String? = null,
    private val nonce: String? = null,
    private val digest: String? = null,
) {
    fun active(now: Instant) = expires == null || now < expires

    fun answer(
        at: Instant,
        sessionId: String,
        approved: Boolean,
        remember: Boolean = false,
        finalPayload: String? = null,
    ): JSONObject? {
        if (sessionId != session || !active(at) || (remember && (!canRemember || !approved))) return null
        val data = JSONObject().put("request_id", key).put("session_id", session)
        val type = when {
            candidate != null -> {
                if (approved && finalPayload.isNullOrBlank()) return null
                data.put("contract_version", 2).put("approved", approved)
                    .put("review_nonce", nonce).put("binding_digest", digest)
                    .put("final_payload", if (approved) finalPayload else "")
                "external_model_prompt_response"
            }
            material != null -> {
                val response = JSONObject(material)
                data.put("revision", response.getInt("revision")).put("action", if (approved) "approve" else "cancel")
                if (approved) response.keys().forEach { data.put(it, response.get(it)) }
                "human_interaction_response"
            }
            else -> {
                data.put("scope", if (remember) "session" else "once").put("approved", approved)
                "external_llm_permission_response"
            }
        }
        return JSONObject().put("type", type).put("data", data)
    }

    companion object {
        val types = setOf("plan_approval_request", "external_llm_permission_request", "external_model_prompt_request")
        private val planKeys = setOf("plan_id", "revision", "plan_digest", "action_digest",
            "context_selection_hash", "evidence_hash_set_digest", "material_action_preview_digest")

        fun parse(event: JSONObject, session: String, now: Instant): ApprovalRequest? {
            val data = event.optJSONObject("data") ?: return null
            if (event.stringOrNull("session_id")?.let { it != session } == true ||
                data.stringOrNull("session_id") != session
            ) return null
            val key = data.stringOrNull("request_id") ?: return null
            val expiry = if (data.isNull("expires_at")) null else timeOf(data.textValue("expires_at")) ?: return null
            if (expiry != null && now >= expiry) return null
            return when (event.textValue("type")) {
                "external_llm_permission_request" -> {
                    val tool = data.stringOrNull("tool_name") ?: data.stringOrNull("tool") ?: return null
                    val detail = listOfNotNull(data.stringOrNull("risk_summary"),
                        data.optJSONObject("tool_args")?.toString(2)).joinToString("\n")
                    ApprovalRequest(session, key, tool, data.stringOrNull("description") ?: "実行を許可しますか？",
                        detail, expiry, "session" in data.strings("scope_options"))
                }
                "external_model_prompt_request" -> {
                    val original = data.stringOrNull("original_payload") ?: return null
                    val candidate = data.stringOrNull("candidate_payload") ?: return null
                    val target = data.stringOrNull("destination") ?: return null
                    val via = data.stringOrNull("transport") ?: return null
                    val action = data.stringOrNull("action") ?: return null
                    val status = when (data.opt("masking_status")) {
                        "MASKING_APPLIED" -> "マスキング済み"
                        "MASKING_UNNECESSARY" -> "マスキング不要"
                        else -> return null
                    }
                    if (data.opt("contract_version") != 2 || data.optJSONArray("redaction_findings") == null) return null
                    ApprovalRequest(session, key, "外部送信の確認", listOfNotNull("$target  •  $via",
                        "$action  •  $status", data.stringOrNull("description"), data.stringOrNull("warning"))
                        .joinToString("\n"), "原文\n$original", expiry, candidate = candidate,
                        nonce = data.stringOrNull("review_nonce") ?: return null,
                        digest = data.stringOrNull("binding_digest") ?: return null)
                }
                "plan_approval_request" -> {
                    val binding = data.optJSONObject("plan_binding") ?: return null
                    val revision = data.opt("revision") as? Int ?: return null
                    val preview = data.optJSONObject("material_action_preview") ?: return null
                    val text = data.stringOrNull("plan_text") ?: return null
                    if (revision < 1 || binding.opt("revision") != revision || data.opt("plan_revision") != revision ||
                        binding.keys().asSequence().toSet() != planKeys ||
                        (planKeys - "revision").any { binding.stringOrNull(it) == null } ||
                        listOf("plan_digest", "action_digest", "material_action_preview_digest")
                            .any { data.opt(it) != binding.opt(it) } || preview.opt("version") != 1
                    ) return null
                    val actions = preview.optJSONArray("actions") ?: return null
                    if (actions.length() !in 1..32 || preview.opt("action_count") != actions.length()) return null
                    for (i in 0 until actions.length()) {
                        val entry = actions.optJSONObject(i) ?: return null
                        if (entry.opt("index") != i || entry.stringOrNull("tool") == null ||
                            entry.optJSONObject("arguments") == null || entry.optJSONArray("dynamic_fields")?.length() != 0
                        ) return null
                    }
                    ApprovalRequest(session, key, "手順の確認", text, actions.toString(2), expiry,
                        material = data.pick("plan_text", "revision", "plan_binding", "action_digest",
                            "material_action_preview_digest").toString())
                }
                else -> null
            }
        }
    }
}

internal fun mergeLine(rows: List<Line>, line: Line): List<Line> {
    val index = rows.indexOfFirst { it.id == line.id || it.key == line.key }
    return if (index < 0) rows + line else rows.toMutableList().apply { set(index, line) }
}

/** Receipts settle per request, results per action. A watcher report cannot settle an active request. */
internal fun waitingForDots(rows: List<Line>): Int {
    val answers = rows.filter { it.role == "assistant" && it.kind != "report" }
    val receipts = answers.filter { it.actionId == null }.flatMap { row -> row.answers.map { it to row } }.toMap()
    val finished = answers.filter { it.replyTo != null && it.actionId != null }.map { it.replyTo to it.actionId }.toSet()
    var older = 0
    var early = 0
    for (row in rows) {
        // A request started from a Task gets no reply; its receipt links to the work chat.
        if (row.role == "user" && row.clientId != null && row.clientId !in receipts &&
            !row.clientId.startsWith("task-dispatch:")) {
            if (finished.any { it.first == row.clientId }) early++ else older++
        } else if (row.role == "assistant" && row.kind != "report" && row.replyTo == null) {
            older = (older - 1).coerceAtLeast(0)
        }
    }
    return early + older + receipts.values.count { receipt ->
        receipt.pendingActions.any { (receipt.replyTo to it) !in finished }
    }
}

/** When the request being answered now was sent. */
internal fun waitingSince(rows: List<Line>): Instant? {
    val answered = rows.filter { it.role == "assistant" && it.kind != "report" }.flatMap { it.answers }.toSet()
    val last = rows.indexOfLast { it.role == "assistant" && it.kind != "report" && it.answers.isEmpty() }
    return rows.drop(last + 1).firstOrNull { it.role == "user" && it.clientId != null && it.clientId !in answered &&
        !it.clientId.startsWith("task-dispatch:") }?.let { timeOf(it.time) }
}

internal data class Inference(
    val run: String? = null,
    val stream: String = "",
    val status: String = "",
    val finished: Set<String> = emptySet(),
    val awaiting: Boolean = false,
    val startedAt: Long = 0L,
) {
    fun retire(): Inference {
        val retired = if (run == null) finished else finished + run
        return Inference(finished = retired.toList().takeLast(64).toSet())
    }

    fun started(agentRun: String?, label: String): Inference {
        if (agentRun != null && agentRun in finished) return this
        val next = if (agentRun != null && agentRun != run) retire() else this
        return next.copy(run = agentRun ?: next.run, status = label, awaiting = true,
            startedAt = if (next.awaiting && next.startedAt > 0) next.startedAt
                else System.currentTimeMillis())
    }

    /** The transport has already bound these messages to the subscribed conversation. */
    fun reduce(session: String, event: JSONObject): Inference {
        val data = event.optJSONObject("data")
        fun field(key: String) = event.stringOrNull(key) ?: data?.stringOrNull(key)
        if (field("session_id")?.let { it != session } == true) return this
        val agent = field("agent_run_id") ?: field("request_id")
        val type = event.textValue("type")
        if (agent != null && (agent in finished || (run != null && run != agent))) return this
        // Once a run has been retired an uncorrelated terminal cannot stop a different turn.
        if (agent == null && run != null && finished.isNotEmpty()) return this
        return when (type) {
            "stream_start" -> started(agent, "応答を生成中")
            // Another model starts over: what the first one had written is gone.
            "model_fallback" -> started(agent, field("message") ?: "別のモデルに切り替えています").copy(stream = "")
            "thinking", "reasoning_token" -> if (awaiting) copy(status = "思考中") else this
            "stream_token" -> {
                val delta = (event.opt("content") ?: data?.opt("content")) as? String ?: return this
                if (!awaiting) this else copy(stream = stream + delta)
            }
            "tool_start" -> if (awaiting) copy(status = (field("tool") ?: "ツール") + "を実行中") else this
            "tool_end" -> if (awaiting) copy(status = "応答を生成中") else this
            "stream_cancelled", "response", "stream_end", "error", "stream_error", "generation_error" -> retire()
            "ai_state" -> when (field("state")) {
                "queued" -> started(agent, "応答を待機中")
                "running" -> started(agent, "応答を生成中")
                "waiting_stop" -> started(agent, "停止を確認中")
                "completed", "failed", "cancelled" -> retire()
                else -> this
            }
            else -> this
        }
    }
}

/**
 * Reconcile a generation/status HTTP snapshot against the latest local WebSocket state.
 * A status-label update arriving while the HTTP check was in flight must not cause the
 * server's authoritative running/idle state to be dropped.
 */
internal fun reconcileGeneration(
    before: Inference,
    current: Inference,
    serverRunning: Boolean,
    serverRunId: String?,
    serverMessage: String?,
): Inference {
    if (serverRunning) {
        val label = serverMessage ?: "応答を生成中"
        if (serverRunId != null) {
            if (serverRunId in current.finished) return current
            if (current.awaiting && current.run != null && current.run != serverRunId) return current
            val effectiveLabel = if (current.awaiting && current.run == serverRunId &&
                serverMessage == null && current.status.isNotBlank()
            ) current.status else label
            return current.started(serverRunId, effectiveLabel)
        }
        if (current.awaiting && current.run != null) return current
        if (!current.awaiting && current.finished != before.finished) return current
        val effectiveLabel = if (current.awaiting && serverMessage == null && current.status.isNotBlank()) {
            current.status
        } else label
        return current.started(null, effectiveLabel)
    }
    return if (current.awaiting && current.run == before.run) current.retire() else current
}

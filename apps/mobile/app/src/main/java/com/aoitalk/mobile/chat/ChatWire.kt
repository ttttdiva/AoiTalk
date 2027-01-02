package com.aoitalk.mobile.chat

import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.modelDisabled
import com.aoitalk.mobile.objects
import com.aoitalk.mobile.segment
import com.aoitalk.mobile.stringOrNull
import org.json.JSONArray
import org.json.JSONObject
import java.time.Instant
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.util.UUID

internal fun id() = UUID.randomUUID().toString()
internal fun threadPath(key: String) = "/api/conversations/" + segment(key)
internal fun JSONObject.textValue(key: String) = opt(key) as? String ?: ""
internal fun JSONObject.requiredStr(key: String) = stringOrNull(key) ?: throw ProtocolError()
internal fun JSONObject.checked(): JSONObject = apply {
    if (opt("success") == false) throw ProtocolError()
}
internal fun JSONObject.objList(key: String): List<JSONObject> =
    optJSONArray(key)?.objects() ?: throw ProtocolError()
internal fun JSONObject.children(key: String) = optJSONArray(key)?.objects().orEmpty()
internal fun JSONObject.strings(key: String) = optJSONArray(key)?.let { arr ->
    List(arr.length()) { arr.opt(it) as? String }.filterNotNull().filter(String::isNotBlank).distinct()
}.orEmpty()
internal fun JSONObject.pick(vararg fields: String): JSONObject = JSONObject().also { to ->
    for (field in fields) if (has(field)) to.put(field, get(field))
}
internal fun JSONObject.ifPresent(key: String, value: String?): JSONObject = apply {
    if (!value.isNullOrBlank()) put(key, value)
}
internal fun jsonList(entries: Iterable<JSONObject>) = JSONArray().apply { entries.forEach { put(it) } }
internal fun timeOf(value: String?): Instant? {
    if (value.isNullOrBlank()) return null
    return runCatching { OffsetDateTime.parse(value).toInstant() }.getOrNull()
        ?: runCatching { LocalDateTime.parse(value).toInstant(ZoneOffset.UTC) }.getOrNull()
}

private val stamp = DateTimeFormatter.ofPattern("M/d HH:mm")
internal fun dateTime(value: String?, zone: ZoneId = ZoneId.systemDefault()) =
    timeOf(value)?.atZone(zone)?.format(stamp).orEmpty()

private val clockStamp = DateTimeFormatter.ofPattern("HH:mm")
private val dayStamp = DateTimeFormatter.ofPattern("M/d HH:mm")
private val yearStamp = DateTimeFormatter.ofPattern("yyyy/M/d HH:mm")

/** Small per-message send/receive time: today is HH:mm, older messages keep their date. */
internal fun messageTime(
    value: String?,
    zone: ZoneId = ZoneId.systemDefault(),
    now: Instant = Instant.now(),
): String {
    val at = timeOf(value)?.atZone(zone) ?: return ""
    val today = now.atZone(zone).toLocalDate()
    return at.format(
        when {
            at.toLocalDate() == today -> clockStamp
            at.year == today.year -> dayStamp
            else -> yearStamp
        },
    )
}

internal fun isPrivateSurface(row: JSONObject): Boolean = when (row.optJSONObject("context")?.opt("surface")) {
    "aoidots", "chat" -> true
    else -> false
}

internal data class Thread(
    val id: String,
    val title: String,
    val character: String,
    val ownerId: String,
    val projectId: String? = null,
    val agentId: String? = null,
    val implicit: Boolean = false,
    val appId: String? = null,
    val targetId: String? = null,
    val pinned: Boolean = false,
    val unread: Boolean = false,
    val group: Boolean = false,
    val status: String = "idle",
    val updated: String = "",
    val count: Int = 0,
    val local: Boolean = false,
    val members: List<String> = emptyList(),
    val groupCharacters: List<String> = emptyList(),
    /** サーバーの mode 付き一覧で判定されたチャットのモード。端末だけの会話は作成時のモード。 */
    val mode: ChatMode? = null,
    val preview: String = "",
    val unavailable: Boolean = false,
    val sharedWithPeople: Boolean = false,
) {
    val explicitAgent get() = agentId.takeUnless { implicit }
    val label get() = title.ifBlank { "無題の会話" }

    /** Minimal on-device projection. Never put prompt snapshots, model credentials or grants in the index. */
    fun json() = JSONObject()
        .put("id", id).put("title", title).put("character_name", character).put("user_id", ownerId)
        .put("project_id", projectId).put("agent_id", agentId).put("app_id", appId)
        .put("app_target_id", targetId).put("is_pinned", pinned).put("is_unread", unread)
        .put("shared_with_people", sharedWithPeople)
        .put("history_status", status).put("message_count", count).put("is_group_chat", group)
        .put("last_activity", updated).put("members", JSONArray(members)).put("local", local)
        .put("group_character_names", JSONArray(groupCharacters))
        .put("context", JSONObject().put("implicit_default_chat_agent_id", agentId.takeIf { implicit }))
        .put("chat_mode", mode?.wire)
        .put("snippet", preview).put("unavailable", unavailable)

    fun verifyProject(current: Thread) {
        if (projectId != current.projectId || character != current.character || appId != current.appId ||
            targetId != current.targetId || ownerId != current.ownerId || group != current.group
        ) throw DeliveryError("会話の所属またはキャラクターが変更されています。送信先を確認してください。")
    }

    companion object {
        fun decode(value: JSONObject, localStorage: Boolean = false): Thread {
            val context = value.optJSONObject("context")
            if (isPrivateSurface(value) || value.stringOrNull("deleted_at") != null) throw ProtocolError()
            val agent = value.stringOrNull("agent_id")
            return Thread(
                id = value.requiredStr("id"),
                title = value.textValue("title"),
                // Older sessions can have no character. Keep their stored identity;
                // substituting a default character would change the delivery target.
                character = value.opt("character_name") as? String ?: throw ProtocolError(),
                ownerId = value.requiredStr("user_id"),
                projectId = value.stringOrNull("project_id"),
                agentId = agent,
                implicit = agent != null && agent == context?.stringOrNull("implicit_default_chat_agent_id"),
                appId = value.stringOrNull("app_id"),
                targetId = value.stringOrNull("app_target_id"),
                pinned = value.opt("is_pinned") == true,
                unread = value.opt("is_unread") == true,
                group = value.opt("is_group_chat") == true,
                sharedWithPeople = if (localStorage) value.optBoolean("shared_with_people")
                    else value.children("participants").any {
                        it.opt("participant_type") == "user" && it.opt("status") == "joined" &&
                            it.stringOrNull("participant_id")?.let { id -> id != value.opt("user_id") } == true
                    },
                status = value.stringOrNull("history_status") ?: "idle",
                updated = value.stringOrNull("last_activity") ?: value.textValue("session_start"),
                count = value.optInt("message_count", 0),
                local = localStorage && value.opt("local") == true,
                members = if (localStorage) value.strings("members") else value.children("participants")
                    .filter { it.textValue("status") == "joined" }
                    .mapNotNull { it.stringOrNull("display_name") ?: it.stringOrNull("name") },
                groupCharacters = value.strings("group_character_names"),
                // Only the device index stores the mode; a server row is classified by the list it came from.
                mode = if (localStorage) ChatMode.of(value.stringOrNull("chat_mode")) else null,
                preview = value.textValue("snippet"),
                unavailable = value.opt("unavailable") == true,
            )
        }
    }
}

internal data class Attachment(val name: String, val path: String?, val type: String?, val size: Long?, val project: Boolean) {
    fun explorerPath(projectId: String?): String? = when {
        !project -> path
        path == null || projectId.isNullOrBlank() -> null
        else -> "_projects/project_${segment(projectId)}/$path"
    }

    fun dispatch(ownerId: String, projectId: String?): JSONObject {
        val safe = path?.replace('\\', '/') ?: throw DeliveryError("添付先のパスを確認してください。")
        val parts = safe.split('/')
        if (parts.any { part -> part.isBlank() || part == "." || part == ".." ||
                part.any { it.isISOControl() || it == ':' } } || name != parts.last() ||
            name.any { it.isISOControl() } || size == null || size < 0
        ) throw DeliveryError("添付の保存情報を確認してください。")
        val target = if (project) {
            if (projectId.isNullOrBlank()) throw DeliveryError("プロジェクトの添付を確認してください。")
            "_projects/project_" + segment(projectId) + "/" + safe
        } else {
            if (projectId != null || ownerId.isBlank() ||
                safe != "_users/user_" + segment(ownerId) + "/attachments/" + name
            ) throw DeliveryError("個人添付の所有者と保存先を確認してください。")
            safe
        }
        return json().put("path", target).put("registered", false)
    }

    fun json() = JSONObject().put("name", name).put("path", path)
        .put("mime_type", type).put("size", size).put("kind", "attachment")
        .put("project_relative_path", path.takeIf { project })

    companion object {
        fun decode(entry: JSONObject): Attachment? {
            val relative = entry.stringOrNull("project_relative_path")
            val path = relative ?: entry.stringOrNull("path")
            val name = entry.stringOrNull("name") ?: entry.stringOrNull("file_name")
                ?: entry.stringOrNull("display_name")
                ?: path?.substringAfterLast('/')?.substringAfterLast('\\')?.takeIf { it.isNotBlank() } ?: return null
            return Attachment(name, path, entry.stringOrNull("mime_type"),
                (entry.opt("size") as? Number)?.toLong()?.takeIf { it >= 0 }, relative != null)
        }

        // The attachment endpoint uses positions in the original array, including unnamed files.
        fun messageFiles(metadata: JSONObject, message: JSONObject): List<Attachment> {
            val files = metadata.optJSONArray("attachments")?.takeIf { it.length() > 0 }
                ?: message.optJSONArray("attachments") ?: return emptyList()
            return List(files.length()) { index ->
                val entry = files.optJSONObject(index)
                entry?.let(::decode)
                    ?: Attachment("添付 ${index + 1}", null, entry?.stringOrNull("mime_type"), null, false)
            }
        }
    }
}

/** A work chat, Task, Docs page or WorkRule proposal an AoiDots utterance is about. */
internal data class DeskCard(
    val type: String,
    val id: String,
    val title: String = "",
    val status: String? = null,
    val headline: String? = null,
    val workRule: WorkRuleProposal? = null,
) {
    fun json(): JSONObject = JSONObject().put("type", type).put("id", id).put("title", title)
        .put("status", status).put("headline", headline)
        .apply { workRule?.let { put("work_rule", it.json()) } }

    companion object {
        fun decode(value: JSONObject): DeskCard? {
            val type = value.stringOrNull("type") ?: return null
            if (type == "work_rule") {
                val proposal = value.optJSONObject("work_rule")?.let { WorkRuleProposal.decode(it) } ?: return null
                val id = value.stringOrNull("id") ?: proposal.proposalId
                return DeskCard(
                    type = type,
                    id = id,
                    title = value.textValue("title").ifBlank { proposal.operationLabel },
                    status = value.stringOrNull("status") ?: proposal.status,
                    headline = value.stringOrNull("headline") ?: proposal.ruleText,
                    workRule = proposal,
                )
            }
            if (type !in setOf("chat", "card", "task", "doc")) return null
            val id = value.stringOrNull("id") ?: return null
            return DeskCard(type, id, value.textValue("title"), value.stringOrNull("status"), value.stringOrNull("headline"))
        }
    }
}

internal data class Line(
    val id: String,
    val role: String,
    val text: String,
    val time: String,
    val clientId: String? = null,
    val author: String? = null,
    val senderId: String? = null,
    val model: String? = null,
    val parent: String? = null,
    val branches: Int = 1,
    val branchIndex: Int = 0,
    val attachments: List<Attachment> = emptyList(),
    val kind: String = "message",
    val replyTo: String? = null,
    /** One reply can answer several requests sent in a row. */
    val replies: List<String> = emptyList(),
    val actionId: String? = null,
    val pendingActions: List<String> = emptyList(),
    val failed: Boolean = false,
    val speaker: String? = null,
    val reaction: String? = null,
    /** Visible-text speed after the first token (local engines measure it themselves). */
    val tokensPerSecond: Double? = null,
    val inputTokens: Long? = null,
    val outputTokens: Long? = null,
    val reasoningTokens: Long? = null,
    /** True when reasoning is counted inside output (OpenAI style), false
     * when separate (Gemini thoughts), null when the route did not say. */
    val reasoningIncluded: Boolean? = null,
    val cards: List<DeskCard> = emptyList(),
    val workRuleProposals: List<WorkRuleProposal> = emptyList(),
    val reactions: List<MessageReaction> = emptyList(),
    /** Whether the current user can delete this message. */
    val canDelete: Boolean = false,
) {
    val answers get() = replies.ifEmpty { listOfNotNull(replyTo) }
    val key get() = if (role == "user" && clientId != null) "request:$clientId" else "line:$id"

    fun json(): JSONObject = JSONObject()
        .put("id", id).put("role", role).put("content", text).put("created_at", time)
        .put("client_message_id", clientId).put("sender_display_name", author).put("sender_id", senderId)
        .put("parent_message_id", parent).put("branch_count", branches).put("branch_index", branchIndex)
        .put("kind", kind)
        .put("reply_to_client_message_id", replyTo).put("reply_to_client_message_ids", JSONArray(answers)).put("action_id", actionId)
        .put("pending_action_ids", JSONArray(pendingActions))
        .put("cards", jsonList(cards.map { it.json() }))
        .put("can_delete", canDelete)
        .put("metadata", JSONObject().put("model", model).put("attachments", jsonList(attachments.map { it.json() }))
            .put("error", failed).put("character_name", speaker).put("character_reaction", reaction)
            .put("reactions", jsonList(reactions.map { it.json() }))
            .put("work_rule_proposals", jsonList(workRuleProposals.map { it.json() }))
            .put("generation_metrics", JSONObject().put("tokens_per_second", tokensPerSecond)
                .put("output_tokens", outputTokens).put("prompt_tokens", inputTokens))
            .put("cache_usage", JSONObject().put("reasoning_tokens", reasoningTokens)
                .put("output_includes_reasoning", reasoningIncluded)))

    companion object {
        fun decode(value: JSONObject, session: String): Line {
            if (value.stringOrNull("session_id")?.let { it != session } == true) throw ProtocolError()
            val meta = value.optJSONObject("metadata") ?: JSONObject()
            val usage = ReplyUsage.read(meta)
            return Line(
                id = value.requiredStr("id"), role = value.requiredStr("role"),
                text = value.opt("content") as? String ?: throw ProtocolError(),
                time = value.textValue("created_at"),
                clientId = value.stringOrNull("client_message_id") ?: meta.stringOrNull("client_message_id"),
                author = value.stringOrNull("sender_display_name") ?: meta.stringOrNull("character_name"),
                senderId = value.stringOrNull("sender_id"),
                model = value.stringOrNull("model") ?: meta.stringOrNull("model") ?: meta.stringOrNull("model_name")
                    ?: meta.stringOrNull("llm_model"),
                parent = value.stringOrNull("parent_message_id"), branches = value.optInt("branch_count", 1),
                branchIndex = value.optInt("branch_index", 0),
                attachments = Attachment.messageFiles(meta, value),
                kind = value.stringOrNull("kind") ?: meta.stringOrNull("delivery_kind") ?: "message",
                replyTo = value.stringOrNull("reply_to_client_message_id"),
                replies = value.strings("reply_to_client_message_ids"),
                actionId = value.stringOrNull("action_id"), pendingActions = value.strings("pending_action_ids"),
                failed = meta.opt("error") == true || meta.stringOrNull("error") != null ||
                    meta.opt("cancelled") == true || meta.opt("interrupted") == true ||
                    meta.opt("is_error") == true || meta.opt("status") in setOf("failed", "cancelled", "error") ||
                    meta.opt("generation_status") in setOf("failed", "cancelled", "interrupted", "error"),
                speaker = meta.stringOrNull("character_name"),
                reaction = meta.stringOrNull("character_reaction"),
                reactions = meta.decodeReactions().orEmpty(),
                tokensPerSecond = usage.rate, inputTokens = usage.input, outputTokens = usage.output,
                reasoningTokens = usage.reasoning, reasoningIncluded = usage.reasoningIncluded,
                cards = value.children("cards").mapNotNull { DeskCard.decode(it) },
                workRuleProposals = meta.children("work_rule_proposals").mapNotNull { WorkRuleProposal.decode(it) },
                canDelete = value.opt("can_delete") == true,
            )
        }
    }
}

internal fun transcript(value: JSONObject, session: String): List<Line> = value.checked().objList("messages")
    .filter { it.opt("is_active_branch") != false && it.stringOrNull("deleted_at") == null }
    .map { Line.decode(it, session) }.distinctBy { it.key }

internal fun confirmImport(original: List<Line>, remote: List<Line>, actor: String) {
    val rows = remote.associateBy { it.clientId }
    for (source in original) {
        val saved = rows[source.clientId ?: source.id]
        if (saved == null || saved.role != source.role || saved.text != source.text ||
            (saved.senderId != null && saved.senderId != actor)
        ) throw DeliveryError("端末の履歴と同期先が一致しません。元の会話を端末に残しました。")
    }
}

internal fun requireEntireBranch(rows: List<Line>): List<Line> {
    if (rows.isEmpty()) throw DeliveryError("空の会話は複製できません。")
    val ids = hashSetOf<String>()
    rows.forEach {
        if ((it.parent != null && it.parent !in ids) || !ids.add(it.id)) {
            throw DeliveryError("会話の一部を取得できません。履歴を再読み込みしてください。")
        }
    }
    return rows
}

internal data class SearchMatch(
    val sessionId: String,
    val title: String,
    val status: String,
    val excerpt: String = "",
    val messageId: String? = null,
    val projectId: String? = null,
    val updated: String = "",
    val pinned: Boolean = false,
    val unread: Boolean = false,
    val local: Boolean = false,
    val unavailable: Boolean = false,
) {
    companion object {
        fun from(thread: Thread, excerpt: String = thread.preview, messageId: String? = null) =
            SearchMatch(thread.id, thread.label, thread.status, excerpt, messageId,
                thread.projectId, thread.updated, thread.pinned, thread.unread, thread.local, thread.unavailable)
        fun decode(row: JSONObject) = SearchMatch(row.requiredStr("session_id"), row.textValue("title").ifBlank { "無題の会話" },
            row.stringOrNull("history_status") ?: "idle", row.textValue("snippet"), row.stringOrNull("message_id"),
            row.stringOrNull("project_id"), row.stringOrNull("created_at") ?: row.textValue("last_activity"),
            row.opt("is_pinned") == true)
    }
}

internal fun mergeSearch(remote: List<SearchMatch>, local: List<SearchMatch>, filter: String): List<SearchMatch> =
    (local + remote).filter { filter == "all" || it.status == filter }
        .distinctBy { it.sessionId to it.messageId }.take(50)

internal class DeliveryError(val explanation: String) : Exception(explanation)

internal fun description(error: Throwable): String =
    if (error is DeliveryError) error.explanation else com.aoitalk.mobile.failureMessage(error)

internal data class Character(val slug: String, val name: String, val persona: String, val id: String? = null,
    val avatarUrl: String? = null,
    /** The character's own profile name; [name] can be a management label such as 鳴花ヒメ_U1. */
    val display: String = name,
    /** assistant（エージェント）または roleplay（キャラクター）。未設定はサーバーの既定の assistant。 */
    val type: String = ASSISTANT, val hasModel: Boolean = false) {
    companion object {
        fun read(value: JSONObject): List<Character> = value.objList("characters")
            .filter { it.opt("is_enabled") != false }
            .map {
                val name = it.requiredStr("name")
                val profile = it.optJSONObject("shared_profile_snapshot")?.optJSONObject("profile")
                Character(it.requiredStr("slug"), name, it.textValue("system_prompt"), it.stringOrNull("id"),
                    it.stringOrNull("avatar_url"),
                    it.stringOrNull("display_name") ?: profile?.stringOrNull("name")?.takeIf { value -> value.isNotBlank() } ?: name,
                    characterKind(it.stringOrNull("character_type")), it.opt("has_model") == true)
            }
    }
}

internal data class Agent(val id: String, val label: String, val version: Int) {
    companion object {
        fun read(value: JSONObject) = value.checked().objList("agents")
            .filter { it.textValue("state") == "active" && it.stringOrNull("latest_revision_id") != null }
            .map { Agent(it.requiredStr("id"), it.requiredStr("display_name"), it.getInt("latest_revision_version")) }
    }
}

internal const val LOCAL_LLM = "openai_compatible_local"

internal fun localLabel(label: String, row: JSONObject): String {
    val engine = row.stringOrNull("server_label") ?: row.stringOrNull("server")
    return "ローカルLLM / " + label + (engine?.let { " ($it)" } ?: "")
}

internal data class ModelChoice(
    val provider: String,
    val model: String,
    val label: String,
    val efforts: List<String>,
    val preferred: String?,
    val current: Boolean,
    val runtime: String? = null,
    val activate: Boolean = false,
    val supportsReasoning: Boolean = true,
    val disabled: Boolean = false,
    val runtimeError: String? = null,
) {
    val status get() = when (runtime) {
        "starting" -> "起動中"
        "failed" -> "起動失敗"
        "stopped" -> "停止中"
        "ready" -> "利用可能"
        else -> null
    }

    fun snapshot(effort: String?) = JSONObject().put("provider", provider).put("model", model)
        .ifPresent(
            "reasoning_effort",
            if (!supportsReasoning) null
            else effort?.takeIf { efforts.isEmpty() || it in efforts } ?: preferred,
        )

    fun mainRoute(effort: String?) = JSONObject().put("provider", provider).put("model", model)
        .ifPresent("effort", snapshot(effort).stringOrNull("reasoning_effort"))

    companion object {
        fun restore(route: JSONObject?, options: List<ModelChoice>): ModelChoice? {
            val provider = route?.stringOrNull("provider")?.takeUnless { it == "routing-profile" } ?: return null
            val model = route.stringOrNull("model") ?: return null
            return options.firstOrNull { it.provider == provider && it.model == model }
                ?: ModelChoice(provider, model, model, route.strings("options"),
                    route.stringOrNull("reasoning_effort") ?: route.stringOrNull("effort"), false)
        }

        fun list(catalog: JSONObject): List<ModelChoice> {
            val deployment = catalog.optJSONObject("deployment") ?: JSONObject()
            val fixed = deployment.opt("fixed") == true
            val effective = deployment.optJSONObject("effective")
            val currentProvider = if (fixed) deployment.stringOrNull("effective_provider")
                ?: deployment.stringOrNull("fixed_provider") ?: effective?.stringOrNull("provider")
                else null
            val currentModel = if (fixed) deployment.stringOrNull("effective_model")
                ?: deployment.stringOrNull("fixed_model") ?: effective?.stringOrNull("model")
                else null
            val hidden = catalog.optJSONObject("provider_visibility")?.strings("hidden_provider_ids").orEmpty() +
                deployment.strings("unavailable_provider_ids")
            val allowed = deployment.optJSONArray("allowed_provider_ids")?.let { deployment.strings("allowed_provider_ids") }
            return catalog.objList("providers").flatMap { provider ->
                val name = provider.requiredStr("id")
                if (name == "routing-profile" || hidden.any { it.equals(name, true) } || allowed?.none { it.equals(name, true) } == true ||
                    (fixed && !name.equals(currentProvider, true)) || provider.opt("available") == false ||
                    provider.opt("disabled") == true || provider.opt("unavailable") == true ||
                    (name != LOCAL_LLM && provider.optJSONObject("settings")?.opt("api_key_configured") == false &&
                        !name.equals(currentProvider, true))
                ) return@flatMap emptyList()
                // A selected route can remain in the full catalogue after leaving the chat inventory.
                val options = if (provider.has("chat_models")) provider.children("chat_models") +
                    provider.children("models").filter { it.modelDisabled }
                    else if (name in setOf("openai_compatible_local", "ollama", "sglang")) emptyList()
                    else provider.children("models")
                options.mapNotNull { candidate ->
                    val model = candidate.stringOrNull("id") ?: return@mapNotNull null
                    if (fixed && model != currentModel || !candidate.modelDisabled &&
                        (candidate.opt("disabled") == true || candidate.opt("available") == false || candidate.opt("enabled") == false)
                    ) return@mapNotNull null
                    val choices = if (candidate.opt("supports_reasoning") == false) emptyList()
                        else candidate.strings("reasoning_effort_options")
                    val effort = candidate.stringOrNull("reasoning_effort_default")?.takeIf { it in choices }
                        ?: choices.firstOrNull()
                    val local = name == LOCAL_LLM
                    val runtime = candidate.stringOrNull("runtime_state").takeIf { local }
                    if (runtime == "not_installed" && !candidate.modelDisabled) return@mapNotNull null
                    val title = candidate.stringOrNull("label") ?: model
                    val label = if (local) localLabel(title, candidate)
                        else (provider.stringOrNull("label") ?: name) + " / " + title
                    ModelChoice(name, model, label, choices, effort,
                        name.equals(currentProvider, true) && model == currentModel, runtime,
                        local && !fixed && candidate.opt("server") == "basalt",
                        supportsReasoning = candidate.opt("supports_reasoning") != false &&
                            (choices.isNotEmpty() || !candidate.has("reasoning_effort_options")),
                        disabled = candidate.modelDisabled,
                        runtimeError = candidate.stringOrNull("runtime_error"))
                }
            }.distinctBy { it.provider to it.model }
        }
    }
}

/**
 * Token usage of one reply, from whichever record its route kept: local
 * engines store generation_metrics (their own decode speed), API and CLI
 * routes store the provider's cache_usage with timing when streamed.
 */
internal data class ReplyUsage(
    val input: Long?, val output: Long?, val reasoning: Long?,
    val reasoningIncluded: Boolean?, val rate: Double?,
) {
    companion object {
        private fun JSONObject?.count(key: String) =
            (this?.opt(key) as? Number)?.toLong()?.takeIf { it > 0 }

        fun read(meta: JSONObject): ReplyUsage {
            val local = meta.optJSONObject("generation_metrics")
            val provider = meta.optJSONObject("cache_usage")
            val output = local.count("output_tokens") ?: provider.count("output_tokens")
            val reasoning = provider.count("reasoning_tokens")
            val flag = provider?.opt("output_includes_reasoning")
            val reasoningIncluded = when {
                flag == true || (flag as? Number)?.toInt() == 1 -> true
                flag == false || (flag as? Number)?.toInt() == 0 -> false
                provider?.opt("cache_provider") == "gemini" -> false
                else -> null
            }
            var rate = (local?.opt("tokens_per_second") as? Number)?.toDouble()?.takeIf { it.isFinite() && it > 0 }
            if (rate == null && output != null) {
                // Reasoning tokens come before the first visible token, so the
                // speed counts only the visible text after that first token.
                val duration = provider.count("duration_ms")
                val first = provider.count("ttft_ms")
                val visible = output - if (reasoningIncluded == false) 0 else (reasoning ?: 0)
                if (duration != null && first != null && duration > first && visible > 0) {
                    rate = visible / ((duration - first) / 1000.0)
                }
            }
            return ReplyUsage(local.count("prompt_tokens") ?: provider.count("input_tokens"),
                output, reasoning, reasoningIncluded, rate)
        }
    }
}

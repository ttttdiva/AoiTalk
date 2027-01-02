package com.aoitalk.mobile.chat

import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.RequestError
import kotlinx.coroutines.CancellationException
import org.json.JSONObject
import java.text.Normalizer

internal enum class MentionKind(val wire: String, val label: String) {
    TASK("task", "タスク"),
    CHAT_SESSION("chat_session", "チャットセッション"),
    DOCS("docs", "Docs"),
    FILE("file", "ファイル"),
    PROJECT("project", "プロジェクト"),
    APP("app", "App");

    companion object {
        fun fromWire(value: String): MentionKind? = entries.firstOrNull { it.wire == value }
    }
}

internal data class ComposerMention(
    val type: MentionKind,
    val id: String,
    val name: String,
) {
    fun canonicalToken(): String = if (type == MentionKind.DOCS) {
        "[[node:$id|$name]]"
    } else {
        "@[[${type.wire}:$id:$name]]"
    }

    fun json(): JSONObject = JSONObject()
        .put("type", type.wire)
        .put("id", id)
        .put("name", name)

    companion object {
        fun decode(row: JSONObject): ComposerMention? {
            val kind = MentionKind.fromWire(row.textValue("type")) ?: return null
            val id = row.textValue("id").trim()
            val name = row.textValue("name").trim()
            if (id.isBlank() || name.isBlank() || hasInvalidMentionChars(id) || hasInvalidMentionChars(name)) return null
            return ComposerMention(kind, id, name)
        }
    }
}

internal data class MentionTrigger(
    val query: String,
    val start: Int,
    val end: Int,
    val kind: MentionKind? = null,
)

internal val referenceCommands = mapOf(
    "/task" to MentionKind.TASK, "/chat" to MentionKind.CHAT_SESSION, "/docs" to MentionKind.DOCS,
)
private val referencePattern = Regex("(?:^|[\\s、。])(/task|/chat|/docs)[ \\t　]+([^\\r\\n@\\[\\]]{0,100})$", RegexOption.IGNORE_CASE)

internal fun slashReference(text: String, cursor: Int): MentionTrigger? {
    if (isMaskingText(text)) return null
    val match = referencePattern.find(text.take(cursor)) ?: return null
    val command = match.groups[1] ?: return null
    return MentionTrigger(match.groupValues[2].trim(), command.range.first, cursor, referenceCommands[command.value.lowercase()])
}

internal data class MentionSearchResult(
    val items: List<ComposerMention>,
    val failed: Boolean,
)

private val MENTION_TRIGGER_RE = Regex("(?:^|[\\s、。])@([^\\s@\\[\\]]{0,100})$")

private fun hasInvalidMentionChars(value: String): Boolean =
    value.any { it == ']' || it.isISOControl() }

internal fun detectMentionTrigger(text: String, cursor: Int): MentionTrigger? {
    if (isMaskingText(text)) return null
    val end = cursor.coerceIn(0, text.length)
    val before = text.substring(0, end)
    val match = MENTION_TRIGGER_RE.find(before) ?: return null
    val q = match.groupValues[1]
    return MentionTrigger(query = q, start = end - q.length - 1, end = end)
}

internal fun insertMention(text: String, trigger: MentionTrigger, item: ComposerMention): Pair<String, Int> {
    val safeStart = trigger.start.coerceIn(0, text.length)
    val safeEnd = trigger.end.coerceIn(safeStart, text.length)
    val replacement = item.canonicalToken() + " "
    val next = text.substring(0, safeStart) + replacement + text.substring(safeEnd)
    return next to (safeStart + replacement.length)
}

internal fun retainedMentions(text: String, items: List<ComposerMention>): List<ComposerMention> {
    if (items.isEmpty() || isMaskingText(text)) return emptyList()
    val seen = linkedSetOf<Pair<MentionKind, String>>()
    return items.filter { item ->
        item.type != MentionKind.DOCS && text.contains(item.canonicalToken()) && seen.add(item.type to item.id)
    }
}

private fun normalizeSearch(value: String): String =
    Normalizer.normalize(value, Normalizer.Form.NFKC).lowercase()

// Search hits use message:… and session:… ids. Never insert a message id as a conversation.
private fun conversationId(row: JSONObject): String = row.textValue("session_id").trim().ifBlank {
    row.textValue("id").trim().removePrefix("session:").takeUnless { it.startsWith("message:") }.orEmpty()
}

internal fun matchMentionRows(rows: List<JSONObject>, type: MentionKind, query: String): List<ComposerMention> {
    val term = normalizeSearch(query)
    val items = rows.mapNotNull { row ->
        if (row.optBoolean("is_shortcut", false)) return@mapNotNull null
        val id = when (type) {
            MentionKind.FILE -> row.textValue("path")
            MentionKind.CHAT_SESSION -> conversationId(row)
            else -> row.textValue("id")
        }.trim()
        val label = if (type == MentionKind.CHAT_SESSION) row.textValue("title").ifBlank { row.textValue("name") }
            else row.textValue("name").ifBlank { row.textValue("title") }
        val name = label.trim()
            .replace(Regex("[\\r\\n\\]]"), " ")
        if (name.isBlank() || id.isBlank() || hasInvalidMentionChars(id) || hasInvalidMentionChars(name)) {
            return@mapNotNull null
        }
        if (term.isNotEmpty()) {
            val label = normalizeSearch("$name $id")
            val compactId = id.replace("-", "").lowercase()
            if (!label.contains(term) && !compactId.startsWith(term)) return@mapNotNull null
        }
        ComposerMention(type, id, name)
    }
    return (if (type == MentionKind.CHAT_SESSION) items.distinctBy { it.id } else items).take(8)
}

internal suspend fun searchMentions(
    client: MobileClient,
    kind: MentionKind,
    query: String,
    projectId: String?,
    sessionId: String?,
): MentionSearchResult {
    val project = projectId?.takeIf { it.isNotBlank() }
    val actor = client.userId.takeIf { it.isNotBlank() }
    return try {
        val rows = when (kind) {
            MentionKind.FILE -> {
                if (query.isEmpty() || (project == null && actor == null)) return MentionSearchResult(emptyList(), false)
                val root = if (project != null) "_projects/project_$project" else "_users/user_$actor"
                client.get(
                    "/api/explorer/search",
                    mapOf("root" to root, "q" to query, "limit" to "8", "mode" to "name"),
                ).obj().children("results").filter { it.textValue("path").startsWith("$root/") }
            }
            MentionKind.TASK -> {
                val arr = client.get("/api/tasks", buildMap {
                    if (project != null) put("project_id", project)
                    put("projection", "compact")
                    put("search", query)
                    put("limit", "8")
                }).array()
                List(arr.length()) { arr.optJSONObject(it) }.filterNotNull()
            }
            MentionKind.PROJECT -> client.get("/api/projects").obj().children("projects")
            MentionKind.APP -> client.get("/api/apps", project?.let { mapOf("project_id" to it) }.orEmpty()).obj().children("apps")
            MentionKind.CHAT_SESSION -> {
                val params = buildMap {
                    put("limit", "50")
                    if (project != null) put("project_id", project)
                    if (query.isBlank()) put("offset", "0") else put("q", query)
                }
                val hits = if (query.isBlank()) {
                    client.get("/api/conversations", params).obj().children("conversations")
                } else {
                    client.get("/api/conversations/search", params).obj().children("results")
                }
                hits.filter { row ->
                    val id = conversationId(row)
                    id.isNotBlank() && id != sessionId && (project == null || row.textValue("project_id") == project)
                }
            }
            MentionKind.DOCS -> client.get("/api/docs/search", buildMap {
                if (project != null) put("project", project)
                put("q", query)
                put("limit", "8")
            }).obj().children("results")
        }
        MentionSearchResult(matchMentionRows(rows, kind, query), false)
    } catch (error: Exception) {
        if (error is CancellationException) throw error
        MentionSearchResult(emptyList(), !(kind == MentionKind.DOCS && error is RequestError && error.status == 404))
    }
}

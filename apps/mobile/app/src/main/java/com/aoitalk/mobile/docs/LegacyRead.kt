package com.aoitalk.mobile.docs

import com.aoitalk.mobile.*
import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID

internal const val ARCHIVE_SCHEMA = 3
internal fun privateId(raw: String?): String? = raw?.takeIf {
    it.length == 36 && runCatching { UUID.fromString(it).toString() == it }.getOrDefault(false)
}

internal fun intentStorageKey(server: String, actor: String): String {
    val json = JSONArray(listOf(server, actor)).toString().replace("\\/", "/")
    val suffix = buildString {
        var index = 0
        while (index < json.length) {
            val code = json.codePointAt(index)
            append(code.toString(16).padStart(6, '0'))
            index += Character.charCount(code)
        }
    }
    return "aoitalk_chat_intent_confirmation_enabled.$suffix"
}

internal fun previousAppearance(avatar: String?, wave: String?, intent: String?) = JSONObject()
    .put("avatar", avatar == "true").put("wave", wave != "false").put("intent", intent == "true")

/** A pointer into the original encrypted-at-rest upgrade boundary, never the
 * actual outbox payload. No labels are inferred from the unverified contents. */
internal data class LegacyTarget(
    val operation: String, val table: String, val action: String, val entity: String,
    val target: String, val library: String?, val project: String?, val privateCreate: Boolean = false,
)

internal fun legacyTarget(row: JSONObject, actor: String): LegacyTarget? {
    if (actor.isBlank() || row.opt("auth_scope") != "auth:$actor") return null
    if (!row.has("blocked_reason") || !row.isNull("blocked_reason") ||
        row.str("last_error").startsWith("quarantine:")) return null
    val table = row.str("table_name")
    if (table !in setOf("knowledge_nodes", "tasks", "projects", "spaces")) return null
    val operation = row.stringOrNull("op_id") ?: return null
    val entity = privateId(row.stringOrNull("entity_id")) ?: return null
    val action = row.str("action")
    if (action !in setOf("create", "update", "delete")) return null
    val scope = row.stringOrNull("docs_scope_key")
    if (table == "knowledge_nodes") {
        val parts = scope?.split("|project:") ?: return null
        if (parts.size != 2) return null
        val library = privateId(parts[0]) ?: return null
        val project = if (parts[1].isNotEmpty()) privateId(parts[1]) ?: return null else null
        if ((!row.isNull("project_id") && row.opt("project_id") != project) ||
            (!row.isNull("docs_library_id") && row.opt("docs_library_id") != library)) return null
        val target = if (action == "create") privateId(row.stringOrNull("parent_id")) ?: return null else entity
        return LegacyTarget(operation, table, action, entity, target, library, project)
    }
    if (!row.isNull("docs_scope_key")) return null
    val project = row.stringOrNull("project_id")?.let { privateId(it) ?: return null }
    if (action == "create" && (table != "tasks" || project == null)) return null
    val target = if (table == "tasks" && action == "create") requireNotNull(project) else entity
    return LegacyTarget(operation, table, action, entity, target, null, project)
}

internal fun LegacyTarget.membershipMatches(row: JSONObject, user: String): Boolean =
    library != null && row.opt("auth_scope") == "auth:$user" &&
        row.opt("scope_id") == library && row.opt("scope_key") == "$library|project:" + project.orEmpty() &&
        row.has("project_id") && (if (project == null) row.isNull("project_id") else row.opt("project_id") == project) &&
        row.opt("entity_key") == target && row.opt("table_name") == table &&
        row.opt("state") == "active" && row.opt("access") in setOf("write", "owner") &&
        (row.opt("read_only") == 0L || row.opt("read_only") == 0 || row.opt("read_only") == false)

internal fun LegacyTarget.liveNodeMatches(node: JSONObject): Boolean =
    table == "knowledge_nodes" && library != null && node.opt("id") == target &&
        node.opt("docs_library_id") == library && node.has("project_id") &&
        (if (project == null) node.isNull("project_id") else node.opt("project_id") == project) &&
        node.opt("permission") in setOf("write", "owner") && node.isNull("archived_at")

internal suspend fun MobileClient.legacyGet(path: String, query: Map<String, String> = emptyMap()): JSONObject {
    val response = get(path, query, cache = false)
    if (!online.value || response.offline || response.status != 200) throw RequestError(403)
    return response.obj()
}

internal suspend fun MobileClient.requireLegacyActor() {
    if (!online.value) throw RequestError(403)
    val session = legacyGet("/api/v2/session")
    if (session.opt("authenticated") != true || session.optJSONObject("user")?.opt("id") != userId) throw RequestError(403)
}

private suspend fun MobileClient.canEditProject(id: String): Boolean {
    val response = legacyGet("/api/projects/" + segment(id))
    val project = response.optJSONObject("project") ?: response
    return project.opt("id") == id && project.isNull("deleted_at") && granted(project, userId, role, "read") &&
        granted(project, userId, role, "write")
}

internal suspend fun MobileClient.authorizeEdit(reference: LegacyTarget) {
    if (reference.privateCreate) return verifyPrivateCreate(reference)
    val id = reference.target
    val allowed = when (reference.table) {
        "knowledge_nodes" -> {
            val query = buildMap {
                put("parent_id", id)
                put("limit", "1")
                reference.project?.let { put("project_id", it) }
            }
            val node = legacyGet("$DOCS/browse", query).optJSONObject("parent")
            node != null && reference.liveNodeMatches(node)
        }
        "tasks" -> if (reference.action == "create") canEditProject(id) else {
            val response = legacyGet("/api/tasks/" + segment(id))
            val task = response.optJSONObject("task") ?: response
            val project = privateId(task.stringOrNull("project_id"))
            task.opt("id") == id && task.isNull("deleted_at") && project != null &&
                (reference.project == null || reference.project == project) && canEditProject(project)
        }
        "projects" -> canEditProject(id)
        "spaces" -> {
            val data = legacyGet("/api/spaces/" + segment(id))
            data.opt("id") == id && data.opt("can_write") == true
        }
        else -> false
    }
    if (!allowed) throw RequestError(403)
}

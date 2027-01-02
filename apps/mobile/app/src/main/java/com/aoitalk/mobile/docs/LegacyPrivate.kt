package com.aoitalk.mobile.docs

import com.aoitalk.mobile.*
import org.json.JSONObject
import java.util.UUID

private fun isCreatedId(value: String): Boolean = privateId(value) != null && UUID.fromString(value).let {
    it.version() == 4 && it.variant() == 2
}
private fun JSONObject.hasNulls(vararg names: String) = names.all { has(it) && isNull(it) }
private fun JSONObject.onlyFields(vararg names: String) = keys().asSequence().all { it in names }
private fun JSONObject.zero(field: String) = opt(field) == 0L || opt(field) == 0
private fun JSONObject.createdOnce() = stringOrNull("created_at") != null && opt("created_at") == opt("updated_at")
private fun JSONObject.parsed(field: String): JSONObject? = stringOrNull(field)?.let {
    runCatching { JSONObject(it) }.getOrNull()
}

internal fun initialCreate(operation: JSONObject, actor: String, table: String, id: String): Boolean =
    actor.isNotBlank() && operation.opt("auth_scope") == "auth:$actor" &&
        operation.opt("table_name") == table && operation.opt("entity_id") == id && isCreatedId(id) &&
        operation.opt("action") == "create" && isCreatedId(operation.str("op_id")) &&
        operation.zero("retry_count") &&
        operation.hasNulls("base_updated_at", "base_payload", "conflict_payload", "last_error",
            "blocked_reason", "docs_scope_key", "v3_op_id", "v3_op_seq", "v3_sent_digest")

internal fun privateProject(row: JSONObject, payload: JSONObject): Boolean {
    // buildLocalProject has no owner/slug from the server. It is not enough
    // for a cached server project merely to be absent from a current listing.
    if (!row.hasNulls("space_id", "owner_id", "deleted_at", "is_participating", "storage_used_mb") ||
        row.opt("slug") != "" || !row.createdOnce() || !row.zero("is_completed") ||
        !payload.onlyFields("name", "description", "space_id", "is_completed", "storage_quota_mb", "project_metadata") ||
        !payload.hasNulls("space_id") || payload.opt("is_completed") != false ||
        payload.stringOrNull("name") == null || payload.opt("name") != row.opt("name") ||
        payload.opt("description") != row.opt("description")) return false
    val metadata = payload.optJSONObject("project_metadata")
    if (metadata == null) return payload.isNull("project_metadata") && row.isNull("project_metadata")
    return metadata.onlyFields("color") && metadata.opt("color") == row.parsed("project_metadata")?.opt("color")
}

internal fun privateTask(row: JSONObject, payload: JSONObject, project: String): Boolean {
    if (!row.hasNulls("created_by", "parent_task_id", "deleted_at", "archived_at") ||
        !row.createdOnce() || row.opt("source") != "mobile" ||
        row.opt("project_id") != project || payload.opt("project_id") != project ||
        payload.opt("source") != "mobile" || payload.stringOrNull("title") == null ||
        payload.opt("title") != row.opt("title") || payload.opt("description") != row.opt("description") ||
        !payload.hasNulls("parent_task_id") || payload.optJSONArray("assignee_ids")?.length() != 0 ||
        payload.optJSONArray("tag_ids")?.length() != 0) return false
    val metadata = row.parsed("task_metadata") ?: return false
    return metadata.opt("mobile_sync_status") == "pending" &&
        !metadata.has("shared") && metadata.optJSONArray("mobile_cached_tags")?.length() in listOf(null, 0) &&
        payload.onlyFields("project_id", "title", "description", "status", "priority", "start_at", "end_at",
            "all_day", "auto_close_on_due", "reminder_offsets", "notifications_enabled", "estimated_hours",
            "parent_task_id", "tag_ids", "assignee_ids", "recurrence_rrule", "recurrence_timezone", "task_metadata",
            "sort_order", "source")
}

internal fun privateSession(row: JSONObject, actor: String, session: String): Boolean {
    val meta = row.parsed("session_metadata") ?: return false
    return actor.isNotBlank() && row.opt("user_id") == actor && row.opt("id") == session && isCreatedId(session) &&
        row.hasNulls("project_id", "deleted_at") && row.zero("is_group_chat") &&
        (meta.opt("local_only") == true || meta.opt("local_only") == 1) &&
        meta.opt("user_deleted") != true && meta.isNull("remote_session_id") && meta.isNull("promoted_session_id")
}

/** Only a verified, unshared, first-create pair can take the 404 path.
 * A positive lookup, a 403 or an ambiguous transport result never qualifies
 * as evidence that the data is private. */
internal suspend fun MobileClient.verifyPrivateCreate(reference: LegacyTarget) {
    if (!reference.privateCreate || reference.action != "create" || reference.table !in setOf("tasks", "projects")) {
        throw RequestError(403)
    }
    suspend fun inspect(path: String): JSONObject? = try {
        legacyGet(path)
    } catch (failure: RequestError) {
        if (failure.status != 404) throw failure
        null
    }
    val task = if (reference.table == "tasks") inspect("/api/tasks/" + segment(reference.entity)) else null
    if (task != null) {
        val record = task.optJSONObject("task") ?: task
        if (record.opt("id") != reference.entity || record.opt("project_id") != reference.project ||
            !record.isNull("deleted_at")) throw RequestError(403)
    }
    val id = reference.target
    val remote = inspect("/api/projects/" + segment(id))
    if (remote == null) {
        if (task != null) throw RequestError(403)
        return
    }
    val project = remote.optJSONObject("project") ?: remote
    if (project.opt("id") != id || !project.isNull("deleted_at") ||
        !granted(project, userId, role, "read") || !granted(project, userId, role, "write")) throw RequestError(403)
}

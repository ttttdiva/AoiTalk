package com.aoitalk.mobile

import android.database.Cursor
import com.aoitalk.mobile.docs.privateId
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.time.Instant
import java.time.LocalDateTime
import java.time.ZoneOffset
import java.util.UUID

private const val LOCAL_PROJECT = "local-default-project"
private const val RECEIPTS = "guest:expo-restored:v1"

internal data class GuestCandidate(val key: String, val task: Boolean, val label: String, val content: String)

private fun String.localId() = privateId(this) != null && UUID.fromString(this).let {
    it.version() == 4 && it.variant() == 2
}

private fun JSONObject.metadata(name: String): JSONObject? = (opt(name) as? String)?.let { raw ->
    runCatching { JSONObject(raw) }.getOrNull()
}

private fun JSONObject.unassigned(vararg fields: String) = fields.all { isNull(it) } &&
    keys().asSequence().none { it.startsWith("__aoitalk_general_sync_") }

internal fun anonymousProject(row: JSONObject): Boolean =
    row.opt("id") == LOCAL_PROJECT && row.has("owner_id") && row.has("space_id") && row.has("deleted_at") &&
        row.unassigned("owner_id", "space_id", "deleted_at") &&
        row.metadata("project_metadata")?.let { it.opt("local_only") == true && it.unassigned("auth_scope", "owner_id") } == true

private fun timestampUtc(value: String): Instant? =
    runCatching { Instant.parse(value) }.getOrNull()
        ?: runCatching { LocalDateTime.parse(value).toInstant(ZoneOffset.UTC) }.getOrNull()

internal fun anonymousTask(row: JSONObject): GuestCandidate? {
    // The local editor cannot represent cancellation. Leave these records
    // intact in Expo rather than scheduling a reminder for a stopped task.
    if (row.stringOrNull("status")?.lowercase() in setOf("cancelled", "canceled")) return null
    val id = row.stringOrNull("id") ?: return null
    val meta = row.metadata("task_metadata") ?: return null
    if (!id.localId() || row.opt("project_id") != LOCAL_PROJECT || !row.has("created_by") ||
        !row.has("deleted_at") || !row.unassigned("created_by", "deleted_at", "archived_at", "parent_task_id") ||
        meta.opt("mobile_sync_status") != "local_only" ||
        !meta.unassigned("auth_scope", "owner_id", "user_id", "server_fingerprint")) return null
    val title = row.stringOrNull("title") ?: return null
    val schedule = GuestSchedule.parse(row.stringOrNull("start_at").orEmpty(),
        row.stringOrNull("end_at").orEmpty(), row.optInt("all_day") == 1 || row.opt("all_day") == true) ?: return null
    val key = "expo-task-" + sha256(id.toByteArray())
    val task = JSONObject().put("id", key).put("title", title)
        .put("memo", row.opt("description") as? String ?: "")
        .put("done", row.opt("status") in setOf("closed", "completed", "done") || row.stringOrNull("completed_at") != null)
    GuestAlerts.read(row, expo = true).put(task)
    return GuestCandidate(key, true, title, schedule.put(task).toString())
}

internal fun anonymousMessage(row: JSONObject, localProject: Boolean): GuestCandidate? {
    val id = row.stringOrNull("id") ?: return null
    val session = row.stringOrNull("session_id") ?: return null
    if (!id.localId() || !session.localId() || row.opt("role") != "user" || row.opt("user_id") != "" ||
        !row.has("project_id") || !row.has("deleted_at") || !row.has("session_deleted") ||
        !row.unassigned("deleted_at", "session_deleted", "agent_id") || row.optInt("is_group_chat", -1) != 0 ||
        (!row.isNull("is_active_branch") && row.optInt("is_active_branch") != 1)) return null
    if (!row.isNull("project_id") && !(localProject && row.opt("project_id") == LOCAL_PROJECT)) return null
    val context = row.metadata("session_metadata") ?: return null
    val meta = row.metadata("message_metadata") ?: return null
    if (context.opt("local_only") != true || context.opt("user_deleted") == true ||
        !context.unassigned("remote_session_id", "promoted_session_id", "promoted_to_session_id", "auth_scope", "user_id", "app_id") ||
        meta.opt("local_only") != true || meta.opt("anonymous_only") != true || meta.opt("pending") != false ||
        meta.opt("message_state") != "local-draft" || meta.opt("delivery_route") != "server" ||
        meta.opt("direct_cloud") == true || !meta.unassigned("dispatch_auth_scope", "dispatch_server_fingerprint",
            "auth_scope", "user_id", "owner_id", "server_fingerprint", "remote_id", "app_id")) return null
    val payload = meta.optJSONObject("pending_dispatch")?.optJSONObject("payload")
    for (source in listOfNotNull(meta, payload)) {
        if (!source.isNull("project_id") && !(localProject && source.opt("project_id") == LOCAL_PROJECT)) return null
        if (!source.unassigned("context_project_hint_id", "app_id", "app_target_id", "job_question_reply", "expected_agent_id")) return null
    }
    val text = row.stringOrNull("content") ?: return null
    val key = "expo-chat-" + sha256((session + ":" + id).toByteArray())
    val updated = timestampUtc(row.stringOrNull("updated_at") ?: row.stringOrNull("created_at").orEmpty())
    val note = JSONObject().put("id", key).put("title", "").put("body", text)
        .put("updated", updated?.toEpochMilli() ?: 0L)
    return GuestCandidate(key, false, text.take(100), note.toString())
}

private fun Cursor.guestRow(): JSONObject = JSONObject().also { result ->
    for (i in 0 until columnCount) {
        result.put(getColumnName(i), when (getType(i)) {
            Cursor.FIELD_TYPE_STRING -> getString(i)
            Cursor.FIELD_TYPE_INTEGER -> getLong(i)
            Cursor.FIELD_TYPE_NULL -> JSONObject.NULL
            else -> throw IllegalArgumentException()
        })
    }
}

internal fun appendGuestRows(current: JSONObject?, key: String, candidates: List<GuestCandidate>): JSONObject {
    val entry = current ?: JSONObject().put(key, JSONArray())
    val rows = entry.getJSONArray(key)
    val ids = (0 until rows.length()).map { rows.getJSONObject(it).getString("id") }.toMutableSet()
    for (candidate in candidates) {
        if (ids.add(candidate.key)) rows.put(JSONObject(candidate.content))
    }
    return entry
}

/** Import only separately attributable anonymous text. The old database, outbox,
 * authenticated archives and delivery queues are never changed. */
internal class GuestImport(private val store: MemoryStore) {
    private val old by lazy { ExistingMobile(store.reminderContext) }

    private fun unclaimed(): Boolean = store.readableDatabase.rawQuery(
        "SELECT 1 FROM objects WHERE slot IN (?,?) LIMIT 1", arrayOf(SERVER_TITLE, REAUTH_PRINCIPAL),
    ).use { !it.moveToFirst() }

    fun scan(): List<GuestCandidate> {
        if (!unclaimed()) return emptyList()
        val file = old.guestSource() ?: return emptyList()
        val receipts = store.load(RECEIPTS) ?: JSONObject()
        return file.openLegacyDatabase().use { db ->
            check(db.isReadOnly)
            val rows = mutableListOf<GuestCandidate>()
            fun table(name: String) = db.rawQuery(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", arrayOf(name),
            ).use { it.moveToFirst() }
            val local = table("projects") && db.rawQuery(
                "SELECT id, owner_id, space_id, deleted_at, project_metadata FROM projects WHERE id=?",
                arrayOf(LOCAL_PROJECT),
            ).use { it.moveToFirst() && anonymousProject(it.guestRow()) } && old.neverSynced(db, "projects", LOCAL_PROJECT)
            if (local && table("tasks")) {
                db.rawQuery("""SELECT id, project_id, title, description, created_by, deleted_at, archived_at,
                    parent_task_id, task_metadata, status, completed_at, start_at, end_at, all_day,
                    notifications_enabled, reminder_offsets FROM tasks
                    WHERE project_id=? AND created_by IS NULL AND deleted_at IS NULL AND archived_at IS NULL""",
                    arrayOf(LOCAL_PROJECT)).use { cursor ->
                    while (cursor.moveToNext()) {
                        val row = cursor.guestRow()
                        val item = anonymousTask(row) ?: continue
                        if (!receipts.has(item.key) && old.neverSynced(db, "tasks", row.text("id"))) rows.add(item)
                    }
                }
            }
            if (table("conversation_sessions") && table("conversation_messages")) {
                db.rawQuery("""SELECT s.user_id, s.project_id, s.is_group_chat, s.agent_id, s.session_metadata,
                    s.deleted_at AS session_deleted, m.id, m.session_id, m.role, m.content, m.message_metadata,
                    m.is_active_branch, m.created_at, m.updated_at, m.deleted_at
                    FROM conversation_sessions s JOIN conversation_messages m ON m.session_id=s.id
                    WHERE s.user_id='' AND s.deleted_at IS NULL AND m.deleted_at IS NULL AND m.role='user'
                    AND (s.project_id IS NULL OR s.project_id=?) ORDER BY m.created_at DESC""",
                    arrayOf(LOCAL_PROJECT)).use { cursor ->
                    while (cursor.moveToNext()) {
                        val row = cursor.guestRow()
                        val item = anonymousMessage(row, local) ?: continue
                        if (!receipts.has(item.key) && old.neverSynced(db, "conversation_sessions", row.text("session_id")) &&
                            old.neverSynced(db, "conversation_messages", row.text("id"))) rows.add(item)
                    }
                }
            }
            rows
        }
    }

    suspend fun restore(chosen: List<GuestCandidate>, allowed: () -> Boolean): Int = withContext(Dispatchers.IO) {
        guestAccess.withLock {
            guestTaskLock.withLock {
                check(allowed())
                val fresh = scan().associateBy { it.key }
                val accepted = chosen.distinctBy { it.key }.map { checkNotNull(fresh[it.key]?.takeIf { row -> row == it }) }
                ensureActive()
                store.transaction {
                    check(allowed() && unclaimed() && old.guestSource() != null)
                    val receipts = store.load(RECEIPTS) ?: JSONObject()
                    val pending = accepted.filterNot { receipts.has(it.key) }
                    for ((task, records) in pending.groupBy { it.task }) {
                        val slot = if (task) GUEST_TASK_SLOT else guestSlot
                        val key = if (task) "tasks" else "drafts"
                        store.store(slot, appendGuestRows(store.load(slot), key, records))
                    }
                    for (row in pending) receipts.put(row.key, true)
                    store.store(RECEIPTS, receipts)
                    pending.size
                }.also { if (accepted.any { it.task }) runCatching { GuestReminders.refresh(store) } }
            }
        }
    }
}

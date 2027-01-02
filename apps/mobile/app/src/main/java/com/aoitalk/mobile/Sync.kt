package com.aoitalk.mobile

import android.content.ContentValues
import android.database.sqlite.SQLiteDatabase
import android.os.SystemClock
import android.util.Log
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.YearMonth
import java.time.ZoneOffset
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicBoolean

private val documents = setOf("knowledge_nodes", "knowledge_supertags", "knowledge_node_supertags",
    "knowledge_supertag_fields", "knowledge_fields", "knowledge_field_values", "knowledge_node_placements",
    "knowledge_edges")
private val general = setOf("spaces", "projects", "tasks", "task_occurrences", "time_entries",
    "conversation_sessions", "conversation_messages", "record_tables", "record_fields", "record_rows")
private val tables = general + documents
internal const val SYNC_PULL_TIMEOUT_SECONDS = 90L
internal const val SYNC_TRANSIENT_MAX_ATTEMPTS = 3
private const val PULL_VERSION = 4
private const val PULL_MAX_AGE_MILLIS = 60 * 60_000L
private const val PULL_RESTARTS = 2
private const val SWEEP_ROWS = 5_000
private const val PULL_ATTEMPTS = 10
private const val RESUME_INTERVAL_MILLIS = 60_000L
private const val FRESH_INTERVAL_MILLIS = 10 * 60_000L
private const val NODES = "knowledge_nodes"
private const val SYNC_LOG_TAG = "AoiTalkSync"

internal fun formatSyncFailureLog(
    phase: String,
    table: String?,
    route: String?,
    error: Throwable,
): String {
    val category = failureCategory(error)
    val status = (error as? RequestError)?.status?.toString() ?: "-"
    val code = (error as? RequestError)?.code ?: "-"
    val detail = error.message?.replace("\r", " ")?.replace("\n", " ")?.take(160) ?: "-"
    return "sync_failed phase=$phase table=${table ?: "-"} category=$category " +
        "error=${error.javaClass.simpleName} status=$status code=$code route=${route ?: "-"} message=$detail"
}

internal suspend fun <T> withTransientRetry(
    maxAttempts: Int = SYNC_TRANSIENT_MAX_ATTEMPTS,
    delayMs: (Int) -> Long = { attempt -> 1000L * attempt },
    onRetry: (attempt: Int, error: Throwable) -> Unit = { _, _ -> },
    block: suspend () -> T,
): T {
    require(maxAttempts >= 1)
    var attempt = 1
    while (true) {
        try {
            return block()
        } catch (error: CancellationException) {
            throw error
        } catch (error: Throwable) {
            if (!isTransient(error) || attempt >= maxAttempts) throw error
            onRetry(attempt, error)
            val wait = delayMs(attempt)
            if (wait > 0) delay(wait)
            attempt++
        }
    }
}

/** A restart of the server takes one to two minutes; ten attempts wait about two and a half. */
internal fun pullRetryDelay(attempt: Int): Long = minOf(1000L shl (attempt - 1).coerceIn(0, 5), 30_000L)

private fun logSyncInfo(message: String) {
    runCatching { Log.i(SYNC_LOG_TAG, message) }
}

private fun logSyncWarning(message: String) {
    runCatching { Log.w(SYNC_LOG_TAG, message) }
}

/**
 * What the v2 pull asks for, in order: only tables that a screen reads from
 * this device. Conversations, time entries and record tables are always read
 * online; pulling them took hundreds of requests and no screen used the rows.
 * v2 also has no `spaces` table and answers HTTP 400 when it is requested.
 */
internal val v2General = listOf("projects", "tasks", "task_occurrences")
internal val v2Docs = listOf(NODES, "knowledge_supertags", "knowledge_node_supertags",
    "knowledge_supertag_fields", "knowledge_fields", "knowledge_field_values", "knowledge_edges")
internal val v2Tables = v2General + v2Docs

/** The server side of a paged pull moved on. The saved position is useless; the rows are not. */
internal class RestartPull : Exception("pull restart")

/** An answer that no longer fits the saved position. Repeating the same request can never succeed. */
internal fun restartsPull(error: Throwable): Boolean =
    error is RestartPull || (error is RequestError && error.status in setOf(400, 409))

/**
 * The page after this one, or null when the table is complete. Screens read at
 * most 1,000 Docs pages from the device, and the server sends the top pages
 * first, so the first page of nodes is the whole local copy.
 */
internal fun nextPage(kind: String, after: String?, page: JSONObject, more: Boolean): String? {
    val next = page.stringOrNull("cursor")
    if (kind == NODES) return null
    if ((next != null && next == after) || (more && next == null)) throw RestartPull()
    return next
}

/**
 * Rows about a page are only of use next to that page. The server has tens of
 * thousands of them, and storing each one encrypted took longer than all
 * requests together.
 */
internal fun belongsToLocalPages(kind: String, row: JSONObject, pages: Set<String>): Boolean = when (kind) {
    "knowledge_node_supertags", "knowledge_field_values" -> row.text("node_id") in pages
    "knowledge_edges" -> row.stringOrNull("source_node_id") in pages || row.stringOrNull("target_node_id") in pages
    else -> true
}

/** A permission change between two Docs pages must not mix two views. */
internal fun checkDocsScope(checkpoint: JSONObject, response: JSONObject) {
    val revision = response.text("docs_scope_revision")
    val digest = response.text("docs_scope_digest")
    if (checkpoint.stringOrNull("acl")?.let { it != revision } == true ||
        checkpoint.stringOrNull("scopeDigest")?.let { it != digest } == true) throw RestartPull()
    checkpoint.put("acl", revision).put("scopeDigest", digest)
}

private fun pullLabel(table: String?): String = when (table) {
    null -> "同期"
    "projects" -> "プロジェクトの同期"
    "tasks" -> "タスクの同期"
    "task_occurrences" -> "予定の同期"
    else -> if (table in documents) "Docsの同期" else "データの同期"
}

/** Says which part stopped, and whether tasks already arrived. */
internal fun pullFailureMessage(error: Throwable, table: String?): String {
    val done = if (table in documents) "タスクと予定は同期済みです。" else ""
    val part = pullLabel(table)
    return done + when {
        table == null && isTransient(error) ->
            "サーバーにつながらず、同期を始められませんでした。少し待ってから、もう一度「同期する」を押してください。"
        error is RestartPull -> part + "中にサーバー側の更新が重なりました。もう一度同期してください。"
        failureCategory(error) == "timeout" -> part + "中にサーバーの応答が止まりました。次にアプリを開いたとき、続きから再開します。"
        error is IOException -> part + "中に通信が切れました。次にアプリを開いたとき、続きから再開します。"
        else -> part + "を完了できませんでした。" + failureMessage(error)
    }
}

internal fun snapshotId(kind: String, row: JSONObject): String = when (kind) {
    "knowledge_node_supertags" -> row.text("node_id") + ":" + row.text("supertag_id")
    "knowledge_supertag_fields" -> row.text("supertag_id") + ":" + row.text("field_id")
    "knowledge_field_values" -> row.text("node_id") + ":" + row.text("field_id")
    else -> row.text("id")
}

internal data class Change(
    val table: String, val id: String, val data: JSONObject?, val memberships: List<String>,
)

internal fun parseChange(item: JSONObject, allowed: Map<String, Set<String>>): Change {
    val table = item.text("table")
    val id = item.text("entity_id")
    require(id.isNotBlank() && table in tables)
    return when (item.text("op")) {
        "upsert" -> {
            val raw = item.getJSONArray("scope_keys")
            val keys = List(raw.length()) { raw.getString(it) }.distinct()
            require(keys.isNotEmpty() && keys.all { allowed[it]?.contains(table) == true })
            val row = item.getJSONObject("row")
            require(row.stringOrNull("id")?.let { it == id } != false)
            Change(table, id, row, keys)
        }
        "hide", "delete" -> Change(table, id, null, emptyList())
        else -> throw ProtocolError()
    }
}

internal fun MemoryStore.records(scope: String, kind: String, limit: Int): List<JSONObject> {
    require(kind in tables && limit in 1..1000)
    val result = LinkedHashMap<String, JSONObject>()
    readableDatabase.rawQuery("""SELECT entity,membership,payload FROM snapshots
        WHERE scope=? AND kind=? ORDER BY updated DESC, entity LIMIT ?""",
        arrayOf(scope, kind, limit.toString())).use { cursor ->
        while (cursor.moveToNext()) {
            val id = cursor.getString(0)
            val member = cursor.getString(1)
            val slot = "row:$scope:$kind:$id:$member"
            val bytes = cursor.getBlob(2)
            val data = if (bytes.isNotEmpty()) open(slot, bytes) else load(slot) ?: continue
            result[id] = data
        }
    }
    return result.values.toList()
}

internal data class PendingWrite(
    val seq: Long, val id: String, val state: String, val data: JSONObject,
) {
    val entity get() = data.text("entity_id")
    val table get() = data.text("table")
    val action get() = data.text("action")
    val title get() = data.getJSONObject("payload").stringOrNull("title") ?: table
    val needsReview get() = state in setOf("unknown", "conflict", "rejected")
}

internal fun outgoing(edit: PendingWrite, device: String, version: Int): JSONObject {
    val op = JSONObject().put("op_id", edit.id).put("entity_id", edit.entity)
        .put("table", edit.table).put("action", edit.action)
    val base = edit.data.opt("base_updated_at") ?: JSONObject.NULL
    val patch = edit.data.getJSONObject("payload")
    return when (version) {
        3 -> {
            op.put("op_seq", edit.seq).put("scope_key", JSONObject.NULL)
                .put("patch", patch).put("base", JSONObject().put("updated_at", base))
            JSONObject().put("ops", JSONArray().put(op)).put("device_id", device).put("retirement_floor", 0)
        }
        2 -> JSONObject().put("operations", JSONArray().put(op.put("payload", patch).put("base_updated_at", base)))
        else -> throw ProtocolError()
    }
}

internal fun taskRequest(edit: PendingWrite): JSONObject {
    require(edit.table == "tasks")
    val action = edit.action
    val result = JSONObject().put("action", action)
    val fields = edit.data.getJSONObject("payload")
    if (action == "create") return result.put("payload", fields)
    result.put("task_id", edit.entity)
    if (action == "restore") return result.put("deletion_batch_id", fields.text("deletion_batch_id"))
    require(action == "delete" || action == "update")
    result.put("expected_updated_at", edit.data.text("base_updated_at"))
    if (action == "update") result.put("changes", fields)
    return result
}

internal fun isTaskReceipt(edit: PendingWrite, response: JSONObject): Boolean =
    response.opt("committed") == true && response.opt("action") == edit.action &&
        response.opt("operation_id") == edit.id

internal fun receiptState(edit: PendingWrite, version: Int, receipt: JSONObject): String {
    val results = receipt.getJSONArray("results")
    require(results.length() == 1)
    val result = results.getJSONObject(0)
    require(result.text("op_id") == edit.id)
    return when (version to result.text("status")) {
        3 to "applied", 2 to "ok" -> "done"
        3 to "applied_partial", 2 to "conflict" -> "conflict"
        3 to "retry" -> "retry"
        3 to "rejected", 2 to "error" -> "rejected"
        else -> throw ProtocolError()
    }
}

internal fun receiptUpdatedAt(edit: PendingWrite, version: Int, receipt: JSONObject): String? {
    val results = receipt.getJSONArray("results")
    require(results.length() == 1)
    val result = results.getJSONObject(0)
    require(result.text("op_id") == edit.id)
    return when (version) {
        2 -> result.stringOrNull("server_updated_at")
            ?: result.optJSONObject("entity")?.stringOrNull("updated_at")
        3 -> result.optJSONObject("entity")?.stringOrNull("updated_at")
        else -> null
    }
}

internal fun selectNextPendingWrite(writes: List<PendingWrite>, attempted: Set<String>): PendingWrite? {
    val blocked = writes.filter { it.needsReview || it.id in attempted }
        .map { it.table to it.entity }
        .toSet()
    return writes.firstOrNull { !it.needsReview && it.id !in attempted && (it.table to it.entity) !in blocked }
}

internal enum class TaskSyncStatus { IDLE, SAVING, SAVED, RETRYABLE_ERROR, NEEDS_REVIEW, LOCAL_ERROR }

/** [writes] are the pending writes of one task. A retryable transport error can
 * be resent as is; a conflict, rejection or unknown outcome cannot. */
internal fun taskSyncStatusOf(writes: List<PendingWrite>, saved: Boolean, localFailure: Boolean): TaskSyncStatus = when {
    localFailure -> TaskSyncStatus.LOCAL_ERROR
    writes.any { it.needsReview } -> TaskSyncStatus.NEEDS_REVIEW
    writes.any { it.state == "retry" } -> TaskSyncStatus.RETRYABLE_ERROR
    writes.any { it.state in setOf("queued", "sending") } -> TaskSyncStatus.SAVING
    saved -> TaskSyncStatus.SAVED
    else -> TaskSyncStatus.IDLE
}

/*
 * An optimistic overlay holds only the edited fields, never a copy of the row.
 * Top-level fields are edits that the server has not acknowledged yet. Once
 * acknowledged they move under "_confirmed" with the server revision, and apply
 * only to rows older than that revision, so newer server values always win.
 */
internal const val OVERLAY_CONFIRMED = "_confirmed"
internal const val OVERLAY_CONFIRMED_AT = "_confirmed_at"
/** Row the edit started from; used only to show a newly scheduled task. */
internal const val OVERLAY_ROW = "_row"
/** Subtasks closed together with this task by the same write. */
private const val OVERLAY_CASCADE = "_cascade"

internal fun overlayFields(overlay: JSONObject): List<String> =
    overlay.keys().asSequence().filter { !it.startsWith("_") && it != "id" }.toList()

private fun applyFields(target: JSONObject, patch: JSONObject) {
    for (key in overlayFields(patch)) {
        val value = patch.opt(key) ?: JSONObject.NULL
        target.put(key, value)
        when (key) {
            "status" -> target.put("effective_status", value)
            "start_at" -> target.put("effective_start_at", value)
            "end_at" -> target.put("effective_end_at", value)
            "all_day" -> target.put("effective_all_day", value)
        }
    }
}

internal fun isRowOlder(rowUpdatedAt: String?, confirmedAt: String?): Boolean {
    if (confirmedAt.isNullOrBlank()) return false
    if (rowUpdatedAt.isNullOrBlank()) return true
    val row = parseTimestampInstant(rowUpdatedAt)
    val confirmed = parseTimestampInstant(confirmedAt)
    return if (row != null && confirmed != null) row.isBefore(confirmed) else rowUpdatedAt != confirmedAt
}

internal fun mergeTaskOverlay(base: JSONObject, patch: JSONObject): JSONObject {
    val merged = JSONObject(base.toString())
    patch.optJSONObject(OVERLAY_CONFIRMED)?.let {
        if (isRowOlder(base.stringOrNull("updated_at"), patch.stringOrNull(OVERLAY_CONFIRMED_AT))) applyFields(merged, it)
    }
    applyFields(merged, patch)
    return merged
}

/** Returns null when there is nothing left to show (no revision to guard with). */
internal fun confirmOverlay(overlay: JSONObject, updatedAt: String?): JSONObject? {
    if (updatedAt.isNullOrBlank()) return null
    val confirmed = overlay.optJSONObject(OVERLAY_CONFIRMED)?.let { JSONObject(it.toString()) } ?: JSONObject()
    overlayFields(overlay).forEach { confirmed.put(it, overlay.opt(it)) }
    val next = JSONObject().put(OVERLAY_CONFIRMED, confirmed).put(OVERLAY_CONFIRMED_AT, updatedAt)
    overlay.stringOrNull("id")?.let { next.put("id", it) }
    overlay.optJSONObject(OVERLAY_ROW)?.let { next.put(OVERLAY_ROW, it) }
    return next
}

/** Removes the fields of a patch that could not be stored, keeping later edits. */
internal fun rollbackOverlay(current: JSONObject?, failed: JSONObject, previous: JSONObject?): JSONObject? {
    if (current == null) return null
    val next = JSONObject(current.toString())
    // Includes the derived effective_* values the patch added to the overlay.
    val added = mergeTaskOverlay(JSONObject(), failed)
    overlayFields(added).forEach { key ->
        if (next.has(key) && next.get(key).toString() == added.get(key).toString()) {
            if (previous?.has(key) == true) next.put(key, previous.opt(key)) else next.remove(key)
        }
    }
    val empty = overlayFields(next).isEmpty() && !next.has(OVERLAY_CONFIRMED)
    return if (empty && previous == null) null else next
}

private fun cascadeIds(overlay: JSONObject?): List<String> {
    val ids = overlay?.optJSONArray(OVERLAY_CASCADE) ?: return emptyList()
    return List(ids.length()) { ids.getString(it) }
}

/** A task edit that could not be stored on this device. Kept so it can be resent. */
internal data class LocalSaveFailure(
    val apiPatch: JSONObject,
    val displayPatch: JSONObject,
    val baseTask: JSONObject?,
    val baseUpdatedAt: String,
    val delete: Boolean,
    val message: String,
)

internal data class LocalTicket(
    val taskId: String,
    val apiPatch: JSONObject,
    val displayPatch: JSONObject,
    val baseTask: JSONObject?,
    val baseUpdatedAt: String,
    val delete: Boolean,
    val previous: JSONObject?,
    val cascade: List<String>,
)

/** In-memory state of task edits that lists, calendar and detail overlay on server rows. */
internal class TaskOverlayBook {
    val tasks = MutableStateFlow<Map<String, JSONObject>>(emptyMap())
    val deleted = MutableStateFlow<Set<String>>(emptySet())
    val failures = MutableStateFlow<Map<String, LocalSaveFailure>>(emptyMap())
    /** Edits accepted from the UI that are not yet in the durable queue. */
    private val enqueuing = ConcurrentHashMap<String, Int>()

    private fun hold(taskId: String) {
        synchronized(enqueuing) { enqueuing[taskId] = (enqueuing[taskId] ?: 0) + 1 }
    }

    private fun release(taskId: String) {
        synchronized(enqueuing) {
            val left = (enqueuing[taskId] ?: 0) - 1
            if (left > 0) enqueuing[taskId] = left else enqueuing.remove(taskId)
        }
    }

    fun beginUpdate(
        taskId: String, baseTask: JSONObject?, apiPatch: JSONObject, displayPatch: JSONObject, baseUpdatedAt: String,
    ): LocalTicket {
        val cascade = if (apiPatch.optBoolean("close_incomplete_subtasks")) {
            baseTask?.optJSONArray("subtasks")?.objects().orEmpty().filter { child ->
                val shown = child.stringOrNull("id")?.let { tasks.value[it] }
                    ?.let { mergeTaskOverlay(child, it) } ?: child
                shown.stringOrNull("status") !in setOf("done", "closed")
            }.mapNotNull { it.stringOrNull("id") }
        } else emptyList()
        // Hold before publishing, so a concurrent cleanup never drops the new edit.
        hold(taskId)
        var previous: JSONObject? = null
        tasks.update { map ->
            previous = map[taskId]
            val overlay = previous?.let { JSONObject(it.toString()) } ?: JSONObject()
            applyFields(overlay, displayPatch)
            overlay.put("id", taskId)
            baseTask?.let { overlay.put(OVERLAY_ROW, JSONObject(it.toString())) }
            if (cascade.isNotEmpty()) overlay.put(OVERLAY_CASCADE, JSONArray((cascadeIds(previous) + cascade).distinct()))
            var next = map + (taskId to overlay)
            for (child in cascade) {
                val entry = next[child]?.let { JSONObject(it.toString()) } ?: JSONObject().put("id", child)
                applyFields(entry, JSONObject().put("status", "closed"))
                next = next + (child to entry)
            }
            next
        }
        deleted.update { it - taskId }
        return LocalTicket(taskId, JSONObject(apiPatch.toString()), JSONObject(displayPatch.toString()),
            baseTask, baseUpdatedAt, false, previous, cascade)
    }

    fun beginDelete(taskId: String, baseUpdatedAt: String): LocalTicket {
        hold(taskId)
        var previous: JSONObject? = null
        deleted.update { it + taskId }
        tasks.update { previous = it[taskId]; it - taskId }
        return LocalTicket(taskId, JSONObject(), JSONObject(), null, baseUpdatedAt, true, previous, emptyList())
    }

    fun persisted(ticket: LocalTicket) {
        release(ticket.taskId)
        failures.update { map ->
            val failure = map[ticket.taskId] ?: return@update map
            if (ticket.delete || failure.delete) return@update map - ticket.taskId
            val api = JSONObject(failure.apiPatch.toString())
            val display = JSONObject(failure.displayPatch.toString())
            ticket.apiPatch.keys().forEach { api.remove(it) }
            ticket.displayPatch.keys().forEach { display.remove(it) }
            if (api.length() == 0) map - ticket.taskId
            else map + (ticket.taskId to failure.copy(apiPatch = api, displayPatch = display))
        }
    }

    fun failed(ticket: LocalTicket, message: String) {
        release(ticket.taskId)
        if (ticket.delete) {
            deleted.update { it - ticket.taskId }
            ticket.previous?.let { before ->
                tasks.update { if (ticket.taskId in it) it else it + (ticket.taskId to before) }
            }
        } else {
            tasks.update { map ->
                var next = map
                val restored = rollbackOverlay(next[ticket.taskId], ticket.displayPatch, ticket.previous)
                next = if (restored == null) next - ticket.taskId else next + (ticket.taskId to restored)
                for (child in ticket.cascade) next = withoutCascadeStatus(next, child)
                next
            }
        }
        failures.update { map ->
            val before = map[ticket.taskId]?.takeIf { !it.delete && !ticket.delete }
            val api = JSONObject(before?.apiPatch?.toString() ?: "{}")
            val display = JSONObject(before?.displayPatch?.toString() ?: "{}")
            ticket.apiPatch.keys().forEach { api.put(it, ticket.apiPatch.opt(it)) }
            ticket.displayPatch.keys().forEach { display.put(it, ticket.displayPatch.opt(it)) }
            map + (ticket.taskId to LocalSaveFailure(api, display, ticket.baseTask, ticket.baseUpdatedAt,
                ticket.delete, message))
        }
    }

    private fun withoutCascadeStatus(map: Map<String, JSONObject>, child: String): Map<String, JSONObject> {
        val entry = map[child] ?: return map
        val next = JSONObject(entry.toString())
        if (next.opt("status") == "closed") {
            next.remove("status")
            next.remove("effective_status")
        }
        return if (overlayFields(next).isEmpty() && !next.has(OVERLAY_CONFIRMED)) map - child else map + (child to next)
    }

    /** Every durable write of [taskId] was acknowledged; [remaining] still has queued writes. */
    fun confirm(taskId: String, updatedAt: String?, remaining: Set<String>) {
        if (taskId in remaining) return
        tasks.update { map ->
            // Checked inside update: a newer edit holds before it publishes, which retries this block.
            val overlay = map[taskId]
            if (overlay == null || enqueuing.containsKey(taskId)) return@update map
            var next = map
            for (id in listOf(taskId) + cascadeIds(overlay)) {
                val entry = next[id] ?: continue
                if (id in remaining || enqueuing.containsKey(id)) continue
                val confirmed = confirmOverlay(entry, updatedAt)
                next = if (confirmed == null) next - id else next + (id to confirmed)
            }
            next
        }
    }

    /** The user discarded the pending writes of this task. */
    fun drop(taskId: String) {
        tasks.update { map ->
            var next = map - taskId
            for (child in cascadeIds(map[taskId])) next = withoutCascadeStatus(next, child)
            next
        }
        deleted.update { it - taskId }
    }

    /** After a full pull, keep only edits the server does not have yet. */
    fun retain(remaining: Set<String>) {
        tasks.update { map ->
            val keep = remaining + enqueuing.keys
            val children = keep.flatMap { cascadeIds(map[it]) }.toSet()
            map.filterKeys { it in keep || it in children }
        }
        deleted.update { ids -> ids.filter { it in remaining || enqueuing.containsKey(it) }.toSet() }
    }

    /** Rebuilds the overlay from the durable queue after a restart. */
    fun restore(writes: List<PendingWrite>) {
        for (item in writes) {
            if (item.table != "tasks") continue
            if (item.action == "delete") {
                deleted.update { it + item.entity }
                tasks.update { it - item.entity }
            } else if (item.action == "update") {
                val payload = item.data.optJSONObject("payload") ?: continue
                tasks.update { map ->
                    val previous = map[item.entity] ?: JSONObject().put("id", item.entity)
                    map + (item.entity to mergeTaskOverlay(previous, payload))
                }
            }
        }
    }
}

internal fun localSaveMessage(error: Throwable, size: Int): String =
    if (size >= MAX_EDIT_BYTES) "内容が大きすぎて端末に保存できませんでした。短くしてから保存してください。"
    else "端末への保存に失敗しました。" + failureMessage(error)

private const val MAX_EDIT_BYTES = 510 * 1024

/** One write of a recurring occurrence made from the detail screen. */
internal data class OccurrenceWrite(
    val rowId: String,
    val busy: Boolean,
    /** Latest server row known from this write, for the next revision check. */
    val saved: JSONObject?,
    val error: String?,
    val body: JSONObject,
    val display: JSONObject,
)

internal fun applyTaskListOverlay(
    rows: List<JSONObject>,
    patches: Map<String, JSONObject>,
    deleted: Set<String>,
): List<JSONObject> {
    if (patches.isEmpty() && deleted.isEmpty()) return rows
    return rows.mapNotNull { row ->
        val id = row.stringOrNull("id") ?: return@mapNotNull row
        if (id in deleted) return@mapNotNull null
        val patch = patches[id] ?: return@mapNotNull row
        mergeTaskOverlay(row, patch)
    }
}

internal fun applyCalendarOverlay(
    month: YearMonth,
    entries: Map<LocalDate, List<JSONObject>>,
    patches: Map<String, JSONObject>,
    deleted: Set<String>,
    occurrencePatches: Map<String, JSONObject> = emptyMap(),
    filter: Map<String, String> = emptyMap(),
): Map<LocalDate, List<JSONObject>> {
    if (patches.isEmpty() && deleted.isEmpty() && occurrencePatches.isEmpty()) return entries
    val seen = LinkedHashMap<String, JSONObject>()
    for (list in entries.values) {
        for (row in list) {
            val rowId = row.stringOrNull("id") ?: continue
            if (rowId !in seen) seen[rowId] = row
        }
    }
    val updatedRows = mutableListOf<JSONObject>()
    val seenTaskIds = mutableSetOf<String>()
    for ((_, row) in seen) {
        val isOcc = row.optBoolean("occurrence")
        val taskId = if (isOcc) row.stringOrNull("task_id") else row.stringOrNull("id")
        if (taskId != null && taskId in deleted) continue
        var next = row
        if (isOcc) {
            val occId = row.stringOrNull("id")
            val taskPatch = taskId?.let { patches[it] }
            if (taskPatch != null) {
                val occView = JSONObject(next.toString())
                // The occurrence revision is unrelated to the task's, so apply all known edits.
                val edits = mergeTaskOverlay(JSONObject(), taskPatch)
                for (k in listOf("title", "priority", "tags", "project_id", "project_name", "project_color")) {
                    if (edits.has(k)) occView.put(k, edits.opt(k) ?: JSONObject.NULL)
                }
                next = occView
            }
            val occPatch = occId?.let { occurrencePatches[it] }
            if (occPatch != null) next = mergeTaskOverlay(next, occPatch)
        } else if (taskId != null) {
            seenTaskIds.add(taskId)
            val patch = patches[taskId]
            if (patch != null) next = mergeTaskOverlay(next, patch)
        }
        if (dateOf(next) != null) updatedRows.add(next)
    }
    for ((taskId, patch) in patches) {
        if (taskId in deleted || taskId in seenTaskIds) continue
        val base = patch.optJSONObject(OVERLAY_ROW) ?: continue
        val row = mergeTaskOverlay(base, patch).put("id", taskId)
        if (dateOf(row) != null && !isSeries(row) && (filter.isEmpty() || periodRowMatches(row, filter))) {
            updatedRows.add(row)
        }
    }
    return monthIndex(month, updatedRows.sortedBy { it.label("start_at", "end_at") })
}

internal fun selectNewerUpdatedAt(tracked: String?, incoming: String?): String? {
    val t = tracked?.takeIf { it.isNotBlank() }
    val i = incoming?.takeIf { it.isNotBlank() }
    if (t == null) return i
    if (i == null) return t
    if (t == i) return i
    val tInstant = parseTimestampInstant(t)
    val iInstant = parseTimestampInstant(i)
    if (tInstant != null && iInstant != null) {
        return if (tInstant.isAfter(iInstant)) t else i
    }
    return i
}

private fun parseTimestampInstant(raw: String): Instant? = runCatching {
    OffsetDateTime.parse(raw).toInstant()
}.getOrElse {
    runCatching { Instant.parse(raw) }.getOrElse {
        runCatching { LocalDateTime.parse(raw).toInstant(ZoneOffset.UTC) }.getOrNull()
    }
}

internal data class SyncState(
    val running: Boolean = false,
    val status: String = "",
    val pending: List<PendingWrite> = emptyList(),
    val lastSuccess: Long? = null,
)

/**
 * Receipt IDs and the selected protocol are durable before POST. A version-2
 * request whose outcome is uncertain can never silently become a version-3 edit.
 */
internal class SyncEngine(private val client: AuthenticatedClient) {
    private val store = client.store
    private val scope = client.scope
    private val queueLock = Mutex()
    private val syncLock = Mutex()
    private val backgroundScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val queueChannel = Channel<suspend () -> Unit>(Channel.UNLIMITED)
    private val current = MutableStateFlow(SyncState())
    private var activePhase: String = "protocol"
    private var activeTable: String? = null

    private suspend fun syncGet(
        phase: String,
        table: String?,
        request: suspend () -> JsonReply,
    ): JSONObject {
        activePhase = phase
        activeTable = table
        val pull = phase == "pullV2" || (phase == "protocol" && pulling.get())
        return withTransientRetry(
            maxAttempts = if (pull) PULL_ATTEMPTS else SYNC_TRANSIENT_MAX_ATTEMPTS,
            delayMs = { attempt -> if (pull) pullRetryDelay(attempt) else 1000L * attempt },
            onRetry = { attempt, error ->
                if (pull && attempt > 1) current.update { it.copy(status = "サーバーの応答を待っています。つながり次第、続きから同期します") }
                logSyncWarning("sync_retry attempt=$attempt " +
                    formatSyncFailureLog(phase, table, client.currentRoute(), error))
            },
        ) {
            request().obj()
        }
    }

    init {
        backgroundScope.launch {
            for (op in queueChannel) {
                // Ops report their own failures; this only keeps the queue consumer alive.
                runCatching { op() }
            }
        }
    }
    val state = current.asStateFlow()
    private val book = TaskOverlayBook()
    val optimisticTasks = book.tasks.asStateFlow()
    val deletedTaskIds = book.deleted.asStateFlow()
    val localSaveFailures = book.failures.asStateFlow()
    private val _occurrenceWrites = MutableStateFlow<Map<String, OccurrenceWrite>>(emptyMap())
    val occurrenceWrites = _occurrenceWrites.asStateFlow()
    private val _optimisticOccurrences = MutableStateFlow<Map<String, JSONObject>>(emptyMap())
    val optimisticOccurrences = _optimisticOccurrences.asStateFlow()
    private val _savedTasks = MutableStateFlow<Set<String>>(emptySet())
    val savedTasks = _savedTasks.asStateFlow()
    private val latestUpdatedAt = mutableMapOf<String, String>()
    private val latestDocsUpdatedAt = mutableMapOf<String, String>()
    private val cursorSlot = "position:$scope"
    private val docsSlot = "docs-sync:$scope"
    private val pulling = AtomicBoolean()
    @Volatile private var pullEnded = 0L
    @Volatile private var pullStarted = 0L
    private val deviceSlot = "device:$scope"

    private fun deviceId(): String = store.load(deviceSlot)?.text("id") ?: run {
        val id = UUID.randomUUID().toString()
        store.store(deviceSlot, JSONObject().put("id", id))
        id
    }

    private fun pending(): List<PendingWrite> = buildList {
        store.readableDatabase.rawQuery(
            "SELECT seq,id,state,payload FROM pending WHERE scope=? ORDER BY seq", arrayOf(scope),
        ).use { c ->
            while (c.moveToNext()) {
                val id = c.getString(1)
                add(PendingWrite(c.getLong(0), id, c.getString(2), store.open("edit:$scope:$id", c.getBlob(3))))
            }
        }
    }

    fun optimisticUpdateTask(
        taskId: String,
        baseTask: JSONObject?,
        apiPatch: JSONObject,
        displayPatch: JSONObject = apiPatch,
        baseUpdatedAt: String,
    ) {
        if (apiPatch.length() == 0) return
        val ticket = book.beginUpdate(taskId, baseTask, apiPatch, displayPatch, baseUpdatedAt)
        _savedTasks.update { it - taskId }
        persist(ticket) { size -> storeUpdate(ticket, size) }
    }

    fun optimisticDeleteTask(taskId: String, baseUpdatedAt: String) {
        val ticket = book.beginDelete(taskId, baseUpdatedAt)
        _savedTasks.update { it - taskId }
        persist(ticket) { size -> storeDelete(ticket, size) }
    }

    /** Resends an edit that could not be stored on this device. */
    fun retryLocalSave(taskId: String) {
        val failure = book.failures.value[taskId] ?: return
        book.failures.update { it - taskId }
        if (failure.delete) optimisticDeleteTask(taskId, failure.baseUpdatedAt)
        else optimisticUpdateTask(taskId, failure.baseTask, failure.apiPatch, failure.displayPatch,
            failure.baseUpdatedAt)
    }

    fun discardLocalSave(taskId: String) {
        book.failures.update { it - taskId }
    }

    private fun persist(ticket: LocalTicket, write: (size: (Int) -> Unit) -> Unit) {
        queueChannel.trySend {
            var stored = false
            queueLock.withLock {
                var bytes = 0
                try {
                    write { bytes = it }
                    stored = true
                    book.persisted(ticket)
                } catch (error: Exception) {
                    book.failed(ticket, localSaveMessage(error, bytes))
                }
                val list = pending()
                current.update { it.copy(pending = list) }
                if (stored) runCatching {
                    com.aoitalk.mobile.notifications.DeviceReminders.invalidateTask(
                        store.reminderContext, store, scope, ticket.taskId,
                    )
                }
            }
            if (stored) backgroundScope.launch { runCatching { sync(pull = false) } }
        }
    }

    private fun storeUpdate(ticket: LocalTicket, size: (Int) -> Unit) {
        val taskId = ticket.taskId
        val coalesceTarget = pending().lastOrNull {
            it.table == "tasks" && it.entity == taskId && it.action == "update" && it.state == "queued"
        }
        if (coalesceTarget != null) {
            val mergedPayload = JSONObject(coalesceTarget.data.getJSONObject("payload").toString())
            val keys = ticket.apiPatch.keys()
            while (keys.hasNext()) {
                val k = keys.next()
                mergedPayload.put(k, ticket.apiPatch.opt(k) ?: JSONObject.NULL)
            }
            val updatedData = JSONObject(coalesceTarget.data.toString()).put("payload", mergedPayload)
            val bytes = updatedData.toString().toByteArray()
            size(bytes.size)
            require(bytes.size < MAX_EDIT_BYTES)
            store.transaction { db ->
                val count = db.update("pending", ContentValues().apply {
                    put("payload", store.seal("edit:$scope:" + coalesceTarget.id, bytes))
                }, "scope=? AND id=? AND state=?", arrayOf(scope, coalesceTarget.id, "queued"))
                check(count == 1)
            }
        } else {
            val id = UUID.randomUUID().toString()
            val effectiveBase = selectNewerUpdatedAt(latestUpdatedAt[taskId], ticket.baseUpdatedAt)
                ?: ticket.baseUpdatedAt
            val value = JSONObject().put("table", "tasks").put("action", "update")
                .put("entity_id", taskId).put("payload", ticket.apiPatch)
                .put("base_updated_at", effectiveBase)
            val bytes = value.toString().toByteArray()
            size(bytes.size)
            require(bytes.size < MAX_EDIT_BYTES)
            store.transaction { db ->
                db.insertOrThrow("pending", null, ContentValues().apply {
                    put("id", id)
                    put("scope", scope)
                    put("state", "queued")
                    put("payload", store.seal("edit:$scope:$id", bytes))
                })
            }
        }
    }

    private fun storeDelete(ticket: LocalTicket, size: (Int) -> Unit) {
        val taskId = ticket.taskId
        val all = pending()
        val effectiveBase = selectNewerUpdatedAt(latestUpdatedAt[taskId], ticket.baseUpdatedAt)
            ?: ticket.baseUpdatedAt
        val id = UUID.randomUUID().toString()
        val value = JSONObject().put("table", "tasks").put("action", "delete")
            .put("entity_id", taskId).put("payload", JSONObject())
            .put("base_updated_at", effectiveBase)
        val bytes = value.toString().toByteArray()
        size(bytes.size)
        store.transaction { db ->
            all.filter {
                it.table == "tasks" && it.entity == taskId && it.action == "update" && it.state == "queued"
            }.forEach { mark(db, it, "done") }
            db.insertOrThrow("pending", null, ContentValues().apply {
                put("id", id)
                put("scope", scope)
                put("state", "queued")
                put("payload", store.seal("edit:$scope:$id", bytes))
            })
        }
    }

    fun optimisticUpdateOccurrence(occurrenceId: String, patch: JSONObject) {
        _optimisticOccurrences.update { map ->
            map + (occurrenceId to mergeTaskOverlay(map[occurrenceId] ?: JSONObject(), patch))
        }
    }

    /**
     * Sends one occurrence change outside the screen's lifetime, so leaving the
     * screen never cancels it. Returns false while the previous one is running.
     */
    fun writeOccurrence(
        key: String,
        rowId: String,
        body: JSONObject,
        display: JSONObject,
        send: suspend () -> JSONObject,
        latest: suspend () -> JSONObject?,
        onSaved: () -> Unit,
    ): Boolean {
        val last = _occurrenceWrites.value[key]
        if (last?.busy == true) return false
        val before = _optimisticOccurrences.value[rowId]
        val started = OccurrenceWrite(rowId, true, last?.saved, null, body, display)
        optimisticUpdateOccurrence(rowId, display)
        _occurrenceWrites.update { it + (key to started) }
        backgroundScope.launch {
            try {
                val saved = send()
                _optimisticOccurrences.update { map ->
                    val confirmed = map[rowId]?.let { confirmOverlay(it, saved.stringOrNull("updated_at")) }
                    if (confirmed == null) map - rowId else map + (rowId to confirmed)
                }
                _occurrenceWrites.update { it + (key to started.copy(busy = false, saved = saved)) }
                onSaved()
            } catch (cancel: CancellationException) {
                throw cancel
            } catch (error: Exception) {
                _optimisticOccurrences.update { if (before == null) it - rowId else it + (rowId to before) }
                val fresh = try { latest() } catch (cancel: CancellationException) {
                    throw cancel
                } catch (_: Exception) { null }
                _occurrenceWrites.update {
                    it + (key to started.copy(busy = false, saved = fresh ?: last?.saved, error = failureMessage(error)))
                }
            }
        }
        return true
    }

    fun retryBackground() {
        backgroundScope.launch {
            runCatching { sync(pull = false) }
        }
    }

    /** Throws away the unsent and refused writes of one task. */
    suspend fun discardTask(taskId: String) = withContext(Dispatchers.IO) {
        queueLock.withLock {
            val writes = pending().filter { it.table == "tasks" && it.entity == taskId }
            check(writes.none { it.state == "sending" }) { "sending" }
            store.transaction { db -> writes.forEach { mark(db, it, "done") } }
            val remaining = pending()
            current.update { it.copy(pending = remaining) }
            book.drop(taskId)
            latestUpdatedAt.remove(taskId)
            com.aoitalk.mobile.notifications.DeviceReminders.changed()
        }
    }

    suspend fun recover() = withContext(Dispatchers.IO) {
        queueLock.withLock {
            // A process may have died after writing the send marker, even before opening the socket.
            store.transaction { db ->
                pending().filter { it.state == "sending" }.forEach {
                    mark(db, it, if (it.data.optInt("version") in setOf(1, 3)) "retry" else "unknown")
                }
            }
            val list = pending()
            current.value = SyncState(pending = list, lastSuccess = store.load("sync:$scope")?.optLong("last"))
            // Restore optimistic overlays for any pending task edits so UI stays consistent across restarts.
            book.restore(list)
        }
    }

    private fun mark(db: SQLiteDatabase, edit: PendingWrite, next: String) {
        val where = "scope=? AND id=? AND state=?"
        val args = arrayOf(scope, edit.id, edit.state)
        val count = if (next == "done") db.delete("pending", where, args)
        else db.update("pending", ContentValues().apply {
            put("state", next)
            put("payload", store.seal("edit:$scope:" + edit.id, edit.data.toString().toByteArray()))
        }, where, args)
        check(count == 1)
    }

    suspend fun queue(
        table: String, action: String, entityId: String, patch: JSONObject, baseUpdatedAt: String?,
    ): String = withContext(Dispatchers.IO) {
        require(table in tables && action in setOf("create", "update", "delete", "restore", "reorder"))
        require(entityId.isNotBlank())
        val id = UUID.randomUUID().toString()
        queueLock.withLock {
            val existingForEntity = pending().filter { it.entity == entityId && it.table == table }
            val hasPendingDocsChain = table == NODES && existingForEntity.isNotEmpty()
            val hasPendingCreate = existingForEntity.any { it.action == "create" }
            val effectiveBase = when {
                table == "tasks" && action in setOf("update", "delete") ->
                    selectNewerUpdatedAt(latestUpdatedAt[entityId], baseUpdatedAt)
                table == NODES && action in setOf("update", "delete") ->
                    selectNewerUpdatedAt(latestDocsUpdatedAt[entityId], baseUpdatedAt)
                else -> baseUpdatedAt
            }
            if (action in setOf("update", "delete")) {
                require(!effectiveBase.isNullOrBlank() || (table == NODES && hasPendingCreate))
            }
            val value = JSONObject().put("table", table).put("action", action).put("entity_id", entityId)
                .put("payload", patch).put("base_updated_at", effectiveBase ?: JSONObject.NULL)
            val bytes = value.toString().toByteArray()
            require(bytes.size < MAX_EDIT_BYTES)
            store.transaction { db ->
                if (!(hasPendingDocsChain && action == "update")) {
                    check(existingForEntity.isEmpty())
                }
                db.insertOrThrow("pending", null, ContentValues().apply {
                    put("id", id)
                    put("scope", scope)
                    put("state", "queued")
                    put("payload", store.seal("edit:$scope:$id", bytes))
                })
            }
            val list = pending()
            current.update { it.copy(pending = list) }
            if (table == "tasks" && action != "reorder") {
                com.aoitalk.mobile.notifications.DeviceReminders.invalidateTask(
                    store.reminderContext, store, scope, entityId,
                )
            }
        }
        id
    }

    suspend fun discard(write: PendingWrite) = withContext(Dispatchers.IO) {
        queueLock.withLock {
            require(write.state != "sending")
            store.transaction { db -> mark(db, write, "done") }
            val remaining = pending()
            current.update { it.copy(pending = remaining) }
            if (write.table == "tasks") {
                if (remaining.none { it.table == "tasks" && it.entity == write.entity }) {
                    book.drop(write.entity)
                    latestUpdatedAt.remove(write.entity)
                }
                com.aoitalk.mobile.notifications.DeviceReminders.changed()
            } else if (write.table == NODES) {
                if (remaining.none { it.table == NODES && it.entity == write.entity }) {
                    latestDocsUpdatedAt.remove(write.entity)
                }
            }
        }
    }

    private suspend fun protocol(): Int {
        val info = try {
            syncGet("protocol", null) {
                client.get("/api/sync/v3/capabilities", timeoutSeconds = SYNC_PULL_TIMEOUT_SECONDS)
            }
        } catch (e: RequestError) {
            if (e.status == 404 || (e.status == 503 && e.code == "sync_disabled")) return 2
            throw e
        }
        if (info.get("enabled") == false) return 2
        if (info.get("enabled") != true || info.getInt("protocol") != 3) throw ProtocolError()
        return 3
    }

    private suspend fun pushTask(selected: PendingWrite) {
        // Re-read under the queue lock: an edit may have been coalesced into this
        // queued payload after push() picked it, and sending the stale copy would
        // overwrite (and so lose) the coalesced fields.
        val (write, sent) = queueLock.withLock {
            val fresh = pending().firstOrNull { it.id == selected.id && it.state == selected.state } ?: return
            fresh.data.put("version", 1)
            store.transaction { db -> mark(db, fresh, "sending") }
            val list = pending()
            current.update { it.copy(pending = list) }
            fresh to fresh.copy(state = "sending")
        }
        val path = "/api/tasks/operations/" + segment(write.id)
        val response = try {
            val saved = if (write.state == "retry") {
                try {
                    client.get(path).obj()
                } catch (error: RequestError) {
                    if (error.status == 404) null else throw error
                }
            } else null
            val verified = saved ?: client.send("PUT", path, taskRequest(write)).obj()
            if (!isTaskReceipt(write, verified)) throw ProtocolError()
            verified
        } catch (error: Exception) {
            val status = (error as? RequestError)?.status
            val nextState = when (status) {
                409, 412 -> "conflict"
                400, 403, 404, 422 -> "rejected"
                else -> "retry"
            }
            queueLock.withLock {
                store.transaction { db -> mark(db, sent, nextState) }
                val list = pending()
                current.update { it.copy(pending = list) }
            }
            throw error
        }
        val newUpdatedAt = response.optJSONObject("result")?.stringOrNull("updated_at")
        queueLock.withLock {
            store.transaction { db ->
                if (write.action == "delete") {
                    response.optJSONObject("result")?.stringOrNull("deletion_batch_id")?.let {
                        store.store("undo:$scope", JSONObject().put("id", write.entity).put("batch", it))
                    }
                }
                if (write.action == "restore") store.store("undo:$scope", null)
                mark(db, sent, "done")
                if (newUpdatedAt != null) {
                    latestUpdatedAt[write.entity] = newUpdatedAt
                    // Chain the fresh revision onto any queued follow-up writes for this same task.
                    pending().filter {
                        it.table == "tasks" && it.entity == write.entity &&
                            it.action in setOf("update", "delete") && it.state == "queued"
                    }.forEach { queued ->
                        val chained = JSONObject(queued.data.toString()).put("base_updated_at", newUpdatedAt)
                        db.update("pending", ContentValues().apply {
                            put("payload", store.seal("edit:$scope:" + queued.id, chained.toString().toByteArray()))
                        }, "scope=? AND id=? AND state=?", arrayOf(scope, queued.id, "queued"))
                    }
                }
                remove(db, "tasks", write.entity)
                store.clearResponses(scope)
            }
            val remaining = pending()
            current.update { it.copy(pending = remaining) }
            val waiting = remaining.filter { it.table == "tasks" }.map { it.entity }.toSet()
            if (write.entity !in waiting) {
                // Release the overlay: from now on newer server rows win over it.
                book.confirm(write.entity, newUpdatedAt, waiting)
                _savedTasks.update { it + write.entity }
            }
        }
        com.aoitalk.mobile.notifications.DeviceReminders.changed()
    }

    suspend fun undoTask(): JSONObject? = withContext(Dispatchers.IO) { store.load("undo:$scope") }

    private suspend fun push(version: Int) {
        val device = deviceId()
        val attempted = mutableSetOf<String>()
        while (true) {
            currentCoroutineContext().ensureActive()
            val write = queueLock.withLock {
                selectNextPendingWrite(pending(), attempted)
            } ?: break
            attempted.add(write.id)
            if (write.table == "tasks" && write.action != "reorder") {
                pushTask(write)
                continue
            }
            val selected = write.data.optInt("version", version)
            if (selected != version) continue
            val sent = queueLock.withLock {
                write.data.put("version", selected)
                store.transaction { db -> mark(db, write, "sending") }
                val updated = write.copy(state = "sending")
                val list = pending()
                current.update { it.copy(pending = list) }
                updated
            }
            var newUpdatedAt: String? = null
            val next = try {
                val path = if (selected == 3) "/api/sync/v3/ops" else "/api/sync/push"
                val result = client.send("POST", path, outgoing(write, device, selected)).obj()
                val outcome = receiptState(write, selected, result)
                if (outcome == "done") {
                    newUpdatedAt = receiptUpdatedAt(write, selected, result)
                } else if (outcome == "conflict" || outcome == "rejected") {
                    val detail = result.getJSONArray("results").getJSONObject(0)
                    write.data.put("reason", detail.stringOrNull("reason_code") ?: detail.stringOrNull("code"))
                }
                outcome
            } catch (e: Exception) {
                queueLock.withLock {
                    store.transaction { db -> mark(db, sent, if (selected == 3) "retry" else "unknown") }
                    val list = pending()
                    current.update { it.copy(pending = list) }
                }
                throw e
            }
            queueLock.withLock {
                store.transaction { db ->
                    mark(db, sent, next)
                    if (next == "done" && newUpdatedAt != null) {
                        if (write.table == NODES) latestDocsUpdatedAt[write.entity] = newUpdatedAt
                        pending().filter {
                            it.table == write.table && it.entity == write.entity &&
                                it.action in setOf("update", "delete") && it.state == "queued"
                        }.forEach { queued ->
                            val chained = JSONObject(queued.data.toString()).put("base_updated_at", newUpdatedAt)
                            db.update("pending", ContentValues().apply {
                                put("payload", store.seal("edit:$scope:" + queued.id, chained.toString().toByteArray()))
                            }, "scope=? AND id=? AND state=?", arrayOf(scope, queued.id, "queued"))
                        }
                    }
                    if (next == "done" || next == "conflict") store.clearResponses(scope)
                }
                val list = pending()
                current.update { it.copy(pending = list) }
            }
            if (next == "retry") break
        }
    }

    /**
     * Pulls outside the lifetime of any screen, covered by a foreground service,
     * so changing the screen or leaving the app does not cut it.
     */
    fun startPull() {
        if (!pulling.compareAndSet(false, true)) return
        pullStarted = SystemClock.elapsedRealtime()
        SyncKeepAlive.begin(store.reminderContext, "同期を始めています")
        backgroundScope.launch {
            try {
                sync()
            } catch (_: Exception) {
                // The sync state already holds what stopped and how it continues.
            } finally {
                pullEnded = SystemClock.elapsedRealtime()
                pulling.set(false)
                SyncKeepAlive.end()
            }
        }
    }

    /**
     * Continues a pull that was cut off, or fetches the local copy when there is
     * none: on a new device, or after a change of access cleared it. [opened] is
     * a return of the user to the app. The other triggers keep a distance, so a
     * server that keeps refusing is not asked for the whole copy over and over.
     */
    fun resumePull(opened: Boolean) {
        if (pulling.get()) return
        backgroundScope.launch {
            val saved = runCatching { store.load(cursorSlot) }.getOrNull()
            if (saved == null && runCatching { store.load("sync:$scope") }.getOrNull() != null) return@launch
            val fresh = saved == null || saved.optInt("version", -1) == 0
            val (last, distance) = if (fresh) pullStarted to FRESH_INTERVAL_MILLIS else pullEnded to RESUME_INTERVAL_MILLIS
            if ((opened && saved != null) || last == 0L || SystemClock.elapsedRealtime() - last > distance) startPull()
        }
    }

    /** The server no longer has this row. The rest of the local copy stays valid. */
    internal fun forget(table: String, id: String) = store.transaction { db -> remove(db, table, id) }

    suspend fun sync(pull: Boolean = true) = withContext(Dispatchers.IO) {
        syncLock.withLock {
            current.update { it.copy(running = true, status = "接続を確認中") }
            activePhase = "protocol"
            activeTable = null
            try {
                val hasNonTask = queueLock.withLock { pending().any { it.table != "tasks" || it.action == "reorder" } }
                val version = if (pull || hasNonTask) protocol() else 1
                activePhase = "push"
                activeTable = null
                push(version)
                if (pull) {
                    // The previous last-success time stays until this pull
                    // actually succeeds; a failed pull must not rewrite
                    // history to "never synced".
                    if (version == 3) {
                        activePhase = "pullV3"
                        activeTable = null
                        markSynced(pullV3())
                        store.store(docsSlot, JSONObject().put("last", System.currentTimeMillis()))
                    } else {
                        activePhase = "pullV2"
                        activeTable = null
                        pullV2()
                    }
                }
                val remaining = queueLock.withLock { pending() }
                current.update {
                    it.copy(
                        status = if (remaining.isNotEmpty()) "未反映の操作があります"
                            else if (pull) "同期済み" else "送信済み",
                        pending = remaining,
                    )
                }
                logSyncInfo("sync_succeeded pull=$pull version=$version pending=${remaining.size} route=${client.currentRoute()}")
            } catch (cancel: CancellationException) {
                current.update { it.copy(status = "") }
                throw cancel
            } catch (error: Exception) {
                logSyncWarning(formatSyncFailureLog(activePhase, activeTable, client.currentRoute(), error))
                if (pull && (error is RequestError && error.status in setOf(401, 403, 404, 410) ||
                    error is IllegalArgumentException || error is ProtocolError)) {
                    store.transaction(::reset)
                    com.aoitalk.mobile.notifications.DeviceReminders.cancel(store.reminderContext, store, scope)
                }
                val message = if (pull && activePhase != "push") pullFailureMessage(error, activeTable)
                    else failureMessage(error)
                current.update { it.copy(status = message) }
                throw error
            } finally {
                val remaining = queueLock.withLock { pending() }
                current.update { it.copy(running = false, pending = remaining) }
            }
        }
    }

    /** Projects, tasks and occurrences are complete: screens may use the local copy from here on. */
    private suspend fun markSynced(generation: String) {
        val now = System.currentTimeMillis()
        queueLock.withLock {
            store.transaction {
                if (generation != store.accessGeneration(scope)) throw RequestError(409)
                store.store("sync:$scope", JSONObject().put("last", now))
            }
            val remainingTaskIds = pending().filter { it.table == "tasks" }.map { it.entity }.toSet()
            book.retain(remainingTaskIds)
            latestUpdatedAt.keys.retainAll(remainingTaskIds)
            val remainingDocsIds = pending().filter { it.table == NODES }.map { it.entity }.toSet()
            latestDocsUpdatedAt.keys.retainAll(remainingDocsIds)
            val sending = _occurrenceWrites.value.values.filter { it.busy }.map { it.rowId }.toSet()
            _optimisticOccurrences.update { map -> map.filterKeys { it in sending } }
            current.update { it.copy(lastSuccess = now) }
        }
    }

    // The server has acknowledged these exact slots. Serialize with a running
    // pull so that its earlier snapshot cannot restore a cancelled reminder.
    suspend fun acknowledgeCancellation(ids: Set<String>) = withContext(Dispatchers.IO) {
        syncLock.withLock {
            store.transaction { db ->
                for (id in ids) remove(db, "task_occurrences", id)
                store.store("calendar-revision:$scope", JSONObject().put("id", UUID.randomUUID().toString()))
                db.delete("objects", "slot GLOB ?", arrayOf("http:$scope:*:calendar:*"))
            }
            com.aoitalk.mobile.notifications.DeviceReminders.invalidateOccurrences(
                store.reminderContext, store, scope, ids,
            )
        }
    }

    private fun remove(db: SQLiteDatabase, kind: String, id: String) {
        db.rawQuery("SELECT membership FROM snapshots WHERE scope=? AND kind=? AND entity=?",
            arrayOf(scope, kind, id)).use {
            while (it.moveToNext()) store.store("row:$scope:$kind:$id:" + it.getString(0), null)
        }
        db.delete("snapshots", "scope=? AND kind=? AND entity=?", arrayOf(scope, kind, id))
    }

    private fun put(
        db: SQLiteDatabase, table: String, id: String, member: String, row: JSONObject,
        updated: Long = System.currentTimeMillis(),
    ) {
        require(id.isNotBlank() && row.stringOrNull("id")?.let { it == id } != false)
        val slot = "row:$scope:$table:$id:$member"
        val raw = row.toString().toByteArray()
        val encrypted = if (raw.size <= 384 * 1024) store.seal(slot, raw) else {
            store.store(slot, row)
            ByteArray(0)
        }
        db.replaceOrThrow("snapshots", null, ContentValues().apply {
            put("scope", scope)
            put("kind", table)
            put("entity", id)
            put("membership", member)
            put("updated", updated)
            put("payload", encrypted)
        })
    }

    private fun reset(db: SQLiteDatabase) {
        db.delete("snapshots", "scope=?", arrayOf(scope))
        db.delete("objects", "slot GLOB ?", arrayOf("row:$scope:*"))
        store.store(cursorSlot, null)
        store.store("sync:$scope", null)
        store.store(docsSlot, null)
        store.clearResponses(scope)
    }

    private suspend fun pullV3(): String {
        val info = syncGet("pullV3_scopes", null) {
            client.get("/api/sync/v3/scopes", timeoutSeconds = SYNC_PULL_TIMEOUT_SECONDS)
        }
        val revision = info.text("scope_set_revision")
        val allowed = info.getJSONArray("scopes").objects().sortedBy { it.text("scope_key") }.associate {
            val list = it.getJSONArray("tables")
            it.text("scope_key") to List(list.length()) { i -> list.getString(i) }.toSet().intersect(tables)
        }
        val projectIds = info.getJSONArray("scopes").objects().filter { it.opt("kind") == "project" }
            .map { it.text("id") }.toSet()
        client.reconcileProjects(projectIds)
        val generation = store.accessGeneration(scope)
        val tasks = allowed.flatMap { (member, kinds) -> kinds.sorted().map { member to it } }
        val saved = store.load(cursorSlot)
        val checkpoint = if (saved?.stringOrNull("revision") == revision) saved else {
            val start = JSONObject().put("revision", revision).put("position", 0).put("cursor", info.text("head_cursor"))
            store.transaction { db ->
                reset(db)
                store.store(cursorSlot, start)
            }
            start
        }
        var index = checkpoint.getInt("position")
        require(index in 0..tasks.size)
        while (index < tasks.size) {
            val (member, kind) = tasks[index]
            val after = checkpoint.stringOrNull("after") ?: ""
            current.update { it.copy(status = "初回同期 " + (index + 1) + " / " + tasks.size) }
            val page = syncGet("pullV3_bootstrap", kind) {
                client.get(
                    "/api/sync/v3/bootstrap",
                    mapOf("table" to kind, "scope_key" to member, "limit" to "500", "after" to after),
                    timeoutSeconds = SYNC_PULL_TIMEOUT_SECONDS,
                )
            }
            val next = page.stringOrNull("next_after")
            require(next != after && page.has("next_after"))
            val rows = page.getJSONArray("rows").objects()
            if (next == null) index++
            store.transaction { db ->
                rows.forEach { put(db, kind, it.text("entity_id"), member, it.getJSONObject("row")) }
                store.store(cursorSlot, checkpoint.put("position", index).put("after", next))
            }
        }
        while (true) {
            current.update { it.copy(status = "変更を反映中") }
            val cursor = checkpoint.text("cursor")
            val page = try {
                syncGet("pullV3_changes", null) {
                    client.get(
                        "/api/sync/v3/changes",
                        mapOf("cursor" to cursor, "limit" to "500"),
                        timeoutSeconds = SYNC_PULL_TIMEOUT_SECONDS,
                    )
                }
            } catch (error: RequestError) {
                if (error.status == 410 && error.code == "cursor_expired") store.transaction(::reset)
                throw error
            }
            if (page.text("scope_set_revision") != revision) {
                store.transaction(::reset)
                throw RequestError(409)
            }
            val more = page.get("has_more") as Boolean
            val next = page.text("cursor")
            require(next.isNotEmpty() && (!more || cursor != next))
            val changes = page.getJSONArray("changes").objects().map { parseChange(it, allowed) }
            store.transaction { db ->
                if (changes.isNotEmpty()) store.clearResponses(scope)
                changes.forEach { change ->
                    remove(db, change.table, change.id)
                    change.data?.let { row ->
                        change.memberships.forEach { put(db, change.table, change.id, it, row) }
                    }
                }
                store.store(cursorSlot, checkpoint.put("cursor", next))
            }
            if (!more) return generation
        }
    }

    /**
     * A full v2 snapshot replaces one table at a time, and the previous copy of
     * a table stays readable until its last page is stored. Never advance an
     * incremental timestamp without a server watermark, or combine two server
     * snapshot tokens.
     */
    private suspend fun pullV2() {
        var restarts = 0
        while (true) {
            try {
                return pullV2Tables()
            } catch (error: Exception) {
                if (error is CancellationException || !restartsPull(error)) throw error
                // Keeping a position that the server refuses would repeat the same refusal forever.
                val docsOnly = activeTable in documents && store.load("sync:$scope") != null
                store.store(cursorSlot, pullStart(docsOnly))
                if (++restarts > PULL_RESTARTS) throw if (error is RequestError && error.status == 400) error else RestartPull()
                logSyncWarning("sync_restart attempt=$restarts " +
                    formatSyncFailureLog(activePhase, activeTable, client.currentRoute(), error))
                delay(1000L * restarts)
            }
        }
    }

    private fun pullStart(docsOnly: Boolean): JSONObject {
        val now = System.currentTimeMillis()
        // Rows of this run are newer than every stored row, even after the clock moved back.
        val newest = store.readableDatabase.rawQuery(
            "SELECT COALESCE(MAX(updated),0) FROM snapshots WHERE scope=?", arrayOf(scope),
        ).use { it.moveToFirst(); it.getLong(0) }
        return JSONObject().put("version", PULL_VERSION).put("index", if (docsOnly) v2General.size else 0)
            .put("marked", docsOnly).put("created", now).put("started", maxOf(now, newest + 1))
    }

    private suspend fun pullState(): JSONObject {
        val saved = store.load(cursorSlot)
        if (saved?.optInt("version") == PULL_VERSION &&
            System.currentTimeMillis() - saved.getLong("created") in 0..PULL_MAX_AGE_MILLIS) return saved
        current.update { it.copy(status = "以前の取り込みを整理中") }
        if (store.load("sync:$scope") == null) store.transaction { db ->
            // A copy that never became complete is of no use to a screen. Emptying the whole table is
            // immediate even with 100,000 rows, but it is only allowed when no other account is in it.
            val shared = db.rawQuery("SELECT 1 FROM snapshots WHERE scope<?1 OR scope>?1 LIMIT 1", arrayOf(scope))
                .use { it.moveToFirst() }
            if (!shared) {
                db.delete("snapshots", null, null)
                db.delete("objects", "slot GLOB ?", arrayOf("row:$scope:*"))
            }
        }
        for (kind in tables - v2Tables.toSet()) sweep(kind, Long.MAX_VALUE)
        return store.transaction { db ->
            // Another protocol keeps its rows under other memberships, which no table of this pull replaces.
            val foreign = db.rawQuery("SELECT 1 FROM snapshots WHERE scope=? AND membership<>'legacy' LIMIT 1",
                arrayOf(scope)).use { it.moveToFirst() }
            if (foreign) reset(db)
            pullStart(docsOnly = false).also { store.store(cursorSlot, it) }
        }
    }

    private suspend fun pullV2Tables() {
        val state = pullState()
        val generation = store.accessGeneration(scope)
        val started = state.getLong("started")
        while (true) {
            val index = state.getInt("index")
            if (index >= v2General.size && !state.optBoolean("marked")) {
                markSynced(generation)
                store.store(cursorSlot, state.put("marked", true))
            }
            if (index >= v2Tables.size) break
            val kind = v2Tables[index]
            activeTable = kind
            val docs = kind in documents
            val prefix = if (docs) "docs" else "general"
            val cursor = state.stringOrNull("after")
            val token = state.stringOrNull("token")
            val query = mutableMapOf("tables" to kind, (prefix + "_pagination") to "1")
            if (cursor != null) query[prefix + "_cursors"] = JSONObject().put(kind, cursor).toString()
            if (token != null) query[prefix + "_snapshot_token"] = token
            val acl = state.stringOrNull("acl")
            if (acl != null && docs) {
                query["docs_scope_revision"] = acl
                query["docs_scope_digest"] = state.text("scopeDigest")
            }
            val progress = pullLabel(kind) + "中（" + (index + 1) + " / " + v2Tables.size + "）"
            current.update { it.copy(status = progress) }
            SyncKeepAlive.update(progress)
            val result = syncGet("pullV2", kind) {
                client.get("/api/sync/pull", query, timeoutSeconds = SYNC_PULL_TIMEOUT_SECONDS)
            }
            val page = result.getJSONObject("tables").getJSONObject(kind)
            val received = result.stringOrNull(prefix + "_snapshot_token")
            if (token != null && token != received) throw RestartPull()
            val next = nextPage(kind, cursor, page, result.opt("has_more") == true)
            if (docs) checkDocsScope(state, result)
            val rows = page.getJSONArray("changes").objects()
            val seen = state.optLong("seen") + rows.size
            if (next == null && docs && kind != NODES && page.getLong("authoritative_count") != seen) throw RestartPull()
            store.transaction { db ->
                if (generation != store.accessGeneration(scope)) throw RestartPull()
                val stamp = maxOf(System.currentTimeMillis(), started)
                val pages = if (docs && kind != NODES) entities(db, NODES) else emptySet()
                rows.filter { belongsToLocalPages(kind, it, pages) }
                    .forEach { row -> put(db, kind, snapshotId(kind, row), "legacy", row, stamp) }
                page.getJSONArray("tombstones").objects().forEach { remove(db, kind, it.text("id")) }
                if (next != null) {
                    store.store(cursorSlot, state.put("after", next).put("token", received).put("seen", seen))
                }
            }
            if (next != null) continue
            // Until the table is complete, a cut-off pull asks for this last page again.
            sweep(kind, started)
            store.transaction { db ->
                if (generation != store.accessGeneration(scope)) throw RestartPull()
                store.store(cursorSlot, state.put("index", index + 1).put("after", null).put("token", null).put("seen", 0))
            }
        }
        store.transaction {
            store.store(docsSlot, JSONObject().put("last", System.currentTimeMillis()))
            store.store(cursorSlot, null)
        }
    }

    private fun entities(db: SQLiteDatabase, kind: String): Set<String> =
        db.rawQuery("SELECT entity FROM snapshots WHERE scope=? AND kind=?", arrayOf(scope, kind))
            .use { rows -> buildSet { while (rows.moveToNext()) add(rows.getString(0)) } }

    /**
     * Drops the rows that a complete pass over the table did not bring. An old
     * copy can hold over 100,000 rows, so this works in short transactions that
     * let the screens read in between, in key order so that each one touches few pages.
     */
    private suspend fun sweep(kind: String, started: Long) {
        val stale = "SELECT entity, membership FROM snapshots WHERE scope=?1 AND kind=?2 AND updated<?3 " +
            "ORDER BY entity LIMIT $SWEEP_ROWS"
        val args = arrayOf<Any>(scope, kind, started)
        while (true) {
            currentCoroutineContext().ensureActive()
            val removed = store.transaction { db ->
                // Only a row that is too large for its own column also has entries in objects.
                db.execSQL("DELETE FROM objects WHERE slot IN (SELECT 'row:' || ?1 || ':' || ?2 || ':' || entity || " +
                    "':' || membership FROM ($stale))", args)
                db.execSQL("DELETE FROM snapshots WHERE scope=?1 AND kind=?2 AND (entity, membership) IN ($stale)", args)
                db.rawQuery("SELECT changes()", null).use { it.moveToFirst(); it.getInt(0) }
            }
            if (removed < SWEEP_ROWS) return
        }
    }

    /** Docs arrive after tasks, so each part has its own completion marker. */
    fun ready(table: String): Boolean = store.load(if (table in documents) docsSlot else "sync:$scope") != null
}

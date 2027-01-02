package com.aoitalk.mobile.docs

import android.content.Context
import android.database.sqlite.SQLiteDatabase
import com.aoitalk.mobile.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

internal const val CLIP_JOBS = "$DOCS/ingest/jobs"
private const val PENDING_CLIPS = "docs.clip.pending.v1"
private val clipLock = Mutex()
private val activeStates = setOf("created", "remote_ready", "remote_pending", "remote_unknown", "local_pending")
internal val remoteStates = mapOf("queued" to "受付済み", "running" to "処理中", "succeeded" to "完了", "failed" to "失敗")

internal data class ClipTicket(
    val key: String, val actor: String, val server: String, val sourceHash: String, val target: String?,
    val session: String?, val project: String?, val uploads: List<String>, val jobId: String? = null,
) {
    fun json() = JSONObject().put("key", key).put("actor", actor).put("server", server).put("hash", sourceHash)
        .put("target", target).put("session", session).put("project", project).put("uploads", JSONArray(uploads))
        .put("job", jobId)
}

internal data class Receipt(
    val id: String, val state: String, val whenCreated: String, val name: String, val destination: String?,
    val detail: String,
)

private fun optionalId(data: JSONObject, key: String): String? = if (data.isNull(key)) null
    else privateId(data.stringOrNull(key)) ?: throw ProtocolError()

internal fun ticketFor(
    key: String, actor: String, server: String, data: JSONObject, session: String?, project: String?, job: String? = null,
): ClipTicket {
    if (privateId(key) == null || actor.isBlank() || server.isBlank()) throw ProtocolError()
    val text = data.text("source")
    val ids = data.strings("upload_ids")
    if (ids.size > 32 || ids.any { privateId(it) == null } || text.codePointCount(0, text.length) > 100_000 ||
        (text.isBlank() && ids.isEmpty())) throw ProtocolError()
    return ClipTicket(key, actor, server, sha256(lineEndings(text).toByteArray()), optionalId(data, "target_node_id"),
        session, project, ids, job)
}

internal fun parseReceipt(
    row: JSONObject, actor: String, ticket: ClipTicket? = null, expectedJob: String? = null,
): Receipt {
    if (actor.isBlank() || row.opt("actor_user_id") != actor) throw RequestError(403)
    val id = privateId(row.stringOrNull("job_id")) ?: throw ProtocolError()
    val state = row.str("status")
    if (state !in remoteStates || expectedJob != null && expectedJob != id) throw ProtocolError()
    if (ticket != null && (ticket.actor != actor || ticket.key != row.opt("idempotency_key") ||
        (ticket.jobId != null && ticket.jobId != id) || ticket.sourceHash != row.opt("source_sha256") ||
        ticket.target != optionalId(row, "target_node_id") || ticket.session != optionalId(row, "session_id") ||
        ticket.project != optionalId(row, "project_id") || ticket.uploads != row.strings("upload_ids"))) throw ProtocolError()
    val result = row.optJSONObject("result") ?: row.optJSONObject("result_json")
    val target = result?.takeIf { it.stringOrNull("open_node_id") != null }?.let { optionalId(it, "open_node_id") }
    // The intake ledger may route content outside Docs, which then finishes without a page.
    val routed = result?.optJSONObject("intake")
    if (state == "succeeded" && target == null && routed == null) throw ProtocolError()
    return Receipt(id, state, row.str("created_at"), result?.str("open_node_title").orEmpty(), target,
        row.optJSONObject("error")?.str("message")?.takeIf { it.isNotBlank() } ?: routedSummary(routed))
}

private fun routedSummary(intake: JSONObject?): String {
    val records = intake?.list("records").orEmpty()
    if (records.isEmpty()) return ""
    val review = if (records.any { it.opt("status") == "needs_review" }) "（要確認あり）" else ""
    return "振り分け先: " + records.map { intakeLabel(it.str("route_kind")) }.distinct().joinToString("・") + review
}

internal data class PreviousClip(
    val id: String, val key: String, val state: String, val created: String, val mayResume: Boolean,
)
internal data class ClipArchive(val items: List<PreviousClip>, val hidden: Int)
internal data class ClipDraft(val ticket: ClipTicket, val data: JSONObject)
internal data class CheckedClip(val receipt: Receipt?, val draft: ClipDraft?)

// Expo only wrote this marker when local_pending failed before a server
// dispatch. Other errors, unexpected fields and any delivery evidence stay
// reconciliation-only, even when the exact lookup returns 404.
private fun deferredLocal(row: JSONObject): Boolean {
    if (row.opt("status") != "created" || !row.isNull("delivery")) return false
    val raw = row.stringOrNull("error_json") ?: return false
    if (raw.length > 4096) return false
    val error = runCatching { JSONObject(raw) }.getOrNull() ?: return false
    return error.length() == 2 && error.opt("kind") == "local_unavailable" && error.opt("message") is String
}

internal fun previousClip(row: JSONObject, actor: String, server: String): PreviousClip? {
    if (actor.isBlank() || server.isBlank() || row.opt("auth_scope") != "auth:$actor" ||
        row.opt("server_fingerprint") != server) return null
    val key = privateId(row.stringOrNull("operation_key")) ?: return null
    val id = privateId(row.stringOrNull("id")) ?: return null
    val state = row.str("status")
    if (state !in activeStates || !row.isNull("terminal_at")) return null
    val route = row.stringOrNull("delivery")
    if (state == "local_pending" && route != "local") return null
    if (route == "local" && state != "local_pending") return null
    val unsubmitted = (state == "created" && row.isNull("delivery") ||
        state == "remote_ready" && route == "remote") && row.isNull("remote_job_id") &&
        row.isNull("ack_json") && row.isNull("result_json") && row.opt("retry_count")?.toString() == "0" &&
        (row.isNull("error_json") || deferredLocal(row))
    return PreviousClip(id, key, state, row.str("created_at"), unsubmitted)
}

internal fun decodeDraft(row: JSONObject, actor: String, server: String, expected: PreviousClip): ClipDraft {
    if (previousClip(row, actor, server) != expected) throw RequestError(403)
    val ctx = JSONObject(row.text("context_json"))
    val body = JSONObject(row.text("request_json"))
    val allowedKeys = setOf("source", "target_node_id", "upload_ids", "skip_image_recognition",
        "enable_external_research", "quality", "detail_level")
    if (body.keys().asSequence().any { it !in allowedKeys } ||
        ctx.keys().asSequence().any { it !in setOf("session_id", "project_id") } ||
        row.text("source") != body.text("source") ||
        (body.has("quality") && body.opt("quality") !in setOf("auto", "high")) ||
        (body.has("detail_level") && body.opt("detail_level") !in setOf("brief", "detailed")) ||
        (body.has("upload_ids") && body.optJSONArray("upload_ids") == null)) throw ProtocolError()
    for (flag in listOf("skip_image_recognition", "enable_external_research")) {
        if (body.has(flag) && body.opt(flag) !is Boolean) throw ProtocolError()
    }
    if (deferredLocal(row) && body.strings("upload_ids").isNotEmpty()) throw ProtocolError()
    val ticket = ticketFor(expected.key, actor, server, body, optionalId(ctx, "session_id"),
        optionalId(ctx, "project_id"), optionalId(row, "remote_job_id"))
    return ClipDraft(ticket, body)
}

internal class ClipJournal(private val client: MobileClient, private val context: Context) {
    private val actor = client.userId
    private val server = client.server
    private val scope = client.scope
    private val generation = client.permissionRevision.value

    private fun checkIdentity() {
        if (!client.online.value || actor != client.userId || server != client.server ||
            scope != client.scope || generation != client.permissionRevision.value) throw RequestError(403)
    }

    /**
     * Only an official in-place update can inspect this SQLite archive. It is
     * immutable here: no claims, deletions, changes to status or automatic POST.
     */
    private fun <T> database(block: (SQLiteDatabase) -> T): T? {
        val native = client as? AuthenticatedClient ?: return null
        val source = try { ExistingMobile(context).verifiedSource(native) }
        catch (_: RequestError) { return null }
        if (!source.isFile) return null
        return source.openLegacyDatabase().use { db ->
            if (!db.isReadOnly || !db.rawQuery(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pending_clip_ingests'", null,
            ).use { it.moveToFirst() }) return@use null
            block(db)
        }
    }

    suspend fun archive(): ClipArchive = withContext(Dispatchers.IO) {
        checkIdentity()
        database { db ->
            val columns = db.rawQuery("PRAGMA table_info(pending_clip_ingests)", null).use { rows ->
                buildSet { while (rows.moveToNext()) add(rows.getString(1)) }
            }
            val required = setOf("id", "operation_key", "auth_scope", "server_fingerprint", "delivery", "status",
                "terminal_at", "created_at", "remote_job_id", "ack_json", "error_json", "result_json", "retry_count",
                "source", "context_json", "request_json")
            if (!columns.containsAll(required)) {
                return@database ClipArchive(emptyList(), db.rawQuery("SELECT count(*) FROM pending_clip_ingests", null)
                    .use { it.moveToFirst(); it.getInt(0) })
            }
            val visible = mutableListOf<PreviousClip>()
            var hidden = 0
            db.rawQuery("""SELECT id, operation_key, auth_scope, server_fingerprint, status, delivery, terminal_at,
                    created_at, remote_job_id, retry_count, CASE WHEN ack_json IS NULL THEN NULL ELSE 'ack' END AS ack_json,
                    CASE WHEN result_json IS NULL THEN NULL ELSE 'result' END AS result_json,
                    CASE WHEN error_json IS NULL THEN NULL
                         WHEN status='created' AND delivery IS NULL AND length(error_json)<=4096 THEN error_json
                         ELSE 'error' END AS error_json
                FROM pending_clip_ingests WHERE terminal_at IS NULL AND (auth_scope=? OR auth_scope IS NULL
                    OR auth_scope='anonymous') ORDER BY created_at DESC,id""", arrayOf("auth:$actor")).use { rows ->
                while (rows.moveToNext()) {
                    val item = previousClip(rows.row(), actor, server)
                    if (item == null) hidden++ else visible.add(item)
                }
            }
            checkIdentity()
            ClipArchive(visible, hidden)
        } ?: ClipArchive(emptyList(), 0)
    }

    private fun android.database.Cursor.row() = JSONObject().also { value ->
        for (index in 0 until columnCount) value.put(getColumnName(index),
            if (isNull(index)) JSONObject.NULL else getString(index))
    }

    private suspend fun load(entry: PreviousClip) = withContext(Dispatchers.IO) {
        checkIdentity()
        database { db ->
            db.rawQuery("""SELECT * FROM pending_clip_ingests WHERE id=? AND operation_key=?
                AND auth_scope=? AND server_fingerprint=? AND terminal_at IS NULL""",
                arrayOf(entry.id, entry.key, "auth:$actor", server)).use { rows ->
                if (!rows.moveToFirst()) throw RequestError(403)
                decodeDraft(rows.row(), actor, server, entry)
            }
        } ?: throw RequestError(403)
    }

    private suspend fun authorize(ticket: ClipTicket) {
        checkIdentity()
        if (ticket.actor != actor || ticket.server != server) throw RequestError(403)
        client.requireLegacyActor()
        ticket.session?.let {
            val native = client as? AuthenticatedClient ?: throw RequestError(403)
            native.checkLegacySession(it, ticket.project)
        }
        ticket.project?.let { project ->
            val result = client.legacyGet("/api/projects/" + segment(project))
            val data = result.optJSONObject("project") ?: result
            if (data.opt("id") != project || !granted(data, actor, client.role, "write")) throw RequestError(403)
        }
        ticket.target?.let {
            val node = client.browse(it, ticket.project)
            if (node.offline || node.parent?.add != true) throw RequestError(403)
        }
        checkIdentity()
    }

    suspend fun pending(): List<ClipTicket> = client.readLocal(PENDING_CLIPS)?.list("operations").orEmpty().map {
        ClipTicket(privateId(it.stringOrNull("key")) ?: throw ProtocolError(), it.text("actor"), it.text("server"),
            it.text("hash"), optionalId(it, "target"), optionalId(it, "session"), optionalId(it, "project"),
            it.strings("uploads"), optionalId(it, "job"))
    }.filter { it.actor == actor && it.server == server }

    private suspend fun record(records: List<ClipTicket>) {
        client.writeLocal(PENDING_CLIPS, JSONObject().put("operations", JSONArray(records.map(ClipTicket::json))))
    }

    private suspend fun lookup(ticket: ClipTicket): Receipt? {
        checkIdentity()
        val result = try {
            client.get("$CLIP_JOBS/by-idempotency-key/" + segment(ticket.key))
        } catch (failure: RequestError) {
            if (failure.status != 404) throw failure
            if (ticket.jobId == null) return null
            client.get("$CLIP_JOBS/" + segment(ticket.jobId))
        }
        if (result.offline) throw RequestError(403)
        checkIdentity()
        return parseReceipt(result.obj(), actor, ticket)
    }

    suspend fun inspect(entry: PreviousClip): CheckedClip {
        val draft = load(entry)
        authorize(draft.ticket)
        if (entry.state == "local_pending") return CheckedClip(null, draft)
        val result = lookup(draft.ticket)
        return CheckedClip(result, draft.takeIf { result == null && entry.mayResume })
    }

    suspend fun reconcile(ticket: ClipTicket): Receipt? = clipLock.withLock {
        authorize(ticket)
        val result = lookup(ticket)
        if (result != null) record(pending().filterNot { it.key == ticket.key })
        result
    }

    suspend fun submit(draft: ClipDraft, legacy: PreviousClip? = null): Receipt = clipLock.withLock {
        val ticket = draft.ticket
        authorize(ticket)
        if (legacy != null) {
            if (!legacy.mayResume || load(legacy).ticket != ticket) throw RequestError(403)
            lookup(ticket)?.let { return@withLock it }
        }
        val before = pending()
        if (before.any { it.key == ticket.key }) throw RequestError(409)
        record(before + ticket)
        deliver(draft, before)
    }

    /** Sends an unacknowledged ticket again under its own operation ID, never a new one. */
    suspend fun resend(draft: ClipDraft): Receipt = clipLock.withLock {
        val ticket = draft.ticket
        authorize(ticket)
        val before = pending()
        if (ticket !in before) throw RequestError(409)
        val settled = before.filterNot { it.key == ticket.key }
        val received = lookup(ticket)
        if (received == null) deliver(draft, settled) else received.also { record(settled) }
    }

    private suspend fun deliver(draft: ClipDraft, settled: List<ClipTicket>): Receipt {
        val ticket = draft.ticket
        val context = buildMap {
            ticket.project?.let { put("project_id", it) }
            ticket.session?.let { put("session_id", it) }
        }
        checkIdentity()
        val response = client.send("POST", CLIP_JOBS, draft.data, context, idempotencyKey = ticket.key)
        checkIdentity()
        if (response.offline) throw RequestError(403)
        val receipt = parseReceipt(response.obj(), actor, ticket)
        record(settled)
        return receipt
    }

    suspend fun progress(id: String): Receipt {
        checkIdentity()
        val row = client.legacyGet("$CLIP_JOBS/" + segment(id))
        checkIdentity()
        return parseReceipt(row, actor, expectedJob = id)
    }

    suspend fun history(): List<Receipt> {
        checkIdentity()
        val data = client.legacyGet(CLIP_JOBS, mapOf("limit" to "50"))
        checkIdentity()
        return data.getJSONArray("jobs").objects().map { parseReceipt(it, actor) }
    }
}

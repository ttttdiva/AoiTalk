package com.aoitalk.mobile

import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.io.IOException
import java.io.InterruptedIOException
import java.net.ConnectException
import java.net.SocketTimeoutException
import java.net.UnknownHostException

class SyncTest {
    private val edit = PendingWrite(13, "operation", "queued", JSONObject()
        .put("table", "tasks").put("entity_id", "task").put("action", "update")
        .put("base_updated_at", "revision").put("payload", JSONObject().put("title", "朝会")))

    @Test fun taskMutationAndReceiptRemainBoundToOperationAndRevision() {
        val request = taskRequest(edit)
        assertEquals("task", request.text("task_id"))
        assertEquals("revision", request.text("expected_updated_at"))
        assertEquals("朝会", request.getJSONObject("changes").text("title"))
        val ok = JSONObject().put("operation_id", edit.id).put("action", "update").put("committed", true)
        assertTrue(isTaskReceipt(edit, ok))
        assertFalse(isTaskReceipt(edit, ok.put("committed", false)))
        assertFalse(isTaskReceipt(edit, ok.put("committed", true).put("action", "delete")))
        assertFalse(isTaskReceipt(edit, ok.put("action", "update").put("operation_id", "other")))
    }

    @Test fun operationReplayKeepsDeviceSequenceAndPayload() {
        val original = outgoing(edit, "device", 3)
        assertEquals(original.toString(), outgoing(edit.copy(state = "retry"), "device", 3).toString())
        val row = original.getJSONArray("ops").getJSONObject(0)
        assertEquals(13L, row.getLong("op_seq"))
        assertEquals(edit.id, row.text("op_id"))
        assertEquals("revision", row.getJSONObject("base").text("updated_at"))
        val older = outgoing(edit, "device", 2).getJSONArray("operations").getJSONObject(0)
        assertEquals("revision", older.text("base_updated_at"))
    }

    @Test fun mixedOrUnrelatedReceiptsAreNeverSuccess() {
        val row = JSONObject().put("op_id", edit.id).put("status", "applied")
        val receipts = JSONArray().put(row)
        val reply = JSONObject().put("results", receipts)
        assertEquals("done", receiptState(edit, 3, reply))
        assertThrows(ProtocolError::class.java) { receiptState(edit, 2, reply) }
        row.put("status", "applied_partial")
        assertEquals("conflict", receiptState(edit, 3, reply))
        row.put("status", "ok")
        assertEquals("done", receiptState(edit, 2, reply))
        row.put("op_id", "other")
        assertThrows(IllegalArgumentException::class.java) { receiptState(edit, 2, reply) }
        receipts.put(row.put("op_id", edit.id))
        assertThrows(IllegalArgumentException::class.java) { receiptState(edit, 2, reply) }
    }

    @Test fun docsReceiptUpdatedAtAndPerEntityOrderingGuard() {
        val createOp = PendingWrite(1, "op-create", "queued", JSONObject()
            .put("table", "knowledge_nodes").put("entity_id", "n1").put("action", "create")
            .put("base_updated_at", JSONObject.NULL).put("payload", JSONObject().put("title", "o")))
        val updateOp = PendingWrite(2, "op-update", "queued", JSONObject()
            .put("table", "knowledge_nodes").put("entity_id", "n1").put("action", "update")
            .put("base_updated_at", JSONObject.NULL).put("payload", JSONObject().put("title", "offchild")))
        val otherOp = PendingWrite(3, "op-other", "queued", JSONObject()
            .put("table", "knowledge_nodes").put("entity_id", "n2").put("action", "create")
            .put("base_updated_at", JSONObject.NULL).put("payload", JSONObject().put("title", "other")))

        val v3Receipt = JSONObject().put("results", JSONArray().put(
            JSONObject().put("op_id", "op-create").put("status", "applied")
                .put("entity", JSONObject().put("id", "n1").put("updated_at", "2026-12-29T07:30:00Z")),
        ))
        assertEquals("2026-12-29T07:30:00Z", receiptUpdatedAt(createOp, 3, v3Receipt))

        val v2Receipt = JSONObject().put("results", JSONArray().put(
            JSONObject().put("op_id", "op-create").put("status", "ok")
                .put("server_updated_at", "2026-12-29T07:31:00Z"),
        ))
        assertEquals("2026-12-29T07:31:00Z", receiptUpdatedAt(createOp, 2, v2Receipt))

        // Normal order picks createOp first
        assertEquals("op-create", selectNextPendingWrite(listOf(createOp, updateOp, otherOp), emptySet())?.id)
        // If createOp failed into needsReview, updateOp for the SAME entity is blocked while otherOp can proceed
        assertEquals(
            "op-other",
            selectNextPendingWrite(listOf(createOp.copy(state = "rejected"), updateOp, otherOp), emptySet())?.id,
        )
        // If createOp was already attempted and stayed pending, updateOp for the same entity is also blocked
        assertEquals(
            "op-other",
            selectNextPendingWrite(listOf(createOp, updateOp, otherOp), setOf("op-create"))?.id,
        )
    }

    @Test fun v2PullAsksOnlyForTablesThatAScreenReadsAndTasksComeBeforeDocs() {
        // The v2 endpoint answers HTTP 400 for `spaces`. Messages took 580 requests that no screen used.
        assertFalse("spaces" in v2Tables)
        assertFalse("conversation_messages" in v2Tables)
        assertEquals(listOf("projects", "tasks", "task_occurrences"), v2Tables.take(3))
        assertTrue(v2Tables.drop(3).all { it.startsWith("knowledge_") })
        assertEquals(v2Tables.size, v2Tables.toSet().size)
    }

    @Test fun refusedPositionStartsOverInsteadOfRepeatingTheSameRefusal() {
        assertTrue(restartsPull(RequestError(400, detail = "Docs sync snapshot changed; restart pull")))
        assertTrue(restartsPull(RequestError(409)))
        assertTrue(restartsPull(RestartPull()))
        assertFalse(restartsPull(RequestError(403)))
        assertFalse(restartsPull(IOException("connection changed")))
    }

    @Test fun nodesEndAfterTheFirstPageAndOtherTablesFollowTheirCursor() {
        val page = JSONObject().put("cursor", "b")
        assertNull(nextPage("knowledge_nodes", null, page, more = true))
        assertEquals("b", nextPage("tasks", "a", page, more = true))
        assertThrows(RestartPull::class.java) { nextPage("tasks", "b", page, more = true) }
        assertThrows(RestartPull::class.java) { nextPage("tasks", "a", JSONObject().put("cursor", JSONObject.NULL), more = true) }
        assertNull(nextPage("tasks", "a", JSONObject().put("cursor", JSONObject.NULL), more = false))
    }

    @Test fun permissionChangeBetweenDocsPagesStartsDocsOver() {
        val state = JSONObject()
        val reply = JSONObject().put("docs_scope_revision", "r1").put("docs_scope_digest", "d1")
        checkDocsScope(state, reply)
        checkDocsScope(state, reply)
        assertEquals("r1", state.text("acl"))
        assertThrows(RestartPull::class.java) { checkDocsScope(state, reply.put("docs_scope_revision", "r2")) }
    }

    @Test fun pullFailureNamesThePartThatStopped() {
        val cut = pullFailureMessage(UnknownHostException("host"), "tasks")
        assertTrue(cut.contains("タスクの同期中に通信が切れました"))
        assertTrue(cut.contains("続きから再開"))
        assertTrue(pullFailureMessage(SocketTimeoutException("timeout"), "task_occurrences").contains("応答が止まりました"))
        assertTrue(pullFailureMessage(RestartPull(), "knowledge_fields").startsWith("タスクと予定は同期済みです。"))
        assertTrue(pullFailureMessage(RequestError(500), "tasks").contains("HTTP 500"))
        val unreached = pullFailureMessage(UnknownHostException("host"), null)
        assertTrue(unreached.contains("始められませんでした"))
        assertFalse(unreached.contains("再開"))
        assertTrue(pullFailureMessage(RequestError(502), null).contains("始められませんでした"))
    }

    @Test fun serverDetailSurfacesInsteadOfGenericInputError() {
        val error = RequestError(400, detail = "Unsupported tables: ['spaces']")
        assertTrue(failureMessage(error).contains("Unsupported tables"))
        assertEquals("入力内容を確認してください。", failureMessage(RequestError(400)))
    }

    @Test fun compositeDocsKeysDoNotRequireAnInventedId() {
        val nested = JSONObject().put("node_id", "node").put("supertag_id", "tag").put("field_id", "field")
        assertEquals("node:tag", snapshotId("knowledge_node_supertags", nested))
        assertEquals("tag:field", snapshotId("knowledge_supertag_fields", nested))
        assertEquals("node:field", snapshotId("knowledge_field_values", nested))
    }

    @Test fun unrecognizedMembershipCannotEnterSnapshotAndHideDropsAllViews() {
        val allowed = mapOf("project:mine" to setOf("tasks"))
        val item = JSONObject().put("op", "upsert").put("entity_id", "id").put("table", "tasks")
            .put("row", JSONObject().put("id", "id")).put("scope_keys", JSONArray().put("project:mine"))
        assertEquals(listOf("project:mine"), parseChange(item, allowed).memberships)
        item.put("scope_keys", JSONArray().put("project:other"))
        assertThrows(IllegalArgumentException::class.java) { parseChange(item, allowed) }
        val removed = parseChange(item.put("op", "hide"), allowed)
        assertNull(removed.data)
        assertTrue(removed.memberships.isEmpty())
    }

    @Test fun waitingOccurrencesAreDistinctAndDoNotDoubleCountTheirTask() {
        val task = JSONObject().put("id", "task").put("title", "朝会").put("status", "closed")
            .put("effective_status", "waiting_next_occurrence").put("start_at", "2026-12-01T09:00:00")
        val occurrence = JSONObject().put("task_id", "task").put("id", "next").put("start_at", "2026-12-14T10:00:00")
        assertEquals("次回待ち", taskStatus(task))
        assertEquals("next", calendarEntries(listOf(task), listOf(occurrence)).single().text("id"))
        assertFalse(occurrence.has("occurrence"))
    }

    @Test fun changingTitleDoesNotTruncateExistingSeconds() {
        val task = JSONObject().put("title", "前").put("start_at", "2026-12-01T09:00:08")
            .put("all_day", false).put("status", "todo").put("priority", "low").put("project_id", "p")
        val patch = taskFields("後", "", "todo", "low", "2026-12-01 09:00", "", false, "p", task)
        assertEquals(1, patch.length())
        assertEquals("後", patch.text("title"))
        assertThrows(IllegalArgumentException::class.java) {
            taskFields("後", "", "todo", "low", "2026-12-02", "2026-12-01", false, "p", task)
        }
    }

    @Test fun projectRoleAloneCannotGrantMutationAndFileWhitespaceIsPreserved() {
        val membership = JSONObject().put("role", "admin")
        val project = JSONObject().put("owner_id", "other").put("membership", membership)
        assertFalse(granted(project, "me", "user", "manage_members"))
        membership.put("permissions", JSONObject().put("manage_members", true))
        assertTrue(granted(project, "me", "user", "manage_members"))
        assertFalse(granted(project, "me", "user", "write"))
        assertTrue(granted(project, "other", "user", "write"))
        assertEquals(" a\n  b\t", normalizeText("\uFEFF a\r\n  b\t"))
    }

    @Test
    fun secureClientConfiguresExplicitReadAndWriteTimeouts() {
        val http = secureClient()
        assertTrue("readTimeout must not fall back to OkHttp 10s default", http.readTimeoutMillis >= 30_000)
        assertTrue("writeTimeout must not fall back to OkHttp 10s default", http.writeTimeoutMillis >= 30_000)
        assertTrue(http.callTimeoutMillis >= 30_000)
        assertTrue(SYNC_PULL_TIMEOUT_SECONDS >= 60L)
    }

    @Test
    fun failureClassificationAndMessagesDistinguishTimeoutUnreachableAuthAndServerError() {
        val timeout = SocketTimeoutException("timeout")
        assertEquals("timeout", failureCategory(timeout))
        assertTrue(failureMessage(timeout).contains("タイムアウト"))

        val callTimeout = InterruptedIOException("timeout")
        assertEquals("timeout", failureCategory(callTimeout))
        assertTrue(failureMessage(callTimeout).contains("タイムアウト"))

        val interrupted = InterruptedIOException("stream interrupted")
        assertEquals("io_error", failureCategory(interrupted))
        assertEquals("通信できません。接続を確認して再試行してください。", failureMessage(interrupted))

        val dns = UnknownHostException("nk-h01.f5.si")
        assertEquals("unreachable", failureCategory(dns))
        assertEquals("unreachable", failureCategory(ConnectException("refused")))
        assertEquals("通信できません。接続を確認して再試行してください。", failureMessage(dns))

        val changed = IOException("connection changed")
        assertEquals("network_changed", failureCategory(changed))

        assertEquals("auth_401", failureCategory(RequestError(401)))
        assertEquals("auth_403", failureCategory(RequestError(403)))
        assertEquals("server_5xx", failureCategory(RequestError(502)))
        assertEquals("gateway_auth", failureCategory(GatewayError()))
        assertEquals("protocol_error", failureCategory(ProtocolError()))
    }

    @Test
    fun syncFailureLogIncludesPhaseTableCategoryAndStatus() {
        val timeoutLine = formatSyncFailureLog(
            phase = "pullV2",
            table = "knowledge_nodes",
            route = "https://nk-h01.f5.si",
            error = SocketTimeoutException("read timed out"),
        )
        assertTrue(timeoutLine.contains("phase=pullV2"))
        assertTrue(timeoutLine.contains("table=knowledge_nodes"))
        assertTrue(timeoutLine.contains("category=timeout"))
        assertTrue(timeoutLine.contains("error=SocketTimeoutException"))
        assertTrue(timeoutLine.contains("route=https://nk-h01.f5.si"))

        val authLine = formatSyncFailureLog(
            phase = "protocol",
            table = null,
            route = "https://nk-h01.f5.si",
            error = RequestError(401, code = "token_expired"),
        )
        assertTrue(authLine.contains("category=auth_401"))
        assertTrue(authLine.contains("status=401"))
        assertTrue(authLine.contains("code=token_expired"))
    }

    @Test
    fun transientRetryRecoversFromTimeoutAndNetworkChangeButNotAuth() = runBlocking {
        var attempts = 0
        val retried = mutableListOf<String>()
        val value = withTransientRetry(
            maxAttempts = 3,
            delayMs = { 0L },
            onRetry = { attempt, error -> retried.add("$attempt:${failureCategory(error)}") },
        ) {
            attempts++
            when (attempts) {
                1 -> throw SocketTimeoutException("timeout")
                2 -> throw IOException("connection changed")
                else -> "ok"
            }
        }
        assertEquals("ok", value)
        assertEquals(3, attempts)
        assertEquals(listOf("1:timeout", "2:network_changed"), retried)

        var authAttempts = 0
        try {
            withTransientRetry(maxAttempts = 3, delayMs = { 0L }) {
                authAttempts++
                throw RequestError(401)
            }
            fail("Expected RequestError(401)")
        } catch (e: RequestError) {
            assertEquals(401, e.status)
        }
        assertEquals(1, authAttempts)
    }

    @Test fun pullWaitsThroughAServerRestart() {
        assertEquals(listOf(1_000L, 2_000L, 4_000L, 8_000L, 16_000L, 30_000L, 30_000L), (1..7).map(::pullRetryDelay))
        assertTrue((1..9).sumOf(::pullRetryDelay) > 120_000L)
    }

    @Test fun aRestartingServerDoesNotCostTheLocalCopy() {
        for (status in listOf(401, 403)) assertTrue(deniesAccess(RequestError(status)))
        for (status in listOf(404, 409, 500, 502, 503, 504)) assertFalse(deniesAccess(RequestError(status)))
        assertTrue(isTransient(RequestError(502)))
    }

    @Test fun missingEntityCostsOnlyItsOwnRow() {
        val id = "20605970-4341-4639-8688-1718cc020775"
        assertEquals("tasks" to id, missingRow("/api/tasks/$id"))
        assertEquals("knowledge_nodes" to id, missingRow("/api/docs/nodes/$id"))
        assertNull(missingRow("/api/tasks/$id/comments"))
        assertNull(missingRow("/api/conversations/$id"))
        assertNull(missingRow("/api/explorer/list"))
    }

    @Test fun onlyRowsOfLocalPagesAreStored() {
        val pages = setOf("a")
        fun row(vararg fields: Pair<String, String>) = JSONObject(mapOf(*fields))
        assertTrue(belongsToLocalPages("knowledge_node_supertags", row("node_id" to "a", "supertag_id" to "t"), pages))
        assertFalse(belongsToLocalPages("knowledge_node_supertags", row("node_id" to "b", "supertag_id" to "t"), pages))
        assertFalse(belongsToLocalPages("knowledge_field_values", row("node_id" to "b", "field_id" to "f"), pages))
        assertTrue(belongsToLocalPages("knowledge_edges", row("source_node_id" to "b", "target_node_id" to "a"), pages))
        assertFalse(belongsToLocalPages("knowledge_edges", row("source_node_id" to "b", "target_node_id" to "c"), pages))
        assertTrue(belongsToLocalPages("knowledge_fields", row("id" to "f"), pages))
        assertTrue(belongsToLocalPages("tasks", row("id" to "t"), emptySet()))
    }
}

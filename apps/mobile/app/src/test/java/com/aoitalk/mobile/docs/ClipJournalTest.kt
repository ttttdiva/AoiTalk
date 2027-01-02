package com.aoitalk.mobile.docs

import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.RequestError
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class ClipJournalTest {
    private val actor = newId()
    private val server = "https://qa.invalid/at"
    private val operation = newId()
    private val attachment = newId()
    private val session = newId()
    private val project = newId()
    private val destination = newId()
    private val job = newId()
    private val source = "\r\n先頭の行  \r\n\t本文\r\n"
    private val request = JSONObject().put("source", source).put("upload_ids", JSONArray().put(attachment))
        .put("target_node_id", destination).put("detail_level", "detailed").put("quality", "high")
        .put("enable_external_research", false).put("skip_image_recognition", true)
    private fun original() = JSONObject().put("id", newId()).put("operation_key", operation)
        .put("source", source).put("request_json", request.toString()).put("status", "created")
        .put("auth_scope", "auth:$actor").put("server_fingerprint", server).put("retry_count", 0)
        .put("context_json", JSONObject().put("project_id", project).put("session_id", session).toString())

    private val ticket = ticketFor(operation, actor, server, request, session, project)
    private fun ack() = JSONObject().put("job_id", job).put("status", "queued")
        .put("actor_user_id", actor).put("source_sha256", ticket.sourceHash).put("idempotency_key", operation)
        .put("upload_ids", JSONArray().put(attachment)).put("session_id", session)
        .put("project_id", project).put("target_node_id", destination)

    @Test fun archiveNeverClaimsAnonymousServerUnknownOrUnkeyedDrafts() {
        assertNull(previousClip(original().put("auth_scope", "anonymous"), actor, server))
        assertNull(previousClip(original().put("server_fingerprint", JSONObject.NULL), actor, server))
        assertNull(previousClip(original().put("operation_key", JSONObject.NULL), actor, server))
        assertNull(previousClip(original().put("terminal_at", "end"), actor, server))
        assertNull(previousClip(original(), newId(), server))
        assertNull(previousClip(original(), actor, "https://other.invalid"))
    }

    @Test fun onlyExplicitUnattemptedRecordsAreResumable() {
        val entry = original()
        assertTrue(requireNotNull(previousClip(entry, actor, server)).mayResume)
        assertTrue(requireNotNull(previousClip(entry.put("status", "remote_ready").put("delivery", "remote"), actor, server)).mayResume)
        for (field in listOf("ack_json", "error_json", "remote_job_id")) {
            val withReceipt = JSONObject(entry.toString()).put(field, "existing")
            assertFalse(requireNotNull(previousClip(withReceipt, actor, server)).mayResume)
        }
        for (state in listOf("remote_unknown", "remote_pending")) {
            assertFalse(requireNotNull(previousClip(entry.put("status", state), actor, server)).mayResume)
        }
        assertFalse(requireNotNull(previousClip(entry.put("delivery", "local").put("status", "local_pending"), actor, server)).mayResume)
    }

    @Test fun localUnavailableBeforeDeliveryCanBeInspectedAfterAnEmptyLookup() {
        val local = JSONObject(request.toString()).put("upload_ids", JSONArray())
        val row = original().put("delivery", JSONObject.NULL).put("request_json", local.toString())
            .put("error_json", JSONObject().put("kind", "local_unavailable").put("message", "保存先未取得").toString())
        val summary = JSONObject(row.toString()).apply { remove("source"); remove("request_json") }
        val record = requireNotNull(previousClip(summary, actor, server))
        assertTrue(record.mayResume)
        val verified = decodeDraft(row, actor, server, record)
        assertEquals(source, verified.data.getString("source"))
        assertEquals(operation, verified.ticket.key)
        assertFalse(row.has("remote_job_id"))
        assertThrows(ProtocolError::class.java) {
            decodeDraft(row.put("request_json", request.toString()), actor, server, record)
        }
    }

    @Test fun anyRemoteEvidenceOrOtherFailureKeepsDeferredClipsQuarantined() {
        val local = JSONObject().put("kind", "local_unavailable").put("message", "未処理")
        val before = original().put("error_json", local.toString())
        fun check(row: JSONObject) = assertNotEquals(true, previousClip(row, actor, server)?.mayResume)
        for (key in listOf("remote_job_id", "ack_json", "result_json")) check(JSONObject(before.toString()).put(key, "exists"))
        check(JSONObject(before.toString()).put("retry_count", 1))
        check(JSONObject(before.toString()).put("delivery", "remote").put("status", "remote_ready"))
        check(JSONObject(before.toString()).put("status", "remote_unknown"))
        check(JSONObject(before.toString()).put("error_json", "malformed"))
        check(JSONObject(before.toString()).put("error_json", local.put("extra", 1).toString()))
        check(JSONObject(before.toString()).put("error_json", JSONObject().put("kind", "timeout").put("message", "未処理").toString()))
    }

    @Test fun sourceHashOnlyNormalizesLineEndingsAndTicketContainsNoDraftText() {
        val normalized = JSONObject(request.toString()).put("source", "\n先頭の行  \n\t本文\n")
        assertEquals(ticket, ticketFor(operation, actor, server, normalized, session, project))
        assertNotEquals(ticket.sourceHash, ticketFor(operation, actor, server,
            JSONObject(request.toString()).put("source", source.trim()), session, project).sourceHash)
        assertFalse(ticket.json().toString().contains("先頭の行"))
        assertEquals(operation, ticket.json().getString("key"))
    }

    @Test fun malformedLegacyRequestOrChangedIdentityIsRejectedWithoutFallback() {
        val row = original()
        val item = requireNotNull(previousClip(row, actor, server))
        val draft = decodeDraft(row, actor, server, item)
        assertEquals(ticket, draft.ticket)
        assertEquals(source, draft.data.getString("source"))
        assertFalse(draft.data.getBoolean("enable_external_research"))
        assertThrows(RequestError::class.java) { decodeDraft(row, actor, "other", item) }
        assertThrows(ProtocolError::class.java) {
            decodeDraft(row.put("request_json", JSONObject(request.toString())
                .put("enable_external_research", "true").toString()), actor, server, item)
        }
        assertThrows(ProtocolError::class.java) {
            decodeDraft(row.put("request_json", JSONObject(request.toString()).put("external_v5", true).toString()), actor, server, item)
        }
    }

    @Test fun mixedAcknowledgmentsAndUnverifiedSuccessCannotResolveADraft() {
        assertEquals(job, parseReceipt(ack(), actor, ticket).id)
        assertThrows(RequestError::class.java) { parseReceipt(ack(), "other", ticket) }
        for (field in listOf("idempotency_key", "project_id", "session_id", "target_node_id", "source_sha256")) {
            assertThrows(ProtocolError::class.java) { parseReceipt(ack().put(field, newId()), actor, ticket) }
        }
        assertThrows(ProtocolError::class.java) { parseReceipt(ack().put("upload_ids", JSONArray()), actor, ticket) }
        assertThrows(ProtocolError::class.java) { parseReceipt(ack(), actor, ticket.copy(jobId = newId())) }
        assertThrows(ProtocolError::class.java) { parseReceipt(ack().put("status", "succeeded"), actor, ticket) }
        val result = ack().put("status", "succeeded").put("result", JSONObject().put("open_node_id", destination))
        assertEquals(destination, parseReceipt(result, actor, ticket, job).destination)
    }
}

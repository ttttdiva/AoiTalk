package com.aoitalk.mobile.docs

import android.content.Context
import android.content.ContextWrapper
import com.aoitalk.mobile.*
import com.aoitalk.mobile.chat.SyntheticClient
import kotlinx.coroutines.runBlocking
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.io.IOException
import java.time.LocalDate
import java.util.UUID

class PersonalDocumentsTest {
    private val followupId = UUID.randomUUID().toString()
    private val topicId = UUID.randomUUID().toString()
    private val receiptId = UUID.randomUUID().toString()
    private val archiveId = UUID.randomUUID().toString()

    // The ledger only needs a Context for the legacy archive, which a non-authenticated client never reaches.
    private val context: Context = Class.forName("sun.misc.Unsafe").let { type ->
        val unsafe = type.getDeclaredField("theUnsafe").apply { isAccessible = true }.get(null)
        type.getMethod("allocateInstance", Class::class.java).invoke(unsafe, ContextWrapper::class.java) as Context
    }

    private fun followup(kind: String = "printed_deadline", status: String = "open") = JSONObject()
        .put("id", followupId).put("topic_node_id", topicId).put("document_title", "Docs上の題名")
        .put("document_name", "運転免許証").put("kind", kind).put("field_label", "有効期限")
        .put("suggested_date", "2027-03-01").put("printed_date", "2027-03-31").put("page_index", 2)
        .put("basis", "有効期限 2027年3月31日").put("action", "更新手続き").put("status", status)
        .put("task_id", JSONObject.NULL)

    private fun receipt(status: String = "stored", ocr: String? = "complete", unread: List<Int> = emptyList()) =
        JSONObject().put("id", receiptId).put("file_id", "drive-file").put("revision", "r1").put("name", "scan.pdf")
            .put("status", status).put("replacement", true).put("duplicate", false)
            .put("error_message", JSONObject.NULL).put("topic_node_id", JSONObject.NULL)
            .put("preserved", status == "stored").put("ocr_status", ocr ?: JSONObject.NULL)
            .put("unread_pages", JSONArray(unread)).put("trash_status", "blocked")
            .put("trash_reason", "ocr_incomplete").put("updated_at", "2026-12-23T01:00:00+00:00")

    private fun client() = SyntheticClient().apply { online.value = true }

    @Test fun printedDeadlinesAndSuggestedRechecksStayDistinct() {
        val printed = parseDocumentFollowup(followup())
        val suggested = parseDocumentFollowup(followup("suggested_recheck"))
        assertEquals("書類に記載の期限", printed.kindLabel)
        assertEquals("再確認の提案", suggested.kindLabel)
        assertEquals(2, printed.page)
        assertEquals("2027-03-31", suggested.printedDate)
        assertThrows(ProtocolError::class.java) { parseDocumentFollowup(followup("reminder")) }
        assertThrows(ProtocolError::class.java) { parseDocumentFollowup(followup().put("suggested_date", "来年")) }
    }

    @Test fun preservationAndReadingAreReportedSeparately() {
        val partial = parseDocumentReceipt(receipt(ocr = "partial", unread = listOf(3, 4)))
        assertEquals("全ページ保全：確認済み", preservationLabel(partial))
        assertEquals("文字の読取：一部（未読 3・4頁）", readingLabel(partial))
        assertEquals("Driveのゴミ箱：移動していません（文字の読取が不完全です）", trashLabel(partial))
        assertEquals("文字の読取：していません", readingLabel(parseDocumentReceipt(receipt(ocr = "unsupported"))))
        assertFalse(partial.canImport)
        for (status in listOf("failed", "missing", "excluded")) {
            val row = parseDocumentReceipt(receipt(status, ocr = null))
            assertTrue(row.canImport)
            assertEquals("全ページ保全：未確認", preservationLabel(row))
        }
    }

    @Test fun readingNeverDecidesAndOnlyAnExplicitAcceptSendsTheChosenDate() = runBlocking {
        val client = client()
        client.read = { path, query ->
            assertEquals("/api/personal-documents/followups", path)
            assertEquals("open", query["status"])
            JSONObject().put("items", JSONArray().put(followup()))
        }
        val api = PersonalDocuments(client, ClipJournal(client, context))
        val shown = api.followups().single()
        assertEquals(listOf("GET /api/personal-documents/followups"), client.log)
        client.write = { method, path, body ->
            assertEquals("POST", method)
            assertEquals("/api/personal-documents/followups/$followupId/accept", path)
            assertEquals("2027-02-15", body!!.getString("on_date"))
            followup(status = "accepted")
        }
        api.accept(shown, LocalDate.of(2027, 2, 15))
        client.write = { _, path, body ->
            assertEquals("/api/personal-documents/followups/$followupId/dismiss", path)
            assertNull(body)
            followup(status = "dismissed")
        }
        api.dismiss(shown)
        assertEquals(3, client.log.size)
    }

    @Test fun retryTargetsTheSameReceipt() = runBlocking {
        val client = client()
        client.write = { _, path, _ ->
            assertEquals("/api/personal-documents/drive/receipts/$receiptId/retry", path)
            receipt()
        }
        val api = PersonalDocuments(client, ClipJournal(client, context))
        assertEquals("stored", api.retry(parseDocumentReceipt(receipt("failed"))).status)
    }

    @Test fun offlineOrAChangedGrantSendsNothing() = runBlocking {
        val client = client()
        val api = PersonalDocuments(client, ClipJournal(client, context))
        val shown = parseDocumentFollowup(followup())
        client.online.value = false
        assertTrue(runCatching { api.accept(shown, LocalDate.now()) }.exceptionOrNull() is IOException)
        assertTrue(runCatching { api.followups() }.exceptionOrNull() is IOException)
        client.online.value = true
        client.permissionRevision.value++
        assertEquals(403, (runCatching { api.dismiss(shown) }.exceptionOrNull() as RequestError).status)
        assertEquals(emptyList<String>(), client.log)
    }

    @Test fun oneSelectionIsOneRequestInTheChosenOrder() {
        val pages = List(3) { UUID.randomUUID().toString() }
        val body = documentRequest(moved(pages, 2, -1), archiveId, skipRecognition = false)
        assertEquals(listOf(pages[0], pages[2], pages[1]), body.strings("upload_ids"))
        assertEquals(archiveId, body.getString("target_node_id"))
        assertFalse(body.getBoolean("enable_external_research"))
        assertEquals("", body.getString("source"))
        assertEquals(pages, moved(pages, 0, -1))
        assertEquals(pages, moved(pages, 2, 1))
    }

    @Test fun anUnreceivedUploadIsResentUnderTheSameOperationId() = runBlocking {
        val base = client()
        base.read = { path, _ ->
            when {
                path == "/api/v2/session" -> JSONObject().put("authenticated", true)
                    .put("user", JSONObject().put("id", "u"))
                path.endsWith("/browse") -> JSONObject().put("parent", JSONObject().put("id", archiveId)
                    .put("title", "個人書類").put("permission", "owner")).put("nodes", JSONArray())
                else -> throw RequestError(404)
            }
        }
        val keys = mutableListOf<String?>()
        var fail = true
        val job = UUID.randomUUID().toString()
        val client = object : MobileClient by base {
            override suspend fun send(method: String, path: String, body: JSONObject?, query: Map<String, String>,
                                      expectedUpdatedAt: String?, idempotencyKey: String?): JsonReply {
                keys.add(idempotencyKey)
                if (fail) throw IOException()
                return JsonReply(JSONObject().put("job_id", job).put("actor_user_id", "u")
                    .put("idempotency_key", idempotencyKey).put("source_sha256", sha256(ByteArray(0)))
                    .put("target_node_id", archiveId).put("upload_ids", body!!.getJSONArray("upload_ids"))
                    .put("status", "queued").put("created_at", "2026-12-23T01:00:00"), status = 202)
            }
        }
        val journal = ClipJournal(client, context)
        val api = PersonalDocuments(client, journal)
        val data = documentRequest(listOf(UUID.randomUUID().toString()), archiveId, skipRecognition = true)
        val draft = ClipDraft(ticketFor(newId(), "u", client.server, data, null, null), data)

        assertTrue(runCatching { api.submit(draft) }.exceptionOrNull() is IOException)
        assertEquals(listOf(draft.ticket), api.unconfirmed(archiveId))
        assertNull(journal.reconcile(draft.ticket))
        assertEquals("checking never sends", 1, keys.size)

        fail = false
        assertEquals(job, journal.resend(draft).id)
        assertEquals(listOf<String?>(draft.ticket.key, draft.ticket.key), keys)
        assertEquals(emptyList<ClipTicket>(), api.unconfirmed(archiveId))
        assertEquals(409, (runCatching { journal.resend(draft) }.exceptionOrNull() as RequestError).status)
        assertEquals(2, keys.size)
    }

    @Test fun onlyDocumentRoutesCarryTheOwnerHeader() {
        fun owner(path: String) = Request.Builder().url("https://server.example.test$path")
            .personalOwner(path, "u").build().header("X-AoiTalk-Personal-Owner")
        assertEquals("u", owner("/api/personal-documents/followups"))
        assertNull(owner("/api/docs/browse"))
    }
}

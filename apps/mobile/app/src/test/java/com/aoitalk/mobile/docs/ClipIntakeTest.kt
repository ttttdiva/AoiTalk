package com.aoitalk.mobile.docs

import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.RequestError
import com.aoitalk.mobile.chat.SyntheticClient
import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class ClipIntakeTest {
    private val record = newId()
    private val node = newId()

    private fun row() = JSONObject().put("id", record).put("created_at", "2026-12-23T01:02:00+00:00")
        .put("status", "needs_review").put("route_kind", "finance_receipt").put("confidence", 0.42)
        .put("original_filename", "scan.jpg").put("review_reason", "金額を読み切れません")
        .put("reason", "レシートと判断")

    @Test fun recordKeepsRouteConfidenceAndReviewState() {
        val parsed = requireNotNull(parseIntakeRecord(row()))
        assertEquals(record, parsed.id)
        assertEquals("scan.jpg", parsed.title)
        assertEquals("レシートと判断", parsed.reason)
        assertEquals("金額を読み切れません", parsed.guide?.cause)
        assertEquals("処理工程", parsed.guide?.stage)
        assertEquals("家計", intakeLabel(parsed.route))
        assertEquals(42, parsed.confidence)
        assertTrue(parsed.needsReview)
        assertFalse(parsed.corrected)
        assertTrue(parsed.tasks.isEmpty())
    }

    @Test fun missingFieldsAreToleratedAndUnusableRowsDropped() {
        val bare = requireNotNull(parseIntakeRecord(JSONObject().put("id", "a").put("status", "corrected")
            .put("confidence", "high").put("source_text", "\n 一行目 \n二行目")))
        assertEquals("一行目", bare.title)
        assertNull(bare.confidence)
        assertTrue(bare.corrected)
        assertEquals("未分類", intakeLabel(bare.route))
        assertNull(parseIntakeRecord(JSONObject().put("title", "IDなし")))
        assertNull(parseIntakeRecord(JSONObject().put("id", "../x")))
        assertThrows(ProtocolError::class.java) { parseIntakeRecords(JSONObject().put("ok", true)) }
    }

    @Test fun onlyDocsPagesAndWebLinksCanBeOpened() {
        val person = requireNotNull(parseIntakeRecord(row().put("route_kind", "person")
            .put("destination_id", newId()).put("destination_url", "#/docs/$node")))
        assertEquals(node, person.nodeId)
        assertNull(person.link)
        assertNull(requireNotNull(parseIntakeRecord(row().put("destination_url", "#/personal/finance"))).nodeId)
        val docs = requireNotNull(parseIntakeRecord(row().put("route_kind", "docs").put("destination_id", node)
            .put("destination_url", "javascript:alert(1)")))
        assertEquals(node, docs.nodeId)
        assertNull(docs.link)
        val outside = requireNotNull(parseIntakeRecord(row().put("route_kind", "files")
            .put("sub_kind", "sample").put("destination_id", node)
            .put("destination_url", "https://library.example.test/item/1")))
        assertEquals("作例", outside.kind)
        assertNull(outside.nodeId)
        assertEquals("https://library.example.test/item/1", outside.link)
    }

    @Test fun taskCandidatesKeepTheirServerIndex() {
        val tasks = requireNotNull(parseIntakeRecord(row().put("task_candidates", JSONArray()
            .put(JSONObject().put("title", "")).put(JSONObject().put("title", "支払う").put("due_hint", "月末"))
            .put(JSONObject().put("title", "返信").put("due_date", "2027-01-05").put("task_id", newId()))))).tasks
        assertEquals(listOf(1, 2), tasks.map { it.index })
        assertEquals("月末", tasks[0].due)
        assertNull(tasks[0].createdTaskId)
        assertNotNull(tasks[1].createdTaskId)
        assertEquals("2027-01-05", tasks[1].due)
    }

    @Test fun routeKeysAndStoreNamesShareOneLabel() {
        assertEquals(
            listOf("家計", "人物", "契約・サブスク", "購入品・家電", "Docs", "ファイル"),
            intakeChoices.map { it.label },
        )
        assertEquals("家計", intakeLabel("finance_receipt"))
        assertEquals("ファイル", intakeLabel("file"))
        assertEquals("未分類", intakeLabel("unknown"))
        assertEquals("未分類", intakeLabel("legacy_external"))
    }

    @Test fun serverGuideAndRetryActionsAreUnderstood() = runBlocking {
        val guide = JSONObject().put("code", "llm_compose_failed")
            .put("stage", "Docsの文章を作成する工程").put("cause", "文章生成を完了できませんでした")
            .put("state", "原本は受付台帳に保存済みです。保存先はまだ確定していません。")
            .put("next", "再試行してください。")
        val parsed = requireNotNull(parseIntakeRecord(row().put("review_reason", "llm_compose_failed")
            .put("review_explanation", guide).put("aoidots_chat_id", "chat-9")))
        assertEquals("llm_compose_failed", parsed.guide?.code)
        assertEquals("文章生成を完了できませんでした", parsed.guide?.cause)
        assertTrue(parsed.guide?.state?.contains("保存済み") == true)
        assertTrue(parsed.canRetry)
        assertEquals("chat-9", parsed.aoidotsChatId)

        val client = SyntheticClient()
        val bodies = mutableListOf<JSONObject>()
        client.write = { _, _, body -> bodies.add(requireNotNull(body))
            JSONObject().put("chat_id", "chat-9") }
        assertTrue(client.retryIntake(record, "  見出しを付けて  "))
        assertFalse(retryBody("").has("note"))
        assertEquals("見出しを付けて", retryBody("  見出しを付けて  ").getString("note"))
        assertEquals("chat-9", client.requestIntakeAoidots(record, ""))
        assertEquals(
            listOf("POST $CLIP_INTAKE/$record/retry", "POST $CLIP_INTAKE/$record/aoidots-request"),
            client.log.takeLast(2),
        )
        assertFalse(bodies.last().has("note"))
    }

    @Test fun reviewBoxAsksForTheReviewStatus() = runBlocking {
        val client = SyntheticClient()
        client.read = { path, query ->
            assertEquals(CLIP_INTAKE, path)
            assertEquals("needs_review", query["status"])
            JSONObject().put("records", JSONArray().put(row()))
        }
        assertEquals(listOf(record), client.intakeRecords(true)?.map { it.id })
    }

    @Test fun correctionAndTaskUseTheRecordRoutes() = runBlocking {
        val client = SyntheticClient()
        val bodies = mutableListOf<JSONObject>()
        client.write = { _, _, body -> bodies.add(requireNotNull(body)); JSONObject() }
        assertTrue(client.correctIntake(record, "contract", null, "  更新日メモ  "))
        assertTrue(client.createIntakeTask(record, 1))
        assertEquals(listOf("POST $CLIP_INTAKE/$record/correct", "POST $CLIP_INTAKE/$record/create-task"), client.log)
        assertEquals("contract", bodies[0].getString("target_route"))
        assertFalse(bodies[0].has("sub_kind"))
        assertEquals("更新日メモ", bodies[0].getString("note"))
        assertTrue(bodies[0].getBoolean("learn_hint"))
        assertEquals(1, bodies[1].getInt("index"))
        assertEquals(1, bodies[1].length())
        val person = correctionBody("person", "sample", " ")
        assertFalse(person.has("sub_kind"))
        assertFalse(person.has("note"))
    }

    @Test fun unavailableFeatureIsQuietAndOtherFailuresAreNot() = runBlocking {
        val client = SyntheticClient()
        client.read = { _, _ -> throw RequestError(404) }
        client.write = { _, _, _ -> throw RequestError(404) }
        assertNull(client.intakeRecords(false))
        assertFalse(client.correctIntake(record, "docs", null, ""))
        assertFalse(client.createIntakeTask(record, 0))
        client.read = { _, _ -> throw RequestError(403) }
        assertEquals(403, (runCatching { client.intakeRecords(false) }.exceptionOrNull() as RequestError).status)
    }

    @Test fun contentRoutedOutsideDocsFinishesWithoutAPage() {
        val actor = newId()
        val intake = JSONObject().put("records", JSONArray()
            .put(JSONObject().put("route_kind", "person").put("status", "routed"))
            .put(JSONObject().put("route_kind", "finance_receipt").put("status", "needs_review")))
        val ack = JSONObject().put("job_id", newId()).put("status", "succeeded").put("actor_user_id", actor)
            .put("created_at", "2026-12-23T01:02:00+00:00").put("result", JSONObject().put("intake", intake))
        val receipt = parseReceipt(ack, actor)
        assertNull(receipt.destination)
        assertEquals("振り分け先: 人物・家計（要確認あり）", receipt.detail)
        ack.getJSONObject("result").remove("intake")
        assertThrows(ProtocolError::class.java) { parseReceipt(ack, actor) }
    }
}

package com.aoitalk.mobile.operations

import com.aoitalk.mobile.ProtocolError
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.time.OffsetDateTime
import java.util.TimeZone

class PriorityBatchTest {
    @Test fun previewAndSavedRulesUseJapaneseDeadlinesOnUtcDevices() {
        val before = TimeZone.getDefault()
        try {
            TimeZone.setDefault(TimeZone.getTimeZone("UTC"))
            val target = JSONObject().put("expires_at", "2026-12-31T17:05:00Z")
            val saved = JSONObject().put("expires_at", "2027-01-01T02:05:00+09:00")
                .put("deadline_label", "1/1(金) 02:05 まで")
            assertEquals("1/1(金) 02:05 日本時間 まで", target.priorityDeadline())
            assertEquals(target.priorityDeadline(), saved.priorityDeadline())
            saved.put("until_reset", true).put("deadline_label", "週次リセットまで（1/1(金) 02:05）")
            assertEquals("週次リセットまで（1/1(金) 02:05 日本時間）", saved.priorityDeadline())
            assertEquals("次の枠更新まで（1/1(金) 02:05 日本時間）", target.priorityDeadline(true))
        } finally {
            TimeZone.setDefault(before)
        }
    }

    @Test fun resetPreviewRetainsExistingResetOnlyWhenKeepingTheDeadline() {
        val target = response.getJSONArray("targets").getJSONObject(0).put("existing_id", "first")
        response.getJSONArray("conflicts").getJSONObject(0).put("id", "first").put("until_reset", true)
        val draft = BatchDraft("edit", setOf("first"), rank = "2")
        assertTrue(BatchPreview(draft.request(rules, now)!!, response).untilReset(target))
        assertTrue(BatchPreview(draft.copy(period = "reset").request(rules, now)!!, response).untilReset(target))
        assertFalse(BatchPreview(draft.copy(period = "24").request(rules, now)!!, response).untilReset(target))
    }
    private val now = OffsetDateTime.parse("2026-12-19T03:00:00Z")
    private val rules = listOf(
        JSONObject("""{"id":"first","use":"worker","ledger_id":"a"}"""),
        JSONObject("""{"id":"second","use":"review","ledger_id":"b"}"""),
        JSONObject("""{"id":"other","use":"worker","ledger_id":"b"}"""),
    )
    private val batch = BatchDraft("set", setOf("a", "b"), setOf("worker", "review"))
    private val response = JSONObject("""{
        "applied":false, "preview_token":"sample",
        "targets":[{"use":"worker","ledger_id":"a","expires_at":"2026-12-20T03:00:00Z"}],
        "excluded":[{"use":"review","ledger_id":"a","reason":"最低性能"}],
        "conflicts":[{"id":"other","use":"worker","ledger_id":"b"}]
    }""")

    @Test fun commonRankAndPerUseOverrideApplyToSelectedPairsOnly() {
        val draft = batch.copy(rank = "3", ranks = mapOf(
            PriorityKey("worker", "a") to "2", PriorityKey("review", "c") to "90",
            PriorityKey("coding", "b") to "7"))
        val request = draft.request(rules, now)!!
        assertEquals("set", request.getString("action"))
        assertEquals(2, request.getJSONArray("ledger_ids").length())
        assertEquals(2, request.getJSONArray("uses").length())
        assertEquals(3, request.getInt("rank"))
        val ranks = request.getJSONObject("ranks")
        assertEquals(1, ranks.length())
        assertEquals(2, ranks.getJSONObject("worker").getInt("a"))
        assertFalse(request.has("preview_token"))
        assertFalse(request.has("reason"))
        assertFalse(request.getBoolean("replace_existing"))
        assertEquals("2026-12-20T03:00:00Z", request.getString("expires_at"))
        assertNull(draft.copy(rank = "10001").request(rules, now))
        assertNull(draft.copy(ranks = mapOf(PriorityKey("worker", "a") to "0")).request(rules, now))
        assertNull(draft.copy(uses = emptySet()).request(rules, now))
        assertNull(draft.copy(uses = setOf("desk")).request(rules, now))
    }

    @Test fun allUsesAndDeadlineUseTheSharedPolicy() {
        val draft = batch.copy(all = true, period = "custom", custom = "2026-12-19 16:30", direction = "avoid")
        val request = draft.request(rules, now)!!
        assertEquals(0, request.getJSONArray("uses").length())
        assertTrue(request.getBoolean("all_uses"))
        assertTrue(draft.pairs(rules).none { it.use == "desk" })
        assertTrue(draft.pairs(rules).any { it.use == "aux" })
        assertEquals(priorityUses.size * 2, draft.pairs(rules).size)
        assertEquals("2026-12-19T07:30:00Z", request.getString("expires_at"))
        assertFalse(request.has("rank"))
        assertNull(draft.copy(custom = "2026-12-19 12:00").request(rules, now))
        assertNull(draft.copy(custom = "2027-02-01 10:00").request(rules, now))
        val reset = draft.copy(period = "reset").request(rules, now)!!
        assertTrue(reset.getBoolean("until_reset"))
        assertFalse(reset.has("expires_at"))
    }

    @Test fun editingAndClearingKeepUnselectedIdsAndOtherFieldsOutOfTheRequest() {
        val edit = BatchDraft("edit", setOf("first", "second"))
        assertNull(edit.request(rules, now))
        val update = edit.copy(ranks = mapOf(PriorityKey("worker", "a") to "4",
            PriorityKey("worker", "b") to "7")).request(rules, now)!!
        assertEquals(setOf("action", "rule_ids", "ranks"), update.keys().asSequence().toSet())
        assertEquals(setOf("a"), update.getJSONObject("ranks").getJSONObject("worker").keys().asSequence().toSet())
        val clear = edit.copy(mode = "clear", rank = "1", reason = "ignore").request(rules, now)!!
        assertEquals(setOf("action", "rule_ids"), clear.keys().asSequence().toSet())
        assertEquals(listOf("first", "second"), clear.strings("rule_ids"))
        assertNull(edit.copy(mode = "clear", ids = setOf("stale")).request(rules, now))
    }

    @Test fun previewFreezesRequestAndRejectsInconsistentTargets() {
        val request = batch.request(rules, now)!!
        val result = BatchPreview(request, response)
        assertEquals(1, result.conflicts.size)
        assertEquals("最低性能", result.excluded.single().getString("reason"))
        request.put("rank", 5)
        val apply = result.confirmation()
        assertEquals(1, apply.getInt("rank"))
        assertEquals("sample", apply.getString("preview_token"))
        assertThrows(ProtocolError::class.java) { result.verify(response) }
        result.verify(JSONObject(response.toString()).put("applied", true))
        assertThrows(ProtocolError::class.java) {
            result.verify(JSONObject(response.toString()).put("applied", true).put("targets", JSONArray()))
        }
        val target = response.getJSONArray("targets").getJSONObject(0)
        target.put("existing_id", "other")
        assertThrows(ProtocolError::class.java) { BatchPreview(request, response) }
        target.remove("existing_id")
        target.put("ledger_id", "unknown")
        assertThrows(ProtocolError::class.java) { BatchPreview(request, response) }
        response.put("targets", JSONArray())
        assertThrows(IllegalArgumentException::class.java) { BatchPreview(request, response).confirmation() }
    }
}

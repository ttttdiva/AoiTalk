package com.aoitalk.mobile.finance

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class StatementsTest {
    private fun row() = JSONObject().put("occurred_on", "2026-12-13").put("amount_minor", 105)
        .put("kind", "expense").put("currency", "JPY").put("account_alias", " 家計 ")
    private fun response() = JSONObject().put("batch_ref", "batch").put("confirmation_digest", "a".repeat(64))
        .put("rows", JSONArray().put(JSONObject().put("line_no", 7).put("duplicate_required", true)
            .put("duplicate_confirmed", true).put("row", row())))

    @Test fun onlyIntegerMinorUnitsAndValidDatesAreAccepted() {
        assertEquals("家計", selection(7, row(), false).getJSONObject("row").getString("account_alias"))
        for (value in listOf(-1, 0, "1", 0.01, 9007199254740992L)) {
            assertTrue(runCatching { selection(7, row().put("amount_minor", value), false) }.isFailure)
        }
        assertTrue(runCatching { selection(7, row().put("occurred_on", "2026-02-29"), false) }.isFailure)
    }

    @Test fun previewMustMatchBatchAndLineAndDuplicateDecision() {
        val chosen = listOf(selection(7, row(), true))
        val result = registration("batch", chosen, response(), "same-key")
        assertEquals("same-key", result.getString("idempotency_key"))
        assertEquals("a".repeat(64), result.getString("confirmation_digest"))
        assertTrue(result.getBoolean("owner_confirmed"))
        assertThrows(IllegalArgumentException::class.java) { registration("other", chosen, response(), "x") }
        assertThrows(IllegalArgumentException::class.java) {
            registration("batch", listOf(selection(8, row(), true)), response(), "x")
        }
        assertThrows(IllegalArgumentException::class.java) {
            registration("batch", listOf(selection(7, row(), false)), response(), "x")
        }
    }

    @Test fun linkingAReceiptCannotChangeEffectiveAmount() {
        val preview = JSONObject().put("batch_ref", "batch").put("line_no", 3)
            .put("effective_amount_change", false).put("confirmed_digest", "e".repeat(64))
        val command = receiptCommand("batch", 3, "receipt", preview, "key")
        assertEquals("receipt", command.getString("receipt_candidate_ref"))
        assertTrue(command.getBoolean("owner_confirmed"))
        assertThrows(IllegalArgumentException::class.java) {
            receiptCommand("batch", 3, "receipt", preview.put("effective_amount_change", true), "key")
        }
    }
}

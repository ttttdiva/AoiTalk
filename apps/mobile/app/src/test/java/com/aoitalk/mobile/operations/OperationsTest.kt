package com.aoitalk.mobile.operations

import com.aoitalk.mobile.JsonReply
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.RequestError
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.lang.reflect.Proxy

class OperationsTest {
    private val app = AppRef("app", "テスト", "runner", "p")
    private fun declaration() = JSONObject("""
        {"app_id":"app","target":{"target_key":"preview"},
         "release":{"id":"r","status":"published","version":"1.0"},
         "availability":{"available":true},"actions":[
           {"action_id":"x","label":"処理","execution_target_id":"server","target_key":"preview",
            "input_schema":{},"output_schema":{},"execution":{"kind":"target_command","mode":"finite"},"available":true}
         ],"latest_runs":[],"ui":{"schema_version":1,"root":{"id":"go","kind":"button","action_id":"x"}}}
    """.trimIndent())

    private fun runReceipt(key: String, status: String) = JSONObject()
        .put("id", "run-1").put("action_id", "x").put("release_id", "r").put("app_id", "app")
        .put("status", status).put("process_status", "running").put("readiness_status", "ready")
        .put("mode", "finite").put("project_id", "p").put("idempotency_key", key)

    @Test fun release_and_projection_must_match_the_selected_app() {
        val normal = declaration()
        assertTrue(Declaration(app, normal).permits("x"))
        assertFalse(Declaration(app, normal).permits("undeclared"))
        assertFalse(Declaration(app.copy(permission = "viewer"), normal).permits("x"))
        normal.getJSONArray("actions").getJSONObject(0).put("available", false)
        assertFalse(Declaration(app, normal).permits("x"))
        assertThrows(ProtocolError::class.java) { Declaration(app.copy(id = "other"), normal) }
        val unsupported = declaration()
        unsupported.getJSONObject("ui").put("schema_version", 2)
        assertThrows(ProtocolError::class.java) { Declaration(app, unsupported) }
        val invalid = declaration()
        invalid.getJSONObject("ui").getJSONObject("root").put("command", "disallowed")
        assertThrows(ProtocolError::class.java) { Declaration(app, invalid) }
        assertThrows(ProtocolError::class.java) { app.verifyRun(runReceipt("k", "running").put("project_id", "q")) }
        assertThrows(ProtocolError::class.java) { PendingRun("x", "k", "r").verify(runReceipt("other", "succeeded")) }
    }

    @Test fun field_values_never_expand_into_an_action_command_or_local_file_path() {
        val fields = listOf(JSONObject("""{"name":"document","kind":"file","required":true}"""),
            JSONObject("""{"name":"amount","kind":"number","required":true}"""),
            JSONObject("""{"name":"verbose","kind":"switch"}"""))
        val input = prepareInput(fields, mapOf("amount" to "3", "command" to "ignored"),
            mapOf("verbose" to false), mapOf("document" to "af_123"))
        assertEquals(3L, input.getLong("amount"))
        assertFalse(input.getBoolean("verbose"))
        assertEquals(setOf("file_id"), input.getJSONObject("document").keys().asSequence().toSet())
        assertFalse(input.has("command"))
        assertThrows(ProtocolError::class.java) {
            prepareInput(fields, mapOf("amount" to "3"), emptyMap(), mapOf("document" to "content://private"))
        }
        assertThrows(ProtocolError::class.java) {
            prepareInput(fields, mapOf("amount" to "NaN"), emptyMap(), mapOf("document" to "af_123"))
        }
        assertThrows(ProtocolError::class.java) {
            boundValue(JSONObject().put("value_path", "run.private.token"), JSONObject())
        }
    }

    @Test fun submission_is_fenced_before_send_and_recovered_only_by_exact_key_lookup() = runBlocking {
        var pending: JSONObject? = null
        var sends = 0
        var reads = 0
        var token = ""
        var state = "unknown"
        val project = MutableStateFlow<String?>("p")
        val online = MutableStateFlow(true)
        val client = Proxy.newProxyInstance(MobileClient::class.java.classLoader,
            arrayOf(MobileClient::class.java)) { _, method, arguments ->
            when (method.name) {
                "getOnline" -> online
                "getProjectId" -> project
                "readLocal" -> pending
                "writeLocal" -> { pending = arguments[1] as JSONObject?; Unit }
                "send" -> {
                    sends++
                    token = arguments[5] as String
                    assertTrue(token.isNotBlank())
                    assertTrue(pending.toString().contains(token))
                    assertEquals("POST", arguments[0])
                    assertEquals("/api/apps/app/actions/x/runs", arguments[1])
                    assertEquals(mapOf("project_id" to "p"), arguments[3])
                    assertEquals(setOf("input"), (arguments[2] as JSONObject).keys().asSequence().toSet())
                    throw RequestError(408)
                }
                "get" -> {
                    reads++
                    assertEquals("/api/apps/app/runs", arguments[0])
                    assertEquals(mapOf("project_id" to "p", "idempotency_key" to token), arguments[1])
                    JsonReply(JSONObject().put("runs", JSONArray().put(runReceipt(token, state))))
                }
                else -> error("Unexpected call " + method.name)
            }
        } as MobileClient
        val binding = Declaration(app, declaration())
        val store = RuntimeActions(client, app)
        assertTrue(runCatching { store.submit(binding, "x", JSONObject().put("note", "not-stored")) }.isFailure)
        assertFalse(pending.toString().contains("not-stored"))
        val restored = RuntimeActions(client, app)
        assertEquals(setOf("x"), restored.check(emptyList(), false).second)
        assertEquals(0, reads)
        assertEquals(setOf("x"), restored.check(emptyList(), true).second)
        assertTrue(runCatching { restored.submit(binding, "x", JSONObject()) }.isFailure)
        assertEquals(1, sends)
        state = "succeeded"
        assertTrue(restored.check(emptyList(), true).second.isEmpty())
        assertNull(pending)
        project.value = "another-project"
        assertTrue(runCatching { restored.submit(binding, "x", JSONObject()) }.isFailure)
        assertEquals(1, sends)
    }

    @Test fun non_owner_or_offline_shared_character_responses_are_rejected() {
        val data = JSONObject().put("owner_user_id", "user").put("canonical_owner", "41")
        assertSame(data, ownerPayload(JsonReply(data, sharedOwnerId = "user"), "user", context = true))
        assertThrows(RequestError::class.java) { ownerPayload(JsonReply(data), "user") }
        assertThrows(RequestError::class.java) { ownerPayload(JsonReply(data, sharedOwnerId = "other"), "user") }
        assertThrows(RequestError::class.java) { ownerPayload(JsonReply(data, true, sharedOwnerId = "user"), "user") }
        assertThrows(RequestError::class.java) {
            ownerPayload(JsonReply(data, sharedOwnerId = "other"), "other", context = true)
        }
    }

    @Test fun profile_cas_preserves_the_asset_and_operation_identity() {
        val profile = JSONObject().put("shared_id", "s").put("owner", "41").put("representative_asset", JSONObject().put("asset_id", "a"))
        val request = profilePayload(profile, "s", mapOf("name" to "葵", "management_name" to "共有"),
            "a\nb", "general", "unused", 7, "op")
        assertEquals("op", request.getString("operation_key"))
        assertEquals(7, request.getInt("expected_revision"))
        assertEquals(2, request.getJSONObject("profile").getJSONArray("aliases").length())
        assertTrue(request.getJSONObject("profile").isNull("base_shared_id"))
        assertEquals("a", request.getJSONObject("profile").getJSONObject("representative_asset").getString("asset_id"))
        assertThrows(IllegalArgumentException::class.java) {
            profilePayload(profile, "other", mapOf("name" to "a", "management_name" to "b"), "", "general", null, 7, "op")
        }
    }

    @Test fun embedding_requires_a_persisted_boolean_and_observed_termination() {
        val response = JSONObject().put("settings", JSONObject().put("search", JSONObject().put("embedding_enabled", "true")))
        assertThrows(ProtocolError::class.java) { readEmbedding(response) }
        val saved = JSONObject().put("success", true).put("persisted", true).put("key", EMBEDDING_KEY).put("value", false)
        assertTrue(savedEmbedding(saved, false))
        assertFalse(savedEmbedding(saved.put("value", "false"), false))
        assertFalse(savedEmbedding(saved.put("value", false).put("persisted", false), false))
        assertEquals(Phase.UNKNOWN, runtimePhase(false, JSONObject()))
        val status = JSONObject().put("state", "unloaded").put("active_requests", 1).put("pending_requests", 0)
            .put("queued_requests", 0).put("process_running", true).put("loaded", false)
        val observed = JSONObject().put("status", status)
        assertEquals(Phase.DRAIN, runtimePhase(false, observed))
        status.put("active_requests", 0)
        assertEquals(Phase.UNLOAD, runtimePhase(false, observed))
        status.put("process_running", false)
        assertEquals(Phase.ABSENT, runtimePhase(false, observed))
        status.put("state", "failed")
        assertEquals(Phase.UNKNOWN, runtimePhase(false, observed))
    }

    @Test fun accepted_work_confirmation_and_offline_protection() {
        val payload = Confirmation(deadline = " 2026-12-15 ", materials = " A  B \nA B\nC", personalChecked = true).request()
        assertTrue(payload.getBoolean("identity_confirmed"))
        assertTrue(payload.getBoolean("resume"))
        assertEquals("2026-12-15", payload.getString("delivery_deadline_at"))
        assertEquals(2, payload.getJSONArray("received_materials").length())
        assertThrows(IllegalArgumentException::class.java) { Confirmation(note = "x".repeat(2001)).request() }
        assertThrows(ProtocolError::class.java) {
            readFulfillment("a", JSONObject().put("success", true).put("result", JSONObject().put("opportunity_id", "b")))
        }
    }

    @Test fun schedules_and_event_filters_reject_invalid_requests() {
        assertEquals(2, TriggerFields(mode = "weekly", weekdays = setOf(6, 0)).request().getJSONArray("weekdays").length())
        assertEquals(-1, TriggerFields(mode = "monthly", day = "-1").request().getInt("month_day"))
        assertTrue(runCatching { TriggerFields(mode = "once", at = "2026-12-01T09:30").request() }.isFailure)
        assertTrue(runCatching { TriggerFields(start = "09:00").request() }.isFailure)
        assertTrue(runCatching { TriggerFields(kind = "event", filters = mapOf("unknown" to "value")).request() }.isFailure)
        assertTrue(runCatching { TriggerFields(mode = "interval", minutes = "0").request() }.isFailure)
    }

    @Test fun cleanup_requires_a_fresh_clean_unprotected_branch() {
        val row = JSONObject().put("id", "w").put("branch", "feature").put("state", "awaiting_cleanup")
            .put("primary", false).put("target", false).put("card_owned", false).put("dirty", false)
        assertEquals("/external-work/w/cleanup", repositoryCommand(row, listOf(row)))
        assertEquals("/external-work/w/integrate", repositoryCommand(row.put("state", "awaiting_integration"), listOf(row)))
        assertNull(repositoryCommand(row, listOf(JSONObject().put("target", true).put("branch", "feature"))))
        assertNull(repositoryCommand(row.put("dirty", true), listOf(row)))
        assertNull(repositoryCommand(row.put("dirty", false).put("card_owned", true), listOf(row)))
        assertNull(repositoryCommand(JSONObject().put("id", "old").put("dirty", false).put("state", "awaiting_cleanup"), emptyList()))
    }

    @Test fun missing_or_partial_usage_is_not_presented_as_a_final_count() {
        assertEquals("未計測", measurement(null, "input"))
        val usage = JSONObject().put("input_tokens", 123)
        assertEquals("123以上（未確定）", measurement(usage, "input"))
        assertEquals("123", measurement(usage.put("input_known", true), "input"))
        assertEquals("未計測", measurement(usage, "output"))
    }

    @Test fun funding_class_and_credit_allowance_summary_distinguish_daily_free_and_stopped_credit() {
        val freeModel = JSONObject().put("funding_class", "free_daily").put("cost_tier", "free_daily")
        assertEquals("日次無料枠", fundingClassSummary(freeModel))
        val creditModel = JSONObject()
            .put("funding_class", "granted_credit")
            .put("cost_tier", "prepaid")
            .put("credit_allowance_status", JSONObject().put("open", false).put("reason_label", "確認待ち"))
        assertEquals("月次配布クレジット（停止中）", fundingClassSummary(creditModel))
        val allowance = JSONObject()
            .put("open", false)
            .put("safety_offset_usd", "-1.2")
            .put("effective_cap_usd", "28.870000")
            .put("period_used_usd", "30.070000")
            .put("ledger", JSONObject().put("reserved_usd", "0.250000"))
            .put("limit_usd", "0.000000")
            .put("reason_label", "月次配布クレジット利用枠が無効です")
            .put("plan", JSONObject().put("next_renewal_on", "2026-12-20"))
            .put("external_limit", JSONObject().put("enforce_limit_usd", "29.50").put("read_only", true))
        val (detail, state) = creditAllowanceSummary(allowance)
        assertEquals("停止中", state)
        assertTrue(detail.contains("安全補正 -1.2 USD"))
        assertTrue(detail.contains("当期消費 30.070000 USD"))
        assertTrue(detail.contains("予約 0.250000 USD"))
        assertTrue(detail.contains("次回更新予定 2026-12-20"))
        assertTrue(detail.contains("外部 Enforce Limit 29.50 USD（読取表示のみ）"))
        assertTrue(detail.contains("停止理由: 月次配布クレジット利用枠が無効です"))
    }
}

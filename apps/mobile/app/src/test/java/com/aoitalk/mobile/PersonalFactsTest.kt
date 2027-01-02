package com.aoitalk.mobile

import com.aoitalk.mobile.chat.SyntheticClient
import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.util.UUID

class PersonalFactsTest {
    private val original = PersonalFact("好み", "飲み物", "紅茶", "2026-10-01")
    private val firstId = UUID.randomUUID().toString()

    private fun row(id: String = firstId, version: Int = 1, fact: PersonalFact = original) =
        JSONObject().put("id", id).put("version", version).put("scope_type", "user")
            .put("user_id", "u").put("scope_id", "u").put("memory_type", "fact").put("status", "active")
            .put("source_type", "agent_tool_current_chat").put("updated_at", "2026-10-01T09:00:00")
            .put("dedupe_key", "personal-fact:test")
            .put("structured_data", JSONObject().put("personal_fact", fact.json()))

    private fun page(vararg records: JSONObject) = JSONObject().put("success", true)
        .put("memories", JSONArray(records.toList())).put("has_more", false)

    private fun client(profile: String = "personal", user: String = "u", rows: JSONObject = page(row())) =
        SyntheticClient().apply {
            online.value = true
            read = { path, query ->
                when (path) {
                    "/api/capabilities" -> JSONObject().put("profile", profile).put("user", JSONObject().put("id", user))
                    "/api/memories" -> {
                        assertEquals("user", query["scope"])
                        assertEquals("true", query["personal_facts_only"])
                        assertEquals("100", query["limit"])
                        assertFalse(query.containsKey("scope_id"))
                        rows
                    }
                    else -> error("unexpected route")
                }
            }
        }

    @Test fun rejectsLegacyDataAndCrossAccountRowsBeforeEditing() = runBlocking {
        val legacy = page().apply { remove("has_more") }
        val failure = runCatching { PersonalFacts(client(rows = legacy)).readPersonalFacts(false, 0) }.exceptionOrNull()
        assertTrue(failure is UnsupportedPersonalFacts)
        for (invalid in listOf(legacy, page(row(), row()), page(row(version = 0)),
            page(row().put("scope_type", "project")), page(row().put("scope_id", "other")),
            page(row().put("user_id", "other")), page(row().put("structured_data", JSONObject())),
            page(row().put("status", "superseded")))) {
            val client = client(rows = invalid)
            val api = PersonalFacts(client)
            assertTrue(runCatching { api.readPersonalFacts(false, 0) }.isFailure)
            assertTrue(runCatching { api.savePersonalFact(null, original, "operation") }.isFailure)
            assertEquals(listOf("GET /api/capabilities", "GET /api/memories"), client.log)
        }
    }

    @Test fun rejectsEnterpriseOfflineAndChangedPermission() = runBlocking {
        for (denied in listOf(client(profile = "enterprise"), client(user = "other"))) {
            assertTrue(runCatching { PersonalFacts(denied).readPersonalFacts(false, 0) }.isFailure)
            assertEquals(listOf("GET /api/capabilities"), denied.log)
        }
        val client = client()
        val api = PersonalFacts(client)
        client.online.value = false
        assertTrue(runCatching { api.readPersonalFacts(false, 0) }.isFailure)
        assertTrue(client.log.isEmpty())
        client.online.value = true
        val record = api.readPersonalFacts(false, 0).records.single()
        client.permissionRevision.value++
        assertTrue(runCatching { api.savePersonalFact(record, original.copy(value = "お茶"), "op") }.isFailure)
        assertEquals(2, client.log.size)
    }

    @Test fun creationNeverSuppliesAnOwnerOrLegacyContent() = runBlocking {
        val client = client(rows = page())
        val api = PersonalFacts(client)
        val request = UUID.randomUUID().toString()
        api.readPersonalFacts(false, 0)
        client.write = { method, path, body ->
            assertEquals("POST", method)
            assertEquals("/api/memories", path)
            val command = requireNotNull(body)
            assertEquals(setOf("scope", "memory_type", "structured_data", "idempotency_key", "create_only"),
                command.keys().asSequence().toSet())
            assertEquals("user", command.text("scope"))
            assertEquals("fact", command.text("memory_type"))
            assertEquals(request, command.text("idempotency_key"))
            assertEquals(true, command.get("create_only"))
            assertEquals("紅茶", command.getJSONObject("structured_data").getJSONObject("personal_fact").text("value"))
            JSONObject().put("success", true).put("memory_id", firstId).put("memory", row())
        }
        assertEquals(firstId, api.savePersonalFact(null, original, request).id)
        assertTrue(client.records.isEmpty())
    }

    @Test fun readsHistoryAndUpdatesOnlyTheDisplayedRevision() = runBlocking {
        val current = row()
        val client = client(rows = page(current))
        val api = PersonalFacts(client)
        val before = api.readPersonalFacts(false, 0).records.single()
        val input = original.copy(value = "日本茶")
        client.write = { method, path, payload ->
            assertEquals("PATCH", method)
            assertEquals("/api/memories/$firstId", path)
            assertEquals(setOf("version", "structured_data"), requireNotNull(payload).keys().asSequence().toSet())
            assertEquals(1, payload.positive("version"))
            assertEquals("日本茶", payload.getJSONObject("structured_data").getJSONObject("personal_fact").text("value"))
            throw RequestError(409)
        }
        val error = runCatching { api.savePersonalFact(before, input, "unused") }.exceptionOrNull()
        assertEquals(409, (error as RequestError).status)
        assertEquals("日本茶", input.value)
        assertEquals(1, client.log.count { it.startsWith("PATCH") })
        val next = UUID.randomUUID().toString()
        client.write = { _, _, _ -> JSONObject().put("success", true).put("memory_id", next)
            .put("replaced_id", firstId).put("memory", row(next, 2, input)) }
        assertEquals(2, api.savePersonalFact(before, input, "unused").version)
        current.put("status", "superseded")
        val history = api.readPersonalFacts(true, 0).records.single()
        assertEquals("superseded", history.status)
        assertTrue(runCatching { api.savePersonalFact(history, input, "unused") }.isFailure)
        assertEquals(2, client.log.count { it.startsWith("PATCH") })
    }

    @Test fun manualCorrectionAndForgetAreBoundToTheObservedRow() = runBlocking {
        val corrected = row().put("created_at", "2026-09-29T17:00:00")
            .put("evidence_refs", JSONArray().put(JSONObject().put("type", "manual_update")))
        val base = client(rows = page(corrected))
        var sends = 0
        val client = object : MobileClient by base {
            override suspend fun send(method: String, path: String, body: JSONObject?, query: Map<String, String>,
                                      expectedUpdatedAt: String?, idempotencyKey: String?): JsonReply {
                assertEquals("DELETE", method)
                assertEquals("/api/memories/$firstId", path)
                assertEquals(mapOf("version" to "1"), query)
                sends++
                return JsonReply(JSONObject().put("success", true).put("operation", "forgotten").put("memory_id", firstId))
            }
        }
        val api = PersonalFacts(client)
        val record = api.readPersonalFacts(false, 0).records.single()
        assertEquals("manual_update", record.source)
        assertEquals("2026-09-29T17:00:00", record.recorded)
        assertTrue(runCatching { api.forget(record.copy(version = 2)) }.isFailure)
        api.forget(record)
        assertTrue(runCatching { api.forget(record) }.isFailure)
        assertEquals(1, sends)
    }

    @Test fun validationPreservesDatedObservationsAndUnicode() {
        assertNotNull(original.copy(observed = "2026-02-29").problem())
        assertNotNull(original.copy(observed = "").problem(original))
        assertNotNull(original.copy(observed = "2026-09-30").problem(original))
        assertNotNull(original.copy(value = "x\ny").problem())
        assertNotNull(original.copy(value = "🍵".repeat(501)).problem())
        assertNull(original.copy(value = "🍵".repeat(500)).problem())
        assertFalse(original.copy(observed = "").json().has("observed_on"))
    }
}

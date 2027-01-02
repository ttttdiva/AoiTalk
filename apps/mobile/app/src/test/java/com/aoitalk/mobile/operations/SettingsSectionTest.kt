package com.aoitalk.mobile.operations

import com.aoitalk.mobile.*
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.lang.reflect.Proxy

class SettingsSectionTest {
    @Test fun settingsReadsUseTheExistingGatewayPathAndNoOfflineSnapshot() {
        for (origin in listOf("https://localhost", "https://localhost/at")) {
            val root = serverUrl(origin)
            val path = "/api/settings"
            assertFalse(cacheAllowed(path))
            for (section in listOf("preferences", "models")) {
                assertEquals(origin + path + "?section=" + section,
                    root.resource(path, mapOf("section" to section)).toString())
            }
            assertNull(root.resource(path).query)
        }
    }

    @Test fun reducedPreferencesStillReadTheSwitchWithoutJobInformation() {
        val prefs = JSONObject("""{"settings":{"search":{"embedding_enabled":true}},"schema":{}}""")
        assertTrue(readEmbedding(prefs))
        prefs.getJSONObject("settings").put("job_team", JSONObject().put("state", "legacy"))
        assertTrue(readEmbedding(prefs))
    }

    private class Identity {
        var active = true
        var id = "principal"
        var role = "admin"
        var reset = false
        val writes = mutableListOf<JSONObject>()
        val client = Proxy.newProxyInstance(MobileClient::class.java.classLoader,
            arrayOf(MobileClient::class.java)) { _, method, args ->
            when (method.name) {
                "getRole" -> "admin"
                "getUserId" -> "principal"
                "get" -> {
                    assertEquals("/api/v2/session", args[0])
                    assertEquals(emptyMap<String, String>(), args[1])
                    JsonReply(JSONObject().put("authenticated", active).put("user", JSONObject()
                        .put("id", id).put("role", role).put("password_reset_required", reset)))
                }
                "send" -> {
                    assertEquals("PATCH", args[0])
                    assertEquals("/api/settings", args[1])
                    assertEquals(emptyMap<String, String>(), args[3])
                    writes.add(args[2] as JSONObject)
                    JsonReply(JSONObject().put("success", true))
                }
                else -> error("unexpected operation " + method.name)
            }
        } as MobileClient
    }

    @Test fun modelWritesCarryOnlyTheExistingKeysAndNeverASectionQuery() = runBlocking<Unit> {
        val identity = Identity()
        val settings = JSONObject().put("fixture", true)
        saveModelSettings(identity.client, "model_score_thresholds", settings)
        val write = identity.writes.single()
        assertEquals("agent_jobs.model_score_thresholds", write.getString("key"))
        assertEquals(true, write.getBoolean("persist"))
        assertSame(settings, write.get("value"))
        assertFalse(write.has("section"))
    }

    @Test fun unauthorizedOrRevokedAccountsCannotSaveModelSettings() {
        for (revoke in listOf<Identity.() -> Unit>(
            { active = false }, { id = "another" }, { role = "user" }, { reset = true },
        )) {
            val identity = Identity().apply(revoke)
            val denial = assertThrows(RequestError::class.java) {
                runBlocking { saveModelSettings(identity.client, "model_score_thresholds", JSONObject()) }
            }
            assertTrue(denial.status in setOf(401, 403))
            assertTrue(identity.writes.isEmpty())
        }
    }
}

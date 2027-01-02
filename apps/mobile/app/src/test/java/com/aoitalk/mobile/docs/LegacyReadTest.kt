package com.aoitalk.mobile.docs

import com.aoitalk.mobile.JsonReply
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.RequestError
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.lang.reflect.Proxy
import java.util.UUID

class LegacyReadTest {
    private val owner = UUID.randomUUID().toString()
    private val library = UUID.randomUUID().toString()
    private val project = UUID.randomUUID().toString()
    private val node = UUID.randomUUID().toString()
    private val scope = "$library|project:$project"

    private fun edit() = JSONObject().put("auth_scope", "auth:$owner").put("docs_scope_key", scope)
        .put("op_id", "operation-1").put("action", "update").put("entity_id", node)
        .put("table_name", "knowledge_nodes").put("blocked_reason", JSONObject.NULL)
        .put("payload", JSONObject().put("title", "must not be copied").toString())

    private fun membership() = JSONObject().put("auth_scope", "auth:$owner").put("scope_id", library)
        .put("scope_key", scope).put("project_id", project).put("state", "active")
        .put("table_name", "knowledge_nodes").put("entity_key", node)
        .put("access", "write").put("read_only", 0)

    private fun visible() = JSONObject().put("id", node).put("docs_library_id", library)
        .put("project_id", project).put("permission", "write")

    @Test fun quarantinedOrUnknownEditsNeverCreateAnArchiveReference() {
        assertNull(legacyTarget(edit().put("blocked_reason", "docs_scope_revoked"), owner))
        assertNull(legacyTarget(edit().put("blocked_reason", "docs_scope_downgraded"), owner))
        assertNull(legacyTarget(edit().put("last_error", "quarantine:scope_revoked"), owner))
        assertNull(legacyTarget(edit().apply { remove("blocked_reason") }, owner))
        assertNull(legacyTarget(edit().put("auth_scope", "auth:other"), owner))
        assertNull(legacyTarget(edit().put("docs_scope_key", JSONObject.NULL), owner))
        assertNull(legacyTarget(edit().put("docs_scope_key", "personal|project:"), owner))
        assertNull(legacyTarget(edit().put("table_name", "knowledge_edges"), owner))
        assertNull(legacyTarget(edit().put("table_name", "tasks"), owner))
        val target = requireNotNull(legacyTarget(edit(), owner))
        assertEquals(node, target.target)
        assertFalse(target.toString().contains("must not be copied"))
    }

    @Test fun authorizedMembershipIsRequiredInTheExactWritableScope() {
        val target = requireNotNull(legacyTarget(edit(), owner))
        assertTrue(target.membershipMatches(membership(), owner))
        assertFalse(target.membershipMatches(membership().put("state", "blocked"), owner))
        assertFalse(target.membershipMatches(membership().put("read_only", 1), owner))
        assertFalse(target.membershipMatches(membership().put("access", "read"), owner))
        assertFalse(target.membershipMatches(membership().put("scope_id", "other"), owner))
        assertFalse(target.membershipMatches(membership().put("project_id", JSONObject.NULL), owner))
        assertFalse(target.membershipMatches(membership().put("entity_key", "other"), owner))
        assertFalse(target.membershipMatches(membership(), "other"))
    }

    @Test fun creationIsAnchoredToItsExistingParent() {
        val create = edit().put("action", "create")
        assertNull(legacyTarget(create, owner))
        val parent = UUID.randomUUID().toString()
        val target = requireNotNull(legacyTarget(create.put("parent_id", parent), owner))
        assertEquals(parent, target.target)
        assertFalse(target.liveNodeMatches(visible()))
        assertTrue(target.liveNodeMatches(visible().put("id", parent)))
    }

    @Test fun oldAuthorityNeverReplacesTheCurrentAcl() {
        val target = requireNotNull(legacyTarget(edit(), owner))
        assertTrue(target.liveNodeMatches(visible()))
        assertFalse(target.liveNodeMatches(visible().put("permission", "read")))
        assertFalse(target.liveNodeMatches(visible().put("archived_at", "yesterday")))
        assertFalse(target.liveNodeMatches(visible().put("id", "elsewhere")))
        assertFalse(target.liveNodeMatches(visible().put("project_id", "elsewhere")))
        assertFalse(target.liveNodeMatches(visible().put("docs_library_id", "elsewhere")))
        assertFalse(target.liveNodeMatches(visible().apply { remove("project_id") }))
    }

    @Test fun permissionCheckDoesNotUseHttpCacheAndRepeatsOnEveryOpen() {
        val target = requireNotNull(legacyTarget(edit(), owner))
        var calls = 0
        val client = Proxy.newProxyInstance(javaClass.classLoader, arrayOf(MobileClient::class.java)) { _, method, args ->
            when (method.name) {
                "getOnline" -> MutableStateFlow(true)
                "get" -> {
                    calls++
                    assertEquals("/api/docs/browse", args[0])
                    assertEquals(false, args[2])
                    assertEquals(node, (args[1] as Map<*, *>)["parent_id"])
                    val row = visible().put("permission", if (calls == 1) "write" else "read")
                    JsonReply(JSONObject().put("parent", row))
                }
                else -> error("Unexpected operation " + method.name)
            }
        } as MobileClient
        runBlocking { client.authorizeEdit(target) }
        val error = assertThrows(RequestError::class.java) { runBlocking { client.authorizeEdit(target) } }
        assertEquals(403, error.status)
        assertEquals(2, calls)
    }

    @Test fun displaySettingsUseTheExactActorAndStrictBooleanStrings() {
        val key = intentStorageKey("https://qa.invalid/at", owner)
        assertNotEquals(key, intentStorageKey("https://qa.invalid/at", "other"))
        assertNotEquals(key, intentStorageKey("https://other.invalid/at", owner))
        assertTrue(intentStorageKey("a", "😃").endsWith("00005b00002200006100002200002c00002201f60300002200005d"))
        val defaults = previousAppearance("1", null, "TRUE")
        assertFalse(defaults.getBoolean("avatar"))
        assertTrue(defaults.getBoolean("wave"))
        assertFalse(defaults.getBoolean("intent"))
        val saved = previousAppearance("true", "false", "true")
        assertTrue(saved.getBoolean("avatar"))
        assertFalse(saved.getBoolean("wave"))
        assertTrue(saved.getBoolean("intent"))
    }
}

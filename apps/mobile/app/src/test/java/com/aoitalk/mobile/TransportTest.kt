package com.aoitalk.mobile

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.net.URLEncoder
import java.util.Base64

class TransportTest {
    private fun denied(operation: () -> Any?) = assertTrue(runCatching(operation).isFailure)

    @Test fun gatewayOriginAndPathArePartOfIdentity() {
        assertEquals(SERVICE, serverUrl("$SERVICE/").originName())
        val server = serverUrl(SERVICE)
        assertEquals("$SERVICE/api/docs/nodes/%E8%91%B5?q=%E5%A4%8F", server.resource(
            "/api/docs/nodes/" + segment("葵"), mapOf("q" to "夏")).toString())
        listOf("https://az-vnetspace.com/", "https://user@az-vnetspace.com/at",
            "https://az-vnetspace.com:1234/at", "https://az-vnetspace.com/at/../at",
            "https://az-vnetspace.com/at?code=value").forEach { denied { serverUrl(it) } }
        listOf("https://example.com/api/docs", "/api/../outside", "/api/%2e%2e/outside",
            "/api/evil%2foutside", "/api/docs?secret=true", "/api//admin", "/ws#query").forEach {
            denied { server.resource(it) }
        }
        denied { server.resource("/ws", mapOf("access_token" to "test")) }
        denied { segment("..") }
        denied { segment("user/other") }
    }

    @Test fun customSchemeOpensOnlyReadRoutes() {
        val id = "4d434c7a-e495-4823-b412-7e19c6c874a4"
        assertEquals("chat/$id", deepRoute("aoitalk://chat/$id"))
        assertEquals("docs/$id", deepRoute("aoitalk:///docs/$id"))
        assertEquals("memory", deepRoute("aoitalk://settings/memory"))
        assertEquals("automations", deepRoute("aoitalk://operations/automations"))
        for (input in listOf("aoitalk://settings?token=x", "aoitalk://tasks/a/delete", "aoitalk://host/../chat",
            "aoitalk://chat/$id#code=x", "aoitalk://.gateway/mobile/callback/aoitalk", "https://example.org/chat")) {
            assertNull(deepRoute(input))
        }
    }

    @Test fun callbackRequiresOneNonEmptyFragmentCodeAndBoundState() {
        val issuer = URLEncoder.encode(PORTAL, "UTF-8")
        val valid = "$CALLBACK#state=test&code=example1&iss=$issuer"
        assertEquals("example1", callbackCode(valid, "test"))
        denied { callbackCode(valid, "previous") }
        denied { callbackCode(valid.replace('#', '?'), "test") }
        denied { callbackCode(valid.replace("code=example1", "code="), "test") }
        denied { callbackCode(valid.replace(issuer, "other"), "test") }
        denied { callbackCode("$valid&state=test", "test") }
        denied { callbackCode("$valid&access_token=invalid", "test") }
        denied { callbackCode(valid.replace(CALLBACK, "aoitalk://callback"), "test") }
    }

    @Test fun gatewayGrantMustNotRouteToAnotherOrigin() {
        val base = JSONObject().put("service_id", "at").put("device_id", "test")
            .put("token_type", "Bearer").put("access_token", "access").put("refresh_token", "refresh")
            .put("expires_in", 60).put("refresh_expires_at", 400).put("grant_expires_at", 500)
            .put("api_base_url", SERVICE)
        assertEquals(160L, verifyGrant(base, 100).getLong("expires"))
        denied { verifyGrant(base, 400) }
        denied { verifyGrant(JSONObject(base.toString()).put("service_id", "other"), 100) }
        denied { verifyGrant(JSONObject(base.toString()).put("api_base_url", "$PORTAL/elsewhere"), 100) }
        denied { verifyGrant(JSONObject(base.toString()).put("grant_expires_at", 300), 100) }
        denied { verifyGrant(JSONObject(base.toString()).put("token_type", "Other"), 100) }
    }

    @Test fun deniedSocketIsNotAnIntermittentNetworkFailure() {
        assertEquals(403, socketDenial(1008)?.status)
        assertEquals(403, socketDenial(4403)?.status)
        assertEquals(401, socketDenial(4401)?.status)
        assertNull(socketDenial(1000))
    }

    @Test fun permissionsAndWorkChatsAreNeverRestoredAsHealthyOfflineSnapshots() {
        listOf("/api/aoidots/chats", "/api/aoidots/chats/123", "/api/automations", "/api/settings",
            "/api/runtime/embedding", "/api/docs/supertag-apps", "/api/aoidots/context-settings",
            "/api/agents", "/api/docs/nodes/id/contact-media", "/api/personal-finance/entries",
            "/api/apps/id/runs/id/logs").forEach { assertFalse(it, cacheAllowed(it)) }
        listOf("/api/tasks", "/api/projects", "/api/docs/browse", "/api/aoidots/thread").forEach {
            assertTrue(it, cacheAllowed(it))
        }
    }

    @Test fun upgradeNeedsAnInPlaceReleaseAndTheReleaseSigner() {
        fun allowed(pkg: String = "com.aoitalk.mobile", debug: Boolean = false,
                    signer: String = "release", install: Long = 1) =
            acceptsUpgrade(pkg, debug, signer, "release", install, 2)
        assertTrue(allowed())
        assertFalse(allowed(debug = true))
        assertFalse(allowed(pkg = "com.aoitalk.mobile.workspace"))
        assertFalse(allowed(signer = "other"))
        assertFalse(allowed(install = 2L))
    }

    @Test fun migrationRejectsExpiredResetOrForeignOwners() {
        val account = Account(serverUrl(SERVICE), "e".repeat(64), "alpha", "one", "user", 0)
        val claims = JSONObject().put("type", "access").put("user_id", "alpha").put("role", "user")
            .put("username", "one").put("session_version", 5).put("password_reset_required", false)
            .put("exp", 200).put("iat", 70)
        assertEquals(5L, validatedClaims(claims, account, 100))
        denied { validatedClaims(claims, account, 201) }
        denied { validatedClaims(JSONObject(claims.toString()).put("user_id", "beta"), account, 100) }
        denied { validatedClaims(JSONObject(claims.toString()).put("role", "admin"), account, 100) }
        denied { validatedClaims(JSONObject(claims.toString()).put("password_reset_required", true), account, 100) }
        denied { validatedClaims(JSONObject(claims.toString()).put("session_version", 0), account, 100) }
    }

    @Test fun oldPendingInputRequiresItsOriginalActorOriginAndAuthorizedSession() {
        val actor = Account(serverUrl(SERVICE), "a".repeat(64), "alpha", "one", "user", 2)
        val metadata = JSONObject().put("dispatch_auth_scope", "auth:alpha")
            .put("dispatch_server_fingerprint", SERVICE).put("local_only", true).put("pending", true)
        assertTrue(eligiblePending(metadata, actor))
        listOf("dispatch_auth_scope", "dispatch_server_fingerprint", "local_only", "pending").forEach {
            assertFalse(eligiblePending(JSONObject(metadata.toString()).apply { remove(it) }, actor))
        }
        assertFalse(eligiblePending(metadata.put("delivery_route", "direct"), actor))
        val session = JSONObject().put("id", "c").put("user_id", "alpha").put("project_id", "p")
        assertTrue(pendingOwnerMatches(session, "alpha", "c", "p"))
        assertFalse(pendingOwnerMatches(session, "alpha", "c", "different"))
        assertFalse(pendingOwnerMatches(session, "beta", "c", "p"))
        assertFalse(pendingOwnerMatches(session, "alpha", "d", "p"))
        assertFalse(pendingOwnerMatches(session.put("deleted_at", "now"), "alpha", "c", "p"))
    }

    @Test fun legacyDraftKeyBindsBothServerAndUser() {
        val key = "aoitalk_chat_composer_draft_v1:" +
            URLEncoder.encode(JSONArray().put(SERVICE).put("alice").put("thread").toString(), "UTF-8")
        assertEquals("thread", conversationFromDraftKey(key, SERVICE, "alice"))
        assertNull(conversationFromDraftKey(key, "https://another.example.org", "alice"))
        assertNull(conversationFromDraftKey(key, SERVICE, "bob"))
    }

    @Test fun legacyMetadataNeedsMatchingAccountPinAndServer() {
        val pub = ByteArray(32) { it.toByte() }
        val pin = sha256(pub)
        val actor = JSONObject().put("user_id", "alpha").put("serverFingerprint", SERVICE)
        val record = JSONObject().put("serverId", pin).put("publicKey", Base64.getUrlEncoder()
            .withoutPadding().encodeToString(pub)).put("fingerprints", JSONArray().put(SERVICE))
        val state = JSONObject().put("version", 1).put("pins", JSONArray().put(record))
        assertEquals(pin, previousPin(state.toString(), SERVICE))
        assertNull(previousPin(state.toString(), "https://example.com"))
        assertTrue(sameLegacyOwner(SERVICE, "alpha", pin, actor, pin))
        assertFalse(sameLegacyOwner(PORTAL, "alpha", pin, actor, pin))
        assertFalse(sameLegacyOwner(SERVICE, "other", pin, actor, pin))
        assertFalse(sameLegacyOwner(SERVICE, "alpha", pin, actor, null))
        record.put("serverId", "wrong")
        denied { previousPin(state.toString(), SERVICE) }
        val user = Account(serverUrl(SERVICE), pin, "alpha", "one", "user", 1)
        assertNotEquals(user.scope, Account(serverUrl(SERVICE), pin, "other", "one", "user", 1).scope)
        assertNotEquals(user.scope, Account(serverUrl("https://example.net"), pin, "alpha", "one", "user", 1).scope)
        assertEquals(user.scope, Account.from(user.json()).scope)
    }
}

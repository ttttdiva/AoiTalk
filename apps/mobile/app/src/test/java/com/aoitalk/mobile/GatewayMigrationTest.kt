package com.aoitalk.mobile

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.net.URLEncoder

class GatewayMigrationTest {
    private val now = 1_800_000_000L
    private val binding get() = JSONObject()
        .put("portalOrigin", PORTAL).put("serviceOrigin", PORTAL).put("servicePath", SERVICE)
        .put("expectedApiBasePrefix", "/at").put("clientId", CLIENT_ID).put("serviceId", "at")
        .put("redirectUri", CALLBACK).put("issuer", PORTAL)
    private val refresh = "r".repeat(43)
    private val access = "a".repeat(43)
    private val operation = "_".repeat(32)
    private fun record() = JSONObject().put("binding", binding)
    private fun grant(until: Long) = record()
        .put("serviceId", "at").put("apiBaseUrl", SERVICE).put("deviceId", "device")
        .put("tokenType", "Bearer").put("refreshToken", refresh).put("accessToken", access)
        .put("expiresAtMs", until * 1000).put("refreshExpiresAtMs", (now + 86400) * 1000)
        .put("grantExpiresAtMs", (now + 172800) * 1000)
    private fun state(until: Long = now + 300) = record().put("version", 1)
        .put("credential", grant(until)).put("pending", JSONObject.NULL)
        .put("revocation", JSONObject.NULL).put("lastExchange", JSONObject.NULL)
    private fun renewal() = record().put("kind", "refresh").put("refreshToken", refresh)
        .put("refreshRequestId", operation).put("request_id", operation).put("createdAt", (now - 20) * 1000)
    private fun exchange(): JSONObject {
        val secret = "v".repeat(128)
        return record().put("kind", "exchange").put("codeVerifier", secret)
            .put("state", "s".repeat(43)).put("codeChallenge", gatewayChallenge(secret))
            .put("exchangeRequestId", operation).put("request_id", operation)
            .put("exchangeCode", JSONObject.NULL).put("code", JSONObject.NULL)
            .put("createdAt", (now - 5) * 1000).put("expiresAt", (now + 595) * 1000)
            .put("clientId", CLIENT_ID).put("redirectUri", CALLBACK)
    }
    private fun revoke(token: String = "old-revoking") = record().put("requestId", "revoke-id")
        .put("request_id", "revoke-id").put("refreshToken", token).put("createdAt", now * 1000)
    private fun denied(state: JSONObject) {
        assertTrue(runCatching { previousGateway(state, now) }.isFailure)
    }

    @Test fun expiredAccessDoesNotRemoveTheIndependentRefreshOrGiveItMoreTime() {
        for (expiry in listOf(now - 3600, now)) {
            val original = state(expiry)
            val before = original.toString()
            val recovered = requireNotNull(previousGateway(original, now).grant)
            assertFalse(recovered.has("access"))
            assertEquals(expiry, recovered.getLong("expires"))
            assertEquals(refresh, recovered.text("refresh"))
            assertEquals(now + 86400, recovered.getLong("renewBy"))
            assertEquals(before, original.toString())
        }
        assertEquals(access, previousGateway(state(), now).grant?.text("access"))
        val expired = state().put("credential", grant(now - 3600).put("refreshExpiresAtMs", now * 1000))
        assertNull(previousGateway(expired, now).grant)
        denied(state(now + 86401))
        denied(state().put("credential", grant(now).put("grantExpiresAtMs", now * 1000)))
        denied(state().put("credential", grant(now).put("expiresAtMs", "123456")))
    }

    @Test fun allIssuerAndClientFieldsMustMatchAtEveryStorageBoundary() {
        for (key in binding.keys()) {
            for (target in listOf("", "credential", "pending", "revocation")) {
                val original = state().put("pending", renewal()).put("revocation", revoke())
                val item = if (target.isEmpty()) original else original.getJSONObject(target)
                item.getJSONObject("binding").put(key, "different")
                denied(original)
            }
        }
        denied(state().put("version", 2))
        for (key in listOf("apiBaseUrl", "serviceId", "tokenType")) {
            denied(state().put("credential", grant(now + 300).put(key, "different")))
        }
    }

    @Test fun aLostRefreshReplyKeepsItsRequestIdentifierAcrossAnUpgrade() {
        for (absent in listOf(null, "refreshRequestId", "request_id")) {
            val pending = renewal().apply { if (absent != null) remove(absent) }
            val result = previousGateway(state(now - 300).put("pending", pending), now)
            assertEquals(operation, result.grant?.text("request"))
            assertNull(result.exchange)
        }
        denied(state().put("pending", renewal().put("refreshToken", "mismatch")))
        denied(state().put("pending", renewal().put("request_id", "other-request")))
        denied(state().put("pending", renewal().put("refreshRequestId", "bad id").put("request_id", "bad id")))
    }

    @Test fun aPreviousRevokeDoesNotReplaceTheCurrentGrantOrPendingExchange() {
        val current = state().put("pending", exchange()).put("revocation", revoke())
        val result = previousGateway(current, now)
        assertEquals(refresh, result.grant?.text("refresh"))
        assertEquals("old-revoking", result.revocation?.text("refresh_token"))
        assertEquals("revoke-id", result.revocation?.text("request_id"))
        assertEquals(operation, result.exchange?.text("request"))
        assertFalse(requireNotNull(result.exchange).has("code"))
        assertNull(previousGateway(state().put("revocation", revoke(refresh)), now).grant)
        val signedOut = state().put("credential", JSONObject.NULL).put("revocation", revoke())
            .put("lastExchange", record().put("code", "not-an-operation"))
        val onlyRevoke = previousGateway(signedOut, now)
        assertNull(onlyRevoke.grant)
        assertNull(onlyRevoke.exchange)
        assertNotNull(onlyRevoke.revocation)
    }

    @Test fun onlyALiveVerifiedExchangeCanBeOfferedForExplicitRetry() {
        val saved = exchange().put("code", "saved-code").put("exchangeCode", "saved-code")
        val result = previousGateway(state().put("pending", saved), now)
        assertEquals("saved-code", result.exchange?.text("code"))
        assertEquals(now + 595, result.exchange?.getLong("deadline"))
        assertEquals("v".repeat(128), result.exchange?.text("verifier"))
        assertNull(previousGateway(state().put("pending", exchange().put("expiresAt", now * 1000)), now).exchange)
        denied(state().put("pending", exchange().put("expiresAt", (now + 596) * 1000)))
        denied(state().put("pending", exchange().put("codeChallenge", "different")))
        denied(state().put("pending", exchange().put("clientId", "another")))
        denied(state().put("pending", saved.put("exchangeCode", "another-code")))
    }

    @Test fun signedOutOrSupersededOwnersCanOnlyCarryTheRevocationReceipt() {
        val other = state().put("pending", exchange()).put("revocation", revoke())
        val result = previousGateway(other, now, restoreSession = false)
        assertNull(result.grant)
        assertNull(result.exchange)
        assertEquals("revoke-id", result.revocation?.text("request_id"))
        other.getJSONObject("revocation").getJSONObject("binding").put("serviceId", "other")
        assertTrue(runCatching { previousGateway(other, now, false) }.isFailure)
    }

    @Test fun cancelMustMatchPendingStateIssuerAndExactFragmentShape() {
        val issuer = URLEncoder.encode(PORTAL, "UTF-8")
        val cancel = "$CALLBACK#error=access_denied&state=my-auth&iss=$issuer"
        assertNull(callbackCode(cancel, "my-auth"))
        for (invalid in listOf(cancel.replace("my-auth", "other"), cancel.replace(issuer, "other"),
            cancel.replace("access_denied", "other"), cancel.replace('#', '?'), "$cancel&code=test-code",
            cancel.replace("error=access_denied", "code=bad%20code"), cancel.replace("error", "state"))) {
            assertTrue(runCatching { callbackCode(invalid, "my-auth") }.isFailure)
        }
    }

    @Test fun retryWindowIncludesTimeForTheRequestAndCannotBeRestartedByAClockRollback() {
        val active = previousGateway(state().put("pending", renewal()), now).grant!!
        assertTrue(active.canReplayAt(now + 249))
        assertFalse(active.canReplayAt(now + 250))
        assertFalse(active.canReplayAt(now - 21))
        assertFalse(JSONObject().put("request", operation).canReplayAt(now))
        val previous = exchange().put("exchangeCode", "sample-code")
        val exchange = previousGateway(state().put("pending", previous), now).exchange!!
        assertTrue(exchange.canReplayAt(now))
        assertFalse(exchange.canReplayAt(now + 265))
    }
}

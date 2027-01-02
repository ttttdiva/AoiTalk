package com.aoitalk.mobile

import android.content.ContextWrapper
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.Protocol
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.io.IOException
import java.net.URLEncoder
import java.util.UUID

/** The fake network never follows a request. Each case gets a private, disposable encrypted DB. */
@RunWith(AndroidJUnit4::class)
class GatewayStateDeviceTest {
    private var clock = 1_800_000_000L
    private val target = "$SERVICE/api/health".toHttpUrl()
    private val issuer = URLEncoder.encode(PORTAL, "UTF-8")
    private val binding get() = JSONObject()
        .put("portalOrigin", PORTAL).put("serviceOrigin", PORTAL).put("servicePath", SERVICE)
        .put("expectedApiBasePrefix", "/at").put("clientId", CLIENT_ID).put("serviceId", "at")
        .put("redirectUri", CALLBACK).put("issuer", PORTAL)
    private val state get() = JSONObject().put("version", 1).put("binding", binding)
        .put("credential", JSONObject().put("binding", binding).put("deviceId", "synthetic")
            .put("apiBaseUrl", SERVICE).put("serviceId", "at").put("tokenType", "Bearer")
            .put("accessToken", "old-access").put("refreshToken", "old-refresh")
            .put("expiresAtMs", (clock - 600) * 1000).put("refreshExpiresAtMs", (clock + 8000) * 1000)
            .put("grantExpiresAtMs", (clock + 9000) * 1000))
    private val response get() = JSONObject().put("token_type", "Bearer").put("device_id", "synthetic")
        .put("api_base_url", SERVICE).put("service_id", "at")
        .put("access_token", "new-access").put("refresh_token", "new-refresh")
        .put("expires_in", 600).put("refresh_expires_at", clock + 8000).put("grant_expires_at", clock + 9000)

    private fun fixture(
        network: (String, JSONObject) -> Pair<Int, JSONObject>,
        verify: (() -> Portal) -> Unit,
    ) {
        val app = InstrumentationRegistry.getInstrumentation().targetContext
        check(app.packageName == "com.aoitalk.mobile.workspace")
        val root = File(app.cacheDir.canonicalFile, "gateway-test-" + UUID.randomUUID())
        check(root.mkdir())
        val context = object : ContextWrapper(app) {
            override fun getDatabasePath(name: String): File = File(root, "test.db")
        }
        val client = secureClient().newBuilder().addInterceptor { chain ->
            val request = chain.request()
            assertEquals("POST", request.method)
            assertTrue(request.url.toString() in setOf("$PORTAL/.gateway/mobile/token", "$PORTAL/.gateway/mobile/revoke"))
            assertNull(request.header("Authorization"))
            assertNull(request.header(GATEWAY_HEADER))
            val bytes = Buffer().also { requireNotNull(request.body).writeTo(it) }
            val data = JSONObject(bytes.readUtf8())
            assertEquals(CLIENT_ID, data.text("client_id"))
            val (code, json) = network(request.url.encodedPath, data)
            Response.Builder().request(request).code(code).protocol(Protocol.HTTP_1_1)
                .message("fixture").body(json.toString().toResponseBody(jsonMedia)).build()
        }.build()
        try {
            MemoryStore(context).use { store ->
                check(File(store.writableDatabase.path).canonicalFile.parentFile == root)
                verify { Portal(store, client) { clock } }
            }
        } finally {
            client.connectionPool.evictAll()
            client.dispatcher.executorService.shutdown()
            check(root.deleteRecursively())
        }
    }

    @Test fun lostRefreshUsesOnePriorRequestAndRevokeCannotResurrectOrEraseAnotherGrant() {
        val calls = mutableListOf<String>()
        val previous = state.put("pending", JSONObject().put("binding", binding)
            .put("kind", "refresh").put("request_id", "same-refresh-id").put("refreshToken", "old-refresh")
            .put("createdAt", (clock - 10) * 1000))
            .put("revocation", JSONObject().put("binding", binding).put("refreshToken", "other-grant")
                .put("request_id", "old-revoke-id").put("createdAt", (clock - 10) * 1000))
        fixture({ path, data ->
            calls += data.text("request_id")
            if (path.endsWith("/revoke")) {
                if (calls.size == 3) {
                    assertEquals("other-grant", data.text("refresh_token"))
                    assertEquals("old-revoke-id", calls.last())
                } else assertEquals("new-refresh", data.text("refresh_token"))
                200 to JSONObject().put("revoked", true)
            } else {
                assertEquals("refresh_token", data.text("grant_type"))
                assertEquals("old-refresh", data.text("refresh_token"))
                assertEquals("same-refresh-id", calls.last())
                if (calls.size == 1) throw IOException("synthetic lost reply")
                200 to response
            }
        }) { open ->
            val first = open()
            first.importVerifiedGrant(true) { previous.toString() }
            assertThrows(IOException::class.java) { first.authorization(target) }
            val restored = open()
            assertEquals("Bearer new-access", restored.authorization(target))
            restored.revoke()
            assertTrue(restored.status().connected)
            assertEquals("Bearer new-access", restored.authorization(target))
            restored.revoke()
            val reopened = open()
            reopened.importVerifiedGrant(true) { error("must not read the original after revocation") }
            assertFalse(reopened.status().connected)
            assertThrows(GatewayError::class.java) { reopened.authorization(target) }
            assertEquals(4, calls.size)
        }
    }

    @Test fun browserReturnPersistsOnlyValidatedStateAndRetriesTheSameExchange() {
        val bodies = mutableListOf<String>()
        fixture({ _, data ->
            assertEquals("authorization_code", data.text("grant_type"))
            assertEquals(CALLBACK, data.text("redirect_uri"))
            bodies += data.toString()
            if (bodies.size == 1) throw IOException("synthetic lost reply")
            200 to response
        }) { open ->
            val first = open()
            val start = first.authorize()
            val state = start.getQueryParameter("state")
            val cancel = "$CALLBACK#error=access_denied&state=$state&iss=$issuer"
            assertThrows(GatewayError::class.java) { first.exchange() }
            assertThrows(GatewayError::class.java) { first.exchange(cancel.replace("state=", "state=wrong")) }
            assertEquals(GatewayStep.Browser, first.status().step)
            assertThrows(GatewayError::class.java) { first.exchange(cancel) }
            assertEquals(GatewayStep.None, first.status().step)
            val callback = "$CALLBACK#code=synthetic-code&iss=$issuer&state=" + first.authorize().getQueryParameter("state")
            assertThrows(IOException::class.java) { open().exchange(callback) }
            val restored = open()
            assertEquals(GatewayStep.Exchange, restored.status().step)
            assertThrows(GatewayError::class.java) { restored.authorization(target) }
            assertThrows(GatewayError::class.java) { restored.authorize() }
            restored.exchange()
            assertEquals(2, bodies.size)
            assertEquals(bodies.first(), bodies.last())
            assertEquals("Bearer new-access", restored.authorization(target))
            assertThrows(GatewayError::class.java) { restored.exchange(callback) }
            assertEquals(2, bodies.size)
        }
    }

    @Test fun definitiveFailureRetiresOnlyTheAttemptedRecord() {
        var count = 0
        fixture({ _, _ ->
            count++
            400 to JSONObject().put("error", "invalid_grant")
        }) { open ->
            val portal = open()
            val live = state.apply { getJSONObject("credential").put("expiresAtMs", (clock + 120) * 1000) }
            portal.importVerifiedGrant(true) { live.toString() }
            val auth = portal.authorize().getQueryParameter("state")
            assertThrows(GatewayError::class.java) {
                portal.exchange("$CALLBACK#state=$auth&iss=$issuer&code=expired-code")
            }
            assertEquals(GatewayStep.None, portal.status().step)
            assertEquals("Bearer old-access", portal.authorization(target))
            clock += 180
            assertThrows(GatewayError::class.java) { portal.authorization(target) }
            assertFalse(open().status().connected)
            open().importVerifiedGrant(true) { error("a definitively rejected credential must stay retired") }
            assertEquals(2, count)
        }
    }

    @Test fun anUnknownRefreshResultRecoversWithOneFreshAttemptAfterTheReceiptExpires() {
        val requestIds = mutableListOf<String>()
        fixture({ _, data ->
            requestIds += data.text("request_id")
            if (requestIds.size == 1) throw IOException("no reply")
            200 to response
        }) { open ->
            val portal = open()
            portal.importVerifiedGrant(true) { state.toString() }
            assertThrows(IOException::class.java) { portal.authorization(target) }
            // The app was updated/killed mid-renewal and the user returns
            // after the replay receipt expired. Refusing here was a
            // permanent logout; one recovery attempt with a fresh request
            // id renews when the refresh token was never consumed.
            clock += 300
            val later = open()
            assertTrue(later.status().connected)
            assertFalse(later.status().reauthorize)
            assertEquals("Bearer " + "new-access", later.authorization(target))
            assertEquals(2, requestIds.size)
            assertNotEquals(requestIds.first(), requestIds.last())
        }
    }

    @Test fun aConsumedRefreshTokenStillEndsInReauthorizationAfterRecoveryAttempt() {
        var calls = 0
        fixture({ _, _ ->
            calls++
            if (calls == 1) throw IOException("reply lost after consumption")
            400 to JSONObject().put("error", "invalid_grant")
        }) { open ->
            val portal = open()
            portal.importVerifiedGrant(true) { state.toString() }
            assertThrows(IOException::class.java) { portal.authorization(target) }
            clock += 300
            val later = open()
            // The recovery attempt is answered invalid_grant: only this
            // device's grant is retired and reauthorization is required,
            // exactly as refusing would have demanded.
            assertThrows(GatewayError::class.java) { later.authorization(target) }
            assertFalse(open().status().connected)
            assertEquals(2, calls)
        }
    }

    @Test fun aTransientGatewayFailureDuringRenewalStaysTransientAndReplays() {
        val requestIds = mutableListOf<String>()
        fixture({ _, data ->
            requestIds += data.text("request_id")
            if (requestIds.size == 1) 503 to JSONObject().put("error", "unavailable")
            else 200 to response
        }) { open ->
            val portal = open()
            portal.importVerifiedGrant(true) { state.toString() }
            // A gateway 503 while renewing is not a logout: it surfaces as
            // a transient IOException and the same request replays.
            assertThrows(IOException::class.java) { portal.authorization(target) }
            assertEquals("Bearer " + "new-access", open().authorization(target))
            assertEquals(2, requestIds.size)
            assertEquals(requestIds.first(), requestIds.last())
        }
    }

    @Test fun priorRevokeSurvivesLogoutAndIsNotReissuedAfterSuccess() {
        var count = 0
        fixture({ path, data ->
            assertTrue(path.endsWith("/revoke"))
            assertEquals("old-revoke-id", data.text("request_id"))
            count++
            if (count == 1) throw IOException("offline")
            200 to JSONObject().put("revoked", true)
        }) { open ->
            val signedOut = state.put("revocation", JSONObject().put("binding", binding)
                .put("refreshToken", "old-refresh").put("request_id", "old-revoke-id"))
            open().importVerifiedGrant(false) { signedOut.toString() }
            assertTrue(open().status().revoking)
            assertThrows(GatewayError::class.java) { open().authorization(target) }
            assertThrows(IOException::class.java) { open().revoke() }
            assertTrue(open().status().revoking)
            open().revoke()
            open().importVerifiedGrant(true) { error("must not resurrect") }
            assertEquals(GatewayStatus(), open().status())
            assertEquals(2, count)
        }
    }

    @Test fun rejectionRequiresAnExactFreshGatewayTokenAndTheGatewayMarker() {
        var renewals = 0
        fixture({ _, data ->
            renewals++
            assertEquals("refresh_token", data.text("grant_type"))
            if (renewals == 1) {
                assertEquals("old-refresh", data.text("refresh_token"))
                200 to response
            } else {
                // invalid_token retired only the access token: the stored
                // refresh grant must renew before browser reauthorization.
                assertEquals("new-refresh", data.text("refresh_token"))
                200 to JSONObject(response.toString()).put("access_token", "renewed-access")
                    .put("refresh_token", "renewed-refresh")
            }
        }) { open ->
            val gateway = open()
            gateway.importVerifiedGrant(true) { state.toString() }
            val live = gateway.authorization(target)
            fun rejected(bearer: String, marker: Boolean = true, url: String = target.toString()) {
                val request = okhttp3.Request.Builder().url(url).header(GATEWAY_HEADER, bearer).build()
                val reply = Response.Builder().request(request).code(401).protocol(Protocol.HTTP_1_1)
                    .message("fixture").apply { if (marker) header("X-AZV-Gateway-Error", "invalid_token") }.build()
                gateway.observeRejection(reply)
            }
            rejected(live, marker = false)
            rejected("Bearer old-access")
            rejected(live, url = "$PORTAL/other/api/health")
            assertEquals(live, gateway.authorization(target))
            rejected(live)
            assertTrue(open().status().connected)
            assertFalse(open().status().reauthorize)
            assertEquals("Bearer renewed-access", open().authorization(target))
            assertEquals(2, renewals)
        }
    }
}

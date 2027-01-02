package com.aoitalk.mobile

import android.content.ContextWrapper
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import okhttp3.Protocol
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import org.bouncycastle.math.ec.rfc8032.Ed25519
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.io.IOException
import java.util.Base64
import java.util.UUID

/** Exercise the real encrypted slot, pin and session code. No request leaves this fixture. */
@RunWith(AndroidJUnit4::class)
class SessionRestoreDeviceTest {
    private val origin = serverUrl("https://restore.invalid")
    private val key = ByteArray(32) { it.toByte() }
    private val publicKey = ByteArray(32).also { Ed25519.generatePublicKey(key, 0, it, 0) }
    private val actor = Account(origin, sha256(publicKey), "owner", "test", "user", 7)
    private val now get() = System.currentTimeMillis() / 1000
    private val encoder = Base64.getUrlEncoder().withoutPadding()
    private val claims = JSONObject().put("type", "access").put("user_id", actor.userId)
        .put("username", actor.username).put("role", actor.role).put("session_version", 7)
        .put("exp", now + 3600).put("iat", now).put("password_reset_required", false)
    private val renewed get() = "test." + encoder.encodeToString(claims.toString().toByteArray()) + ".test"
    private var expected = "saved"
    private var refreshStatus = 200
    private var sessionStatus = 200
    private var offline = false
    private var renewals = 0
    private var checks = 0

    private fun proof(nonce: String): JSONObject {
        val pin = actor.fingerprint
        val address = origin.originName()
        val bytes = "AoiTalk-Mobile-Server-Identity/v2\u0000$pin\u0000$nonce\u0000$address".toByteArray()
        val signature = ByteArray(64)
        Ed25519.sign(key, 0, bytes, 0, bytes.size, signature, 0)
        return JSONObject().put("protocol_version", 2).put("algorithm", "Ed25519")
            .put("server_id", pin).put("nonce", nonce).put("target_namespace", address)
            .put("public_key", encoder.encodeToString(publicKey)).put("signature", encoder.encodeToString(signature))
    }

    private val client = secureClient().newBuilder().addInterceptor { chain ->
        val request = chain.request()
        val auth = request.header("Authorization")
        val (status, body) = when (request.url.encodedPath) {
            "/api/mobile/server-identity/challenge" -> {
                assertNull(auth)
                if (offline) throw IOException()
                200 to proof(requireNotNull(request.url.queryParameter("nonce")))
            }
            "/api/auth/refresh" -> {
                assertEquals("POST", request.method)
                assertTrue(auth == "Bearer saved")
                renewals++
                expected = renewed
                refreshStatus to JSONObject().put("access_token", renewed)
            }
            "/api/v2/session" -> {
                assertTrue(auth == "Bearer $expected")
                checks++
                sessionStatus to JSONObject().put("authenticated", true).put("user", JSONObject()
                    .put("id", actor.userId).put("username", actor.username).put("role", actor.role)
                    .put("session_version", 7).put("password_reset_required", false))
            }
            else -> error("unexpected request")
        }
        Response.Builder().request(request).protocol(Protocol.HTTP_1_1).code(status)
            .message("fixture").body(body.toString().toResponseBody(jsonMedia)).build()
    }.build()

    private lateinit var isolated: ContextWrapper

    private fun fixture(ticket: Ticket, test: (open: ((MemoryStore) -> Unit) -> Unit) -> Unit) {
        val app = InstrumentationRegistry.getInstrumentation().targetContext
        check(app.packageName == "com.aoitalk.mobile.workspace")
        val id = "restore-" + UUID.randomUUID()
        val root = File(app.cacheDir.canonicalFile, id)
        check(root.mkdir())
        val context = object : ContextWrapper(app) {
            override fun getDatabasePath(name: String) = File(root, "test.db")
            override fun getSharedPreferences(name: String, mode: Int) = app.getSharedPreferences(id, mode)
        }
        isolated = context
        fun open(block: (MemoryStore) -> Unit) = MemoryStore(context).use {
            check(File(it.writableDatabase.path).canonicalFile.parentFile == root)
            block(it)
        }
        try {
            check(context.getSharedPreferences("workspace.servers", 0).edit()
                .putString(origin.toString(), actor.fingerprint).commit())
            open { it.store(SERVER_TITLE, actor.json().put("credential", ticket.json()).put("device_session", "old")) }
            test(::open)
        } finally {
            app.deleteSharedPreferences(id)
            check(root.deleteRecursively())
        }
    }

    private fun restore(store: MemoryStore, logout: Boolean = false) {
        val saved = requireNotNull(store.load(SERVER_TITLE))
        val session = Session(isolated, store, Portal(store), origin, client, saved)
        try {
            val confirmed = session.restore(saved)
            assertEquals(actor.scope, confirmed.scope)
            assertEquals(actor.sessionVersion, confirmed.sessionVersion)
            assertEquals(!offline, session.verifiedOnline())
        } finally {
            session.retire()
        }
        if (logout) assertTrue(session.forget())
    }

    @Test fun updateAndRestartRetainTheSameLiveCredentialUntilLogout() =
        fixture(Ticket("saved", now + 3600, true)) { open ->
            open { restore(it) }
            open { restore(it, logout = true) }
            open { assertNull(it.load(SERVER_TITLE)) }
            assertEquals(2, checks)
            assertEquals(0, renewals)
        }

    @Test fun expiredAccessIsOnlySentToRefreshAndReplacementSurvivesRestart() =
        fixture(Ticket("saved", now - 600, true)) { open ->
            open { restore(it) }
            open { restore(it) }
            assertEquals(1, renewals)
            assertEquals(2, checks)
        }

    @Test fun expiredAccessCannotOpenOfflineOrPersistAnUnconfirmedRenewal() =
        fixture(Ticket("saved", now - 600, true)) { open ->
            offline = true
            open { store -> assertThrows(IOException::class.java) { restore(store) } }
            offline = false
            sessionStatus = 503
            open { store -> assertEquals(503, assertThrows(RequestError::class.java) { restore(store) }.status) }
            open { assertTrue(it.load(SERVER_TITLE)!!.getJSONObject("credential").text("token") == "saved") }
        }

    @Test fun revokedOrWrongGenerationCannotRestore() =
        fixture(Ticket("saved", now - 600, true)) { open ->
            refreshStatus = 401
            open { store -> assertEquals(401, assertThrows(RequestError::class.java) { restore(store) }.status) }
            refreshStatus = 200
            claims.put("session_version", 8)
            open { store -> assertEquals(401, assertThrows(RequestError::class.java) { restore(store) }.status) }
            assertEquals(2, renewals)
            assertEquals(0, checks)
            // A rejected restore must not delete the saved login: it stays
            // for the next launch/retry and only explicit logout forgets it.
            open { assertNotNull(it.load(SERVER_TITLE)) }
        }

    @Test fun anUnreadableSavedCredentialIsKeptForRecoveryInsteadOfDeleted() =
        fixture(Ticket("saved", now + 3600, true)) { open ->
            open { store ->
                store.writableDatabase.execSQL(
                    "UPDATE objects SET payload = zeroblob(length(payload)) WHERE slot = ?",
                    arrayOf(SERVER_TITLE),
                )
                assertNull(store.load(SERVER_TITLE))
            }
            open { store ->
                assertNull(store.load(SERVER_TITLE))
                store.readableDatabase.rawQuery(
                    "SELECT COUNT(*) FROM objects WHERE slot = ?", arrayOf(SERVER_TITLE),
                ).use { cursor ->
                    assertTrue(cursor.moveToFirst())
                    assertTrue(cursor.getInt(0) > 0)
                }
            }
        }

    @Test fun expiredCookieIsNeverRenewed() =
        fixture(Ticket("saved", now - 600, false)) { open ->
            open { store -> assertEquals(401, assertThrows(RequestError::class.java) { restore(store) }.status) }
            assertEquals(0, renewals)
            assertEquals(0, checks)
        }

    @Test fun aLiveTicketCanReopenOfflineButServerRejectionIsFinal() =
        fixture(Ticket("saved", now + 3600, true)) { open ->
            offline = true
            open { restore(it) }
            offline = false
            sessionStatus = 401
            open { store -> assertEquals(401, assertThrows(RequestError::class.java) { restore(store) }.status) }
            assertEquals(0, renewals)
            assertEquals(1, checks)
        }
}

package com.aoitalk.mobile

import java.util.concurrent.CountDownLatch
import java.util.concurrent.atomic.AtomicReference
import kotlinx.coroutines.CancellationException
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import kotlin.concurrent.thread

class AuthTransitionTest {
    private val origin = serverUrl("https://example.invalid/at")
    private val actor = Account(origin, "a".repeat(64), "owner", "local-owner", "user", 7)
    private fun slot(token: String) = actor.json().put("credential", Ticket(token, 500, true).json())

    @Test fun reconnectOnlyAcceptsTheSameVerifiedScope() {
        val marker = Account.from(actor.json())
        assertFalse(marker.json().has("credential"))
        checkReauthentication(marker, Account(origin, actor.fingerprint, "owner", "renamed", "user", 8))
        for (wrong in listOf(
            Account(origin, actor.fingerprint, "other", actor.username, "user", 7),
            Account(origin, "b".repeat(64), actor.userId, actor.username, "user", 7),
            Account(serverUrl("https://alternate.invalid"), actor.fingerprint, actor.userId, actor.username, "user", 7),
        )) {
            assertThrows(OtherPrincipal::class.java) { checkReauthentication(marker, wrong) }
            checkReauthentication(null, wrong)
        }
    }

    @Test fun switchingDuringRefreshCannotRecreateOrRemoveTheNewSession() {
        val first = CredentialFence(null)
        var saved: JSONObject? = first.replacement(null, slot("one"))
        first.committed()
        val lock = Any()
        val received = CountDownLatch(1)
        val proceed = CountDownLatch(1)
        val failure = AtomicReference<Throwable?>(null)
        val late = thread {
            received.countDown()
            proceed.await()
            synchronized(lock) {
                try {
                    saved = first.replacement(saved, slot("late"))
                } catch (error: Throwable) {
                    failure.set(error)
                }
            }
        }
        received.await()
        first.retire()
        synchronized(lock) {
            assertTrue(first.owns(saved))
            saved = null
            // A new sign-in by the same person can have the same server-side version.
            val second = CredentialFence(null)
            saved = second.replacement(saved, slot("two"))
            second.committed()
        }
        proceed.countDown()
        late.join(2000)
        assertFalse(late.isAlive)
        assertTrue(failure.get() is CancellationException)
        assertFalse(first.owns(saved))
        assertEquals("two", saved!!.getJSONObject("credential").text("token"))
    }

    @Test fun refreshedTokenCanBeClearedBeforeOfflineLogoutAndCannotBeRememberedAgain() {
        val before = slot("pre-migration")
        val old = CredentialFence(before)
        var saved: JSONObject? = old.replacement(before, slot("restored"))
        old.committed()
        saved = old.replacement(saved, slot("renewed"))
        old.committed()
        old.retire()
        assertTrue(old.owns(saved))
        saved = null
        assertThrows(CancellationException::class.java) { old.replacement(saved, slot("late")) }
        assertNull(saved)
    }

    @Test fun aRestoredGenerationCannotBeClaimedTwice() {
        val old = slot("v1")
        val restore = CredentialFence(old)
        val competing = CredentialFence(old)
        val saved = restore.replacement(old, slot("normal"))
        restore.committed()
        assertThrows(CancellationException::class.java) { competing.replacement(saved, slot("late")) }
        assertFalse(competing.owns(saved))
        assertThrows(CancellationException::class.java) { restore.replacement(null, slot("late")) }
    }

    @Test fun newPasswordMatchesServerLimitsAndDoesNotTrimSpaces() {
        assertNotNull(passwordIssue("", ""))
        assertNotNull(passwordIssue("short", "short"))
        assertNotNull(passwordIssue("must match", "must match "))
        assertNull(passwordIssue("abcde ", "abcde "))
        val unicode = "🌸".repeat(18)
        assertNull(passwordIssue(unicode, unicode))
        assertNotNull(passwordIssue(unicode + "a", unicode + "a"))
        assertNull(passwordIssue("あ".repeat(24), "あ".repeat(24)))
        assertNotNull(passwordIssue("あ".repeat(25), "あ".repeat(25)))
        assertNull(passwordIssue("a".repeat(72), "a".repeat(72)))
        assertNotNull(passwordIssue("a".repeat(73), "a".repeat(73)))
    }

    private fun identity(reset: Boolean) = JSONObject().put("id", actor.userId).put("role", actor.role)
        .put("username", actor.username).put("auth_source", "local")
        .put("session_version", if (reset) 7 else 8).put("password_reset_required", reset)

    @Test fun initialChangeRequiresTheSameLocalSubjectAndExactlyOneNewVersion() {
        confirmPasswordSubject(actor, identity(true), pending = true)
        fun reply(version: Any) = JSONObject().put("success", true).put("session_version", version)
        val next = afterPasswordChange(actor, reply(8))
        confirmPasswordSubject(next, identity(false), pending = false)
        assertEquals(actor.scope, next.scope)
        listOf(0, 7, 9, "8", 8.0).forEach {
            assertThrows(PasswordChangeUnconfirmed::class.java) { afterPasswordChange(actor, reply(it)) }
        }
        assertThrows(PasswordChangeUnconfirmed::class.java) {
            afterPasswordChange(actor, reply(8).put("success", false))
        }
        for ((field, value) in mapOf(
            "id" to "foreign", "username" to "other", "auth_source" to "active_directory",
            "role" to "admin", "session_version" to 7, "password_reset_required" to true,
        )) {
            assertThrows(RequestError::class.java) { confirmPasswordSubject(next, identity(false).put(field, value), false) }
            assertThrows(RequestError::class.java) {
                confirmPasswordSubject(next, identity(false).apply { remove(field) }, false)
            }
        }
        assertThrows(RequestError::class.java) {
            confirmPasswordSubject(actor, identity(true).put("password_reset_required", false), true)
        }
    }

    @Test fun bearerAndScopedCookieCredentialsDoNotMixAcrossTheChange() {
        val builder = Request.Builder().url(origin.resource("/api/auth/change-password"))
        fun response(path: String) = Response.Builder().request(builder.build())
            .protocol(Protocol.HTTP_1_1).code(200).message("OK")
            .header("Set-Cookie", "session=sample; Path=$path; Max-Age=300; HttpOnly; Secure").build()
        val data = JSONObject().put("access_token", "example").put("token_type", "bearer").put("expires_in", 100)
        val jwt = authorizedTicket(origin, true, data, response("/at")).attach(builder.build().newBuilder()).build()
        assertNotNull(jwt.header("Authorization"))
        assertNull(jwt.header("Cookie"))
        val cookie = authorizedTicket(origin, false, data, response("/at")).attach(builder.build().newBuilder()).build()
        assertNull(cookie.header("Authorization"))
        assertNotNull(cookie.header("Cookie"))
        assertThrows(RequestError::class.java) { authorizedTicket(origin, false, data, response("/elsewhere")) }
        assertThrows(ProtocolError::class.java) {
            authorizedTicket(origin, true, data.put("token_type", "other"), response("/at"))
        }
    }
}

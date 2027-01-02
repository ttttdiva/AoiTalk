package com.aoitalk.mobile

import org.junit.Assert.*
import org.junit.Test

class ExpiryTest {
    @Test fun retryIsOfferedForTransientAndRejectedRestores() {
        assertTrue(java.io.IOException().retryableRestore())
        // A rejected restore keeps the saved credential, so retrying after
        // the gateway/server recovers must stay available.
        for (status in listOf(400, 401, 403, 404, 408, 429, 500, 502, 503)) assertTrue(RequestError(status).retryableRestore())
        assertTrue(ProtocolError().retryableRestore())
        assertTrue(GatewayError().retryableRestore())
        // Only an actual identity mismatch or a different principal is
        // unrecoverable; everything else keeps the saved login and must
        // offer a restore retry next to re-login.
        assertFalse(IdentityError().retryableRestore())
        assertFalse(OtherPrincipal().retryableRestore())
    }

    @Test fun identityProbeKeepsTransientFailuresRetryable() {
        // Server restarting during an app update: the identity probe gets
        // a gateway error, not a signature mismatch. It must stay
        // retryable instead of forcing a password re-login.
        for (status in listOf(408, 429, 500, 502, 503, 504)) {
            val failure = identityProbeFailure(RequestError(status))
            assertTrue(failure is RequestError)
            assertTrue(failure.retryableRestore())
            assertTrue(failure.transientRestore())
        }
        assertTrue(identityProbeFailure(ProtocolError()) is java.io.IOException)
        assertTrue(identityProbeFailure(java.io.IOException()).retryableRestore())
        // A 401/403 from the unauthenticated challenge is a gateway/proxy
        // rejection, not a signature mismatch: it stays transient.
        for (status in listOf(401, 403)) {
            val failure = identityProbeFailure(RequestError(status))
            assertTrue(failure is RequestError)
            assertTrue(failure.retryableRestore())
        }
        // Actual proof/namespace failures remain identity errors.
        for (status in listOf(400, 404)) {
            assertTrue(identityProbeFailure(RequestError(status)) is IdentityError)
        }
        // Malformed replies during restore are transient, not a logout.
        assertTrue(ProtocolError().transientRestore())
        assertTrue(identityProbeFailure(IllegalArgumentException()) is IdentityError)
        assertFalse(RequestError(401).transientRestore())
    }

    @Test fun offlineAdmissionUsesTheSameRefreshWindowForResumeAndRestore() {
        for (bearer in listOf(true, false)) {
            val ticket = Ticket.from(Ticket("example", 100, bearer).json())
            ticket.requireOffline(79)
            for (clock in listOf(80L, 99L, 100L, 101L, 100_000L)) {
                val failure = assertThrows(RequestError::class.java) { ticket.requireOffline(clock) }
                assertEquals(401, failure.status)
                assertEquals(clock >= 100L, ticket.expired(clock))
            }
        }
    }
}

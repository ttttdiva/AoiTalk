package com.aoitalk.mobile.operations

import com.aoitalk.mobile.*
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableStateFlow
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.lang.reflect.Proxy
import java.util.UUID

class AutomationRunTest {
    private val secrets = mutableMapOf<String, String>()
    private fun client(actor: String = "me", origin: String = "one", ignoreWrite: Boolean = false): MobileClient =
        Proxy.newProxyInstance(MobileClient::class.java.classLoader, arrayOf(MobileClient::class.java)) {
            _, method, args ->
            when (method.name) {
                "getScope" -> "login"
                "getServer" -> origin
                "getUserId" -> actor
                "getOnline" -> MutableStateFlow(true)
                "readSecret" -> secrets[args[0] as String]
                "writeSecret" -> {
                    val name = args[0] as String
                    val value = args[1] as? String
                    if (!ignoreWrite) {
                        if (value == null) secrets.remove(name) else secrets[name] = value
                    }
                    Unit
                }
                else -> error("Unexpected method " + method.name)
            }
        } as MobileClient

    private fun receipt(source: String = "manual") = JsonReply(JSONObject().put("id", UUID.randomUUID().toString())
        .put("source", source).put("state", "pending"), status = 202)

    @Test fun lost_response_resumes_after_restart_with_only_the_same_uuid() = runBlocking {
        val run = AutomationRun(client(), "auto")
        var sent = ""
        val failure = runCatching {
            run.execute(null) { id ->
                assertEquals(listOf(id), secrets.values.toList())
                sent = id
                throw RequestError(408)
            }
        }
        assertTrue(failure.isFailure)
        assertEquals(sent, UUID.fromString(sent).toString())
        val restored = AutomationRun(client(), "auto")
        assertEquals(sent, restored.pending())
        assertNull(AutomationRun(client(actor = "other"), "auto").pending())
        assertNull(AutomationRun(client(origin = "two"), "auto").pending())
        assertNull(AutomationRun(client(), "other").pending())
        assertTrue(runCatching { restored.execute(null) { fail("stale action"); receipt() } }.isFailure)
        assertEquals("pending", restored.execute(sent) { id -> assertEquals(sent, id); receipt() })
        assertNull(restored.pending())
    }

    @Test fun only_a_confirmed_new_command_can_replace_an_uncertain_id() = runBlocking {
        val run = AutomationRun(client(), "auto")
        assertTrue(runCatching { run.execute(null) { receipt("event") } }.isFailure)
        val before = requireNotNull(run.pending())
        assertTrue(runCatching { run.execute(before, newRun = true) { throw RequestError(503) } }.isFailure)
        val after = requireNotNull(run.pending())
        assertNotEquals(before, after)
        assertEquals("pending", run.execute(after) { id -> assertEquals(after, id); receipt() })
        assertTrue(secrets.isEmpty())
    }

    @Test fun storage_failure_concurrent_click_and_cancellation_never_issue_a_second_id() = runBlocking {
        val unavailable = AutomationRun(client(ignoreWrite = true), "other")
        var sent = 0
        assertTrue(runCatching { unavailable.execute(null) { sent++; receipt() } }.isFailure)
        assertEquals(0, sent)
        val gate = CompletableDeferred<String>()
        val first = launch {
            AutomationRun(client(), "auto").execute(null) { id ->
                sent++
                gate.complete(id)
                awaitCancellation()
            }
        }
        val key = gate.await()
        val second = AutomationRun(client(), "auto")
        assertTrue(runCatching { second.execute(key) { sent++; receipt() } }.isFailure)
        first.cancelAndJoin()
        assertEquals(1, sent)
        assertEquals(key, second.pending())
    }
}

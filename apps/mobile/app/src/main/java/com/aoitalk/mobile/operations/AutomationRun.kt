package com.aoitalk.mobile.operations

import com.aoitalk.mobile.*
import org.json.JSONArray
import java.util.UUID

/**
 * A manual run is a command, not a cached form. The service deduplicates by
 * automation + manual:<request_id>. Keep only the unresolved UUID in the
 * authenticated encrypted store, including when a response was lost.
 */
internal class AutomationRun(private val client: MobileClient, id: String) {
    private val scope = client.scope
    private val server = client.server
    private val actor = client.userId
    private val slot = "automation.manual." + JSONArray(listOf(scope, server, actor, id)).toString()

    init { require(id.isNotBlank() && scope.isNotBlank() && server.isNotBlank() && actor.isNotBlank()) }

    companion object {
        // Two views of the same account must observe the same pending request.
        private val inFlight = mutableSetOf<String>()
    }

    private fun verify() {
        if (client.scope != scope || client.server != server || client.userId != actor) throw RequestError(403)
    }

    private suspend fun read(): String? {
        verify()
        val raw = client.readSecret(slot) ?: return null
        if (runCatching { UUID.fromString(raw).toString() }.getOrNull() != raw) throw ProtocolError()
        return raw
    }

    suspend fun pending(): String? = read()

    suspend fun execute(
        observed: String?, newRun: Boolean = false, send: suspend (String) -> JsonReply,
    ): String {
        if (!synchronized(inFlight) { inFlight.add(slot) }) throw RequestError(409)
        return try {
            submit(observed, newRun, send)
        } finally {
            synchronized(inFlight) { inFlight.remove(slot) }
        }
    }

    private suspend fun submit(observed: String?, newRun: Boolean, send: suspend (String) -> JsonReply): String {
        if (!client.online.value) throw ProtocolError()
        val current = read()
        if (observed != current || (newRun && observed == null)) throw RequestError(409)
        val request = if (current == null || newRun) {
            val id = UUID.randomUUID().toString()
            client.writeSecret(slot, id)
            if (read() != id) throw ProtocolError()
            id
        } else current
        verify()
        val reply = send(request)
        val run = reply.obj()
        if (reply.offline || reply.status != 202 || run.required("source") != "manual" ||
            runCatching { UUID.fromString(run.required("id")) }.isFailure) throw ProtocolError()
        val result = run.required("state")
        if (read() != request) throw RequestError(409)
        client.writeSecret(slot, null)
        return result
    }
}

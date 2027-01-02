package com.aoitalk.mobile.character

import com.aoitalk.mobile.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import org.json.JSONObject

private fun peoplePath(session: String): String {
    require(validId(session))
    return "/api/conversations/" + segment(session) + "/character-engine"
}

private fun path(session: String, person: Persona): String {
    require(validId(person.id))
    return peoplePath(session) + "/" + segment(person.id)
}

/** Never use the offline cache or a sync outbox for a speaker's subjective state.
 * The owner service authenticates each operation; these checks keep a late
 * reply from crossing account, server, permission or project boundaries. */
internal class Engine(private val client: MobileClient) {
    private val scope = client.scope
    private val owner = client.userId
    private val server = client.server
    private val permissions = client.permissionRevision.value
    private val project = client.projectId.value
    private val space = client.spaceId.value

    private fun verify() {
        if (scope != client.scope || owner != client.userId || owner.isBlank() || server != client.server ||
            permissions != client.permissionRevision.value || project != client.projectId.value ||
            space != client.spaceId.value || !client.online.value) throw RequestError(403)
    }

    private suspend fun <T> checked(
        request: suspend () -> JsonReply, decode: (JSONObject) -> T,
    ): T = withContext(Dispatchers.IO) {
        verify()
        val generation = client.mediaGeneration()
        val reply = request()
        currentCoroutineContext().ensureActive()
        verify()
        if (reply.offline || reply.status != 200 || client.mediaGeneration() != generation) throw RequestError(403)
        val result = decode(reply.obj())
        verify()
        result
    }

    suspend fun sessions(offset: Int): ConversationPage {
        require(offset >= 0)
        val params = buildMap {
            put("limit", "50")
            put("offset", offset.toString())
            if (project != null) put("project_id", project)
        }
        return checked({ client.get("/api/conversations", params, cache = false) }) {
            decodeConversations(it, owner, project, offset)
        }
    }

    suspend fun people(session: String) = checked(
        { client.get(peoplePath(session), cache = false) }, ::decodePeople,
    )

    suspend fun read(session: String, person: Persona) = checked(
        { client.get(path(session, person), cache = false) },
    ) { decodeState(it, owner, session, person) }

    suspend fun apply(before: CharacterState, change: Change): CharacterState {
        if (before.owner != owner) throw RequestError(403)
        val target = path(before.session, before.person)
        val data = before.encode(change)
        return checked({
            if (change === Change.Analyze) client.send("POST", "$target/analysis", data)
            else client.send("PUT", target, data)
        }) {
            val result = decodeState(it, owner, before.session, before.person)
            if (result.generation <= before.generation) throw RequestError(409)
            result
        }
    }
}

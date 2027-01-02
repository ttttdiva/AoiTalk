package com.aoitalk.mobile.chat

import androidx.compose.runtime.mutableStateMapOf
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.segment
import com.aoitalk.mobile.stringOrNull
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch
import org.json.JSONObject

internal data class ReactionUser(val id: String, val name: String)

internal data class MessageReaction(val emoji: String, val users: List<ReactionUser>) {
    fun includes(id: String) = users.any { it.id == id }
    fun json() = JSONObject().put("emoji", emoji).put("users", jsonList(users.map {
        JSONObject().put("id", it.id).put("name", it.name)
    }))
}

// A missing array is normal for old messages, but must not clear reactions on a malformed event.
internal fun JSONObject.decodeReactions(): List<MessageReaction>? {
    val entries = optJSONArray("reactions") ?: return null
    return buildList {
        for (i in 0 until entries.length()) {
            val entry = entries.optJSONObject(i) ?: return null
            val emoji = entry.stringOrNull("emoji") ?: return null
            val people = entry.optJSONArray("users") ?: return null
            val users = List(people.length()) { j ->
                val person = people.optJSONObject(j) ?: return null
                val id = person.stringOrNull("id") ?: return null
                ReactionUser(id, person.stringOrNull("name") ?: id)
            }.distinctBy { it.id }
            if (users.isNotEmpty()) add(MessageReaction(emoji, users))
        }
    }
}

internal fun List<MessageReaction>.withReaction(emoji: String, user: ReactionUser, on: Boolean): List<MessageReaction> {
    val index = indexOfFirst { it.emoji == emoji }
    if (index < 0) return if (on) this + MessageReaction(emoji, listOf(user)) else this
    val item = get(index)
    if (item.includes(user.id) == on) return this
    val users = if (on) item.users + user else item.users.filterNot { it.id == user.id }
    return toMutableList().apply {
        if (users.isEmpty()) removeAt(index) else set(index, item.copy(users = users))
    }
}

internal fun List<Line>.replaceReactions(message: String, reactions: List<MessageReaction>): List<Line> {
    val index = indexOfFirst { it.id == message }
    if (index < 0 || get(index).reactions == reactions) return this
    return toMutableList().apply { set(index, get(index).copy(reactions = reactions)) }
}

// Remember even an empty snapshot, including updates for messages first seen in this GET.
internal class ReactionUpdates {
    private val latest = mutableMapOf<Pair<String, String>, List<MessageReaction>>()

    fun record(session: String, message: String, items: List<MessageReaction>) {
        latest[session to message] = items
    }

    fun merge(session: String, rows: List<Line>): List<Line> = if (latest.isEmpty()) rows else rows.map { row ->
        latest[session to row.id]?.let { row.copy(reactions = it) } ?: row
    }
}

/** Main-thread queue per message. Only confirmed snapshots go into Line and the encrypted cache. */
internal class MessageReactions(
    private val client: MobileClient,
    private val scope: CoroutineScope,
    private val confirmed: (String, String, List<MessageReaction>) -> Unit,
    private val failed: (String, String) -> Unit,
) {
    private data class Change(val emoji: String, val on: Boolean) {
        var echoed = false
    }

    private val me = ReactionUser(client.userId, client.username)
    private val pending = mutableStateMapOf<Pair<String, String>, List<Change>>()
    private var refreshing: ReactionUpdates? = null

    suspend fun <T> readHistory(load: suspend () -> T): Pair<T, ReactionUpdates> {
        val updates = ReactionUpdates()
        refreshing = updates
        try {
            return load() to updates
        } finally {
            if (refreshing === updates) refreshing = null
        }
    }

    private fun accept(session: String, message: String, items: List<MessageReaction>) {
        refreshing?.record(session, message, items)
        confirmed(session, message, items)
    }

    fun visible(session: String, line: Line) =
        pending[session to line.id].orEmpty().fold(line.reactions) { items, change ->
            items.withReaction(change.emoji, me, change.on)
        }

    fun receive(session: String, event: JSONObject) {
        val data = event.optJSONObject("data") ?: return
        if (data.opt("session_id") != session) return
        val message = data.stringOrNull("message_id") ?: return
        val items = data.decodeReactions() ?: return
        // A newer socket snapshot can follow our own echo before the PUT response arrives.
        pending[session to message]?.firstOrNull()?.let { change ->
            if (items.any { it.emoji == change.emoji && it.includes(me.id) } == change.on) change.echoed = true
        }
        accept(session, message, items)
    }

    fun toggle(session: String, line: Line, emoji: String) {
        if (!client.online.value) {
            failed(session, "オフラインです。接続後にもう一度お試しください。")
            return
        }
        val key = session to line.id
        val on = visible(session, line).none { it.emoji == emoji && it.includes(me.id) }
        val queue = pending[key].orEmpty()
        pending[key] = queue + Change(emoji, on)
        if (queue.isNotEmpty()) return
        scope.launch {
            while (true) {
                val change = pending[key]?.firstOrNull() ?: break
                try {
                    val result = client.send("PUT", threadPath(session) + "/messages/" + segment(line.id) + "/reactions",
                        JSONObject().put("emoji", change.emoji).put("on", change.on)).obj().checked()
                    val items = result.decodeReactions() ?: throw ProtocolError()
                    if (!change.echoed) accept(session, line.id, items)
                } catch (e: Exception) {
                    if (e is CancellationException) throw e
                    if (!change.echoed) failed(session, description(e))
                } finally {
                    val rest = pending[key].orEmpty().drop(1)
                    if (rest.isEmpty()) pending.remove(key) else pending[key] = rest
                }
            }
        }
    }
}

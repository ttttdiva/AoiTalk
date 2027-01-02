package com.aoitalk.mobile.chat

import java.io.IOException
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.yield
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class MessageReactionsTest {
    private val me = ReactionUser("u", "fixture")
    private val other = ReactionUser("other", "葵")
    private val thumbs = MessageReaction("👍", listOf(other))
    private val line = Line("m", "assistant", "返事", "", reactions = listOf(thumbs))

    @Test fun metadataAndCacheKeepOrderUsersAndCharacterExpressionSeparate() {
        val source = JSONObject("""{"id":"m","role":"assistant","content":"返事","metadata":{
            "character_reaction":"happy","reactions":[
                {"emoji":"👍","users":[{"id":"other","name":"葵"}]},
                {"emoji":"👩🏽‍💻","users":[{"id":"u","name":"fixture"}]},
                {"emoji":"🎉","users":[]}]}}""")
        val decoded = Line.decode(source, "s")
        assertEquals(listOf(thumbs, MessageReaction("👩🏽‍💻", listOf(me))), decoded.reactions)
        assertEquals("happy", decoded.reaction)
        assertEquals(decoded, Line.decode(JSONObject(decoded.json().toString()), "s"))
        source.remove("metadata")
        assertTrue(Line.decode(source, "s").reactions.isEmpty())
    }

    @Test fun setIsIdempotentAndOnlyRemovesAnEmptyGroup() {
        val first = line.reactions.withReaction("❤️", me, true)
        val both = first.withReaction("👍", me, true)
        assertEquals(listOf("👍", "❤️"), both.map { it.emoji })
        assertEquals(listOf(other, me), both.first().users)
        assertEquals(both, both.withReaction("👍", me, true))
        assertEquals(first, both.withReaction("👍", me, false))
        assertEquals(first, first.withReaction("👍", me, false))
        assertEquals(line.reactions, first.withReaction("❤️", me, false))
    }

    @Test fun rapidTogglesAreImmediateAndSentInOrder() = runBlocking {
        val client = SyntheticClient().apply { online.value = true }
        var saved = line
        val changes = MessageReactions(client, this, { _, _, items -> saved = saved.copy(reactions = items) },
            { _, error -> fail(error) })
        val calls = mutableListOf<Boolean>()
        client.write = { method, path, body ->
            assertEquals("PUT", method)
            assertEquals("/api/conversations/s/messages/m/reactions", path)
            assertEquals("👍", body!!.getString("emoji"))
            val on = body.getBoolean("on")
            calls.add(on)
            JSONObject().put("reactions", jsonList(saved.reactions.withReaction("👍", me, on).map { it.json() }))
        }
        changes.toggle("s", saved, "👍")
        assertTrue(changes.visible("s", saved).single().includes(me.id))
        assertEquals(line, saved)
        changes.toggle("s", saved, "👍")
        assertEquals(line.reactions, changes.visible("s", saved))
        yield()
        assertEquals(listOf(true, false), calls)
        assertEquals(line, saved)
    }

    @Test fun rollbackUsesLatestSocketSnapshotAndIgnoresOtherSessions() = runBlocking {
        val client = SyntheticClient().apply { online.value = true }
        var rows = listOf(line)
        var error: String? = null
        val changes = MessageReactions(client, this,
            { _, id, items -> rows = rows.replaceReactions(id, items) }, { _, text -> error = text })
        client.write = { _, _, _ -> throw IOException() }
        changes.toggle("s", line, "😂")
        val cleared = JSONObject("""{"type":"message_reactions","data":{"session_id":"s","message_id":"m","reactions":[]}}""")
        changes.receive("other", cleared)
        assertEquals(line, rows.single())
        val (history, updates) = changes.readHistory {
            changes.receive("s", cleared)
            listOf(line)
        }
        assertEquals("😂", changes.visible("s", rows.single()).single().emoji)
        yield()
        assertNotNull(error)
        assertTrue(changes.visible("s", rows.single()).isEmpty())
        assertEquals(rows, updates.merge("s", history))
        assertEquals(history, updates.merge("other", history))
    }
}

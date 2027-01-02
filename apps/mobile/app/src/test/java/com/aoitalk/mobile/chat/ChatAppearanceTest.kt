package com.aoitalk.mobile.chat

import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.RequestError
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.io.IOException
import kotlin.math.PI

private class RigClient(val api: SyntheticClient = SyntheticClient()) : MobileClient by api {
    var generation = "tenant-A"
    override fun mediaGeneration() = generation
}

class ChatAppearanceTest {
    @Test fun historyAllowsEmptyLegacyCharacterWithoutGuessingAnOwnerOrDeliveryTarget() {
        val raw = JSONObject().put("id", id()).put("user_id", id()).put("character_name", "")
        val thread = Thread.decode(raw)
        assertEquals("", thread.character)
        assertEquals(thread, Thread.decode(thread.json(), true))
        assertThrows(ProtocolError::class.java) { Thread.decode(JSONObject(raw.toString()).put("user_id","")) }
        assertThrows(ProtocolError::class.java) { Thread.decode(JSONObject(raw.toString()).put("character_name",123)) }
        assertThrows(ProtocolError::class.java) { Thread.decode(raw.put("context",JSONObject().put("surface","aoidots"))) }
        assertThrows(ProtocolError::class.java) { Thread.decode(raw.put("context",JSONObject().put("surface","chat"))) }
    }

    @Test fun historyRetainsOtherRowsButNeverInfersMissingIdentity() {
        val good = JSONObject().put("id", id()).put("user_id", id()).put("character_name", "")
        val missing = JSONObject(good.toString()).put("user_id", JSONObject.NULL)
        val desk = JSONObject(good.toString()).put("context", JSONObject().put("surface","aoidots"))
        val work = JSONObject(good.toString()).put("context", JSONObject().put("surface","chat"))
        val deleted = JSONObject(good.toString()).put("deleted_at", "2026-01-01")
        val items = mutableListOf<Thread>()
        val page = JSONObject().put("conversations", JSONArray().put(missing).put(desk).put(work).put(good).put(7).put(deleted))
        page.getJSONArray("conversations").put(JSONObject(good.toString())
            .put("participants", JSONArray().put(JSONObject.NULL)))
        assertEquals(3, readHistoryPage(page) { items.add(it) })
        assertEquals(good.getString("id"), items.single().id)
        assertThrows(ProtocolError::class.java) { readHistoryPage(JSONObject()) {} }
    }

    private val owner = id()
    private val build = id()

    private fun candidate(key: String = build) = JSONObject().put("id", key).put("revision", 1)
        .put("model_format", "seethrough-rig").put("status", "ready").put("display_name", id())
    private fun catalog() = JSONObject().put("character_id", owner).put("active_revision", build)
        .put("builds", jsonList(listOf(candidate())))
    private fun playback(revision: Int = 2) = JSONObject().put("character_id", owner).put("build_id", build)
        .put("mode", "conversation-v1").put("manifest_sha256", "b".repeat(64)).put("revision", revision)
        .put("editable", true).put("schema_version", 1)
        .put("effective", JSONObject().put("version", 1)).put("defaults", JSONObject().put("version", 1))

    @Test fun importedAppearancePreservesOptOutAndDoesNotImplicitlyEnableAvatarOrLookup() = runBlocking {
        assertEquals(ChatAppearance(true, false, false), ChatAppearance.read(null))
        assertEquals(ChatAppearance(), ChatAppearance.read(JSONObject().put("avatar","true").put("wave","false")))
        val client = SyntheticClient()
        val saved = ChatAppearance(wave = false, avatar = true, intent = true)
        client.writeLocal(ChatAppearance.KEY, saved.json())
        val store = ChatAppearanceStore(client, this)
        withTimeout(3000) {
            assertEquals(saved, store.state.first { !it.busy }.settings)
            client.diskFull = true
            store.save(ChatAppearance())
            assertEquals(saved, store.state.first { it.error != null }.settings)
        }
        assertTrue(client.log.isEmpty())
    }

    @Test fun onlyCompletedNewRepliesTriggerTheAvatar() {
        val current = ReplyTracker()
        val old = Line("old", "assistant", "再読込", "")
        val rows = listOf(old)
        assertFalse(current.observe(rows, false))
        assertFalse(current.observe(rows + old.copy(id = "b"), true))
        assertTrue(current.observe(rows + old.copy(id = "b"), false))
        assertFalse(current.observe(rows + old.copy(id = "b"), false))
        val rejected = Line.decode(old.copy(id = "c").json().put("metadata", JSONObject().put("cancelled", true)), "room")
        assertFalse(current.observe(listOf(old, rejected), false))
        assertFalse(current.observe(listOf(old, rejected, old.copy(id = "d", text = "")), false))
    }

    @Test fun groupAvatarRequiresTheSpeakerToBelongToTheCurrentConversation() {
        val group = Thread("g", "", "default", "u", group = true, groupCharacters = listOf("a", "b"))
        val response = Line("n", "assistant", "返答", "", speaker = "b", reaction = "surprised")
        val saved = Line.decode(response.json(), group.id)
        assertEquals("b", Room(Thread.decode(group.json(), true), listOf(saved)).avatarSlug())
        assertEquals("surprised", saved.reaction)
        assertNull(Room(group, listOf(saved.copy(speaker = "other"))).avatarSlug())
        assertNull(Room(group).avatarSlug())
        val cancelled = saved.json().put("metadata", JSONObject().put("generation_status","cancelled"))
        assertTrue(Line.decode(cancelled, group.id).failed)
    }

    @Test fun onlyPresentVerifiedFormatsArePlayable() {
        val view = RigCatalog.read(catalog(), owner)
        assertTrue(view.selected!!.playable)
        assertEquals("版1", view.selected!!.title)
        assertFalse(RigCandidate.read(candidate().put("package_available", false)).playable)
        assertFalse(RigCandidate.read(candidate().put("model_format", "legacy-unavailable")).playable)
        assertFalse(RigCandidate.read(candidate().put("status", "queued")).playable)
        assertTrue(runCatching { RigCatalog.read(catalog(), id()) }.exceptionOrNull() is ProtocolError)
    }

    @Test fun playbackChecksRevisionIdentityAndOfflineOwner() = runBlocking {
        val client = RigClient()
        val api = RigApi(client)
        val endpoint = rigPath(owner) + "/builds/" + build + "/playback-settings"
        client.api.read = { path, query ->
            assertEquals(endpoint, path)
            assertEquals("conversation-v1", query["mode"])
            playback()
        }
        val initial = api.playback(owner, build)
        client.api.write = { method, path, body ->
            assertEquals("PATCH", method)
            assertEquals(endpoint, path)
            assertEquals(2L, body!!.getLong("expected_revision"))
            assertEquals("b".repeat(64), body.getString("manifest_sha256"))
            assertEquals(1, body.getJSONObject("settings").getInt("version"))
            playback(3)
        }
        val saved = api.save(initial, JSONObject().put("version", 1))
        client.api.write = { method, _, body ->
            assertEquals("DELETE", method)
            assertFalse(body!!.has("settings"))
            playback(4)
        }
        assertEquals(4L, api.save(saved, null).revision)
        client.api.read = { _, _ -> throw IOException() }
        val offline = api.playback(owner, build)
        assertTrue(offline.offline)
        assertEquals(4L, offline.revision)
        assertTrue(runCatching { api.save(offline, null) }.exceptionOrNull() is DeliveryError)
        client.generation = "tenant-B"
        assertTrue(runCatching { api.playback(owner, build) }.exceptionOrNull() is IOException)
        client.generation = "tenant-A"
        client.api.read = { _, _ -> throw RequestError(403) }
        assertTrue(runCatching { api.playback(owner, build) }.exceptionOrNull() is RequestError)
        client.api.read = { _, _ -> throw IOException() }
        assertTrue(runCatching { api.playback(owner, build) }.exceptionOrNull() is IOException)
        assertTrue(runCatching { Playback.read(playback().put("build_id", id()), owner, build) }.isFailure)
        assertTrue(runCatching { Playback.read(playback().put("editable", false), owner, build).request(null) }.isFailure)
    }

    @Test fun activationNeverOverwritesAConcurrentSelection() = runBlocking {
        val client = RigClient()
        val api = RigApi(client)
        val base = RigCatalog.read(catalog(), owner)
        client.api.read = { _, _ -> catalog().put("active_revision", id()) }
        val error = runCatching { api.activate(base, build) }.exceptionOrNull()
        assertEquals(409, (error as RequestError).status)
        assertFalse(client.api.log.any { it.startsWith("PUT") })
    }

    @Test fun schemaGatesControlsAndKeepsLinkedBoundsOrdered() {
        val schema = PlaybackSchema(JSONObject("""{
            "version":1,"groups":[{"id":"gaze","label":"視線","fields":[
             {"id":"enabled","label":"自動","type":"boolean","parameters":["G"]},
             {"id":"min","label":"最小","type":"number","min":0,"max":20,"step":0.1,"parameters":["G"],"enabledWhen":{"gaze.enabled":true}},
             {"id":"max","label":"最大","type":"number","min":0,"max":20,"step":0.1,"parameters":["G"]}]}],
             "constraints":[{"kind":"ordered","paths":["gaze.min","gaze.max"]}]}"""))
        val initial = JSONObject("""{"version":1,"gaze":{"enabled":true,"min":2,"max":4}}""")
        val caps = JSONObject().put("coreRef","canonical").put("parameters",JSONArray().put("G"))
        val supported = schema.controls(caps)
        assertEquals(3, supported.size)
        assertTrue(schema.controls(JSONObject(caps.toString()).put("coreRef","fixed")).isEmpty())
        val next = schema.update(initial, supported[1], 5.5)
        val changes = schema.patch(initial, next, supported).getJSONObject("gaze")
        assertEquals(5.5, changes.getDouble("max"), 0.01)
        assertFalse(changes.has("enabled"))
        assertEquals(4, initial.getJSONObject("gaze").getInt("max"))
        assertTrue(runCatching { schema.update(initial, supported[1], 30) }.isFailure)
        assertTrue(runCatching { schema.update(initial, supported[1], Double.NaN) }.isFailure)
        assertFalse(supported[1].enabled(schema.update(initial, supported[0], false)))
    }

    @Test fun previewIsOptInDraftScopedAndNeverDispatches() = runBlocking {
        val client = SyntheticClient()
        val conversation = Thread("session", "会話", "c", "u", projectId = "p")
        val review = DraftIntent(conversation, "入力")
        val values = JSONObject("""{"model":"fixture","candidates":[{"id":"a","label":"質問","score":0.4},{"id":"b","label":"依頼","score":0.6}]}""")
        client.write = { _, path, body ->
            assertEquals("/api/chat/intent-candidates", path)
            assertEquals("p", body!!.getString("project_id"))
            assertEquals("session", body.getString("session_id"))
            values
        }
        review.load(client)
        val result = review.select(review.load(client).first())
        val room = Room(conversation, draft = Composer("入力"))
        assertEquals("入力\n\n[意図: 依頼]", result.apply(room))
        assertEquals(1, client.log.size)
        assertTrue(runCatching { result.apply(room.copy(draft = Composer("別の入力"))) }.isFailure)
        assertTrue(runCatching { result.apply(room.copy(direct = true)) }.isFailure)
        values.getJSONArray("candidates").getJSONObject(0).put("label", "無効\n注入")
        assertTrue(runCatching { intentLabels(values) }.isFailure)
    }

    @Test fun backgroundClockWrapsIdleDriftWithoutDriftingRippleAges() {
        val time = WaveTiming(JSONObject("""{"frequencies":[1,2,3,4,5,6,7,8],"driftSlots":[3,5],
            "driftRates":[0.071,0.047],"period":24,"timeScale":0.75}"""))
        val data = FloatArray(8)
        time.fill(1000.0, data)
        assertEquals((750.0 % (2 * PI)).toFloat(), data[0], 0.0001f)
        assertEquals(((750.0 * 0.071) % 24.0).toFloat(), data[3], 0.0001f)
        time.fill(Double.NaN, data)
        assertTrue(data.all { it == 0f })
    }
}

package com.aoitalk.mobile.character

import com.aoitalk.mobile.JsonReply
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.RequestError
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.lang.reflect.Proxy
import java.util.UUID

class CharacterMemoryTest {
    private val actor = UUID.randomUUID().toString()
    private val conversation = UUID.randomUUID().toString()
    private val speaker = Persona(UUID.randomUUID().toString(), "aoi", "葵")
    private val message = UUID.randomUUID().toString()
    private val revision = 4_503_599_627_370_491L
    private val policy = Policy(true, true, mapOf("openness" to 83), setOf("openness"), true, 1200, false, 2)
    private val grants = MutableStateFlow(0L)
    private val online = MutableStateFlow(true)
    private val project = MutableStateFlow<String?>(null)
    private val space = MutableStateFlow<String?>(null)
    private var generation = "current"
    private var owner = actor
    private var server = "https://qa.invalid"

    private fun state(version: Long = 7): JSONObject {
        val source = JSONObject().put("message_id", message).put("revision", revision)
        val memory = JSONObject().put("kind", "memory").put("category", "episodic")
            .put("text", "小さな貝殻を預かった").put("importance", 60).put("confidence", 93)
        val goal = JSONObject().put("kind", "goal").put("id", "return").put("text", "持ち主に返す").put("completed", false)
        val item = JSONObject(source.toString()).put("changes", JSONArray().put(memory).put(goal))
            .put("role", "assistant").put("visible", true).put("forgotten", false).put("pinned", false)
            .put("versions", 2).put("generation", version).put("created_at", "2026-12-13T12:11:49Z")
        val subject = JSONObject().put("character_id", speaker.id).put("session_id", conversation)
            .put("owner_id", actor).put("group", false).put("slug", speaker.slug).put("name", speaker.name)
        val scope = JSONObject().put("owner_id", actor).put("conversation_id", conversation).put("branch_id", "branch")
        val projected = JSONObject().put("traits", JSONObject()).put("emotions", JSONObject().put("joy", 12.5))
            .put("relationships", JSONObject()).put("development", JSONArray()).put("reflections", JSONArray())
            .put("beliefs", JSONArray()).put("goals", JSONObject().put("return", JSONObject().put("change", goal).put("source", source)))
            .put("memories", JSONArray().put(JSONObject(memory.toString()).put("source", source)))
            .put("mood", 13.2)
        val projection = JSONObject().put("scope", scope).put("character_id", speaker.id).put("state", projected)
            .put("visible_message_ids", JSONArray().put(message)).put("notes", "参照用の背景")
        return JSONObject().put("generation", version).put("policy", policy.encode(false))
            .put("character", subject).put("sources", JSONArray().put(item)).put("analysis_status", "idle")
            .put("projection", projection)
    }

    private fun decode(raw: JSONObject = state()) = decodeState(raw, actor, conversation, speaker)

    private fun fake(request: (String, Array<out Any?>) -> JsonReply): MobileClient =
        Proxy.newProxyInstance(javaClass.classLoader, arrayOf(MobileClient::class.java)) { _, method, parameters ->
            when (method.name) {
                "getUserId" -> owner
                "getScope" -> actor
                "getServer" -> server
                "getOnline" -> online
                "getPermissionRevision" -> grants
                "getProjectId" -> project
                "getSpaceId" -> space
                "mediaGeneration" -> generation
                "send", "get" -> request(method.name, parameters ?: emptyArray())
                else -> error("Unexpected storage or client call: " + method.name)
            }
        } as MobileClient

    @Test fun actorOnlySessionListPreservesTheServerCursorAndRejectsUnrelatedRows() {
        fun row(user: String = actor) = JSONObject().put("id", UUID.randomUUID().toString()).put("user_id", user)
            .put("title", "会話").put("character_name", "aoi").put("project_id", "scope")
        val visible = row()
        val records = JSONArray().put(row("other")).put(row().put("local", true)).put(visible)
            .put(row().put("deleted_at", "time")).put(row().put("context", JSONObject().put("surface", "aoidots")))
            .put(row().put("context", JSONObject().put("surface", "chat")))
            .put(row().put("project_id", "foreign"))
        val data = JSONObject().put("success", true).put("has_more", true).put("next_offset", 50)
            .put("conversations", records)
        val page = decodeConversations(data, actor, "scope", 0)
        assertEquals(listOf(visible.getString("id")), page.items.map { it.id })
        assertEquals(50, page.next)
        assertThrows(ProtocolError::class.java) { decodeConversations(data, actor, null, 50) }
    }

    @Test fun aNameNeverSelectsAnActorAndSlugAmbiguityRequiresAChoice() {
        val other = Persona(UUID.randomUUID().toString(), "second", "葵")
        val rows = listOf(speaker, other)
        assertNull(preselect(rows, null))
        assertNull(preselect(rows, "葵"))
        assertEquals(speaker, preselect(rows, speaker.id))
        assertEquals(other, preselect(rows, "second"))
        assertNull(preselect(listOf(speaker, other.copy(slug = "aoi")), "aoi"))
    }

    @Test fun ownerSessionAndCharacterAreBoundOnBothSubjectAndProjection() {
        for (key in listOf("owner_id", "session_id", "character_id", "slug")) {
            val data = state()
            data.getJSONObject("character").put(key, UUID.randomUUID().toString())
            assertEquals(403, assertThrows(RequestError::class.java) { decode(data) }.status)
        }
        val previous = state()
        previous.getJSONObject("projection").getJSONObject("scope").put("conversation_id", "other")
        assertEquals(403, assertThrows(RequestError::class.java) { decode(previous) }.status)
        val dropped = state()
        dropped.getJSONObject("projection").getJSONObject("state").getJSONArray("memories")
            .getJSONObject(0).getJSONObject("source").put("revision", 7)
        assertThrows(ProtocolError::class.java) { decode(dropped) }
    }

    @Test fun disabledCharacterHasNoProjectionOrSourcesAndCanBeEnabledWithGenerationZero() {
        val data = state().put("policy", policy.copy(enabled = false).encode(false)).put("generation", 0)
        assertThrows(ProtocolError::class.java) { decode(data) }
        val disabled = decode(data.put("projection", JSONObject.NULL).put("sources", JSONArray()))
        assertNull(disabled.state)
        assertTrue(disabled.origins.isEmpty())
        assertThrows(IllegalArgumentException::class.java) { disabled.encode(Change.Analyze) }
        val body = disabled.encode(Change.Settings(policy))
        assertEquals(0, body.getLong("generation"))
        assertEquals(2, body.length())
        assertTrue(body.getJSONObject("policy").getBoolean("enabled"))
        assertFalse(body.has("owner_id"))
    }

    @Test fun sourceCorrectionsAreBoundToTheExactObjectsAndPreserveUneditedEvidence() {
        val state = decode()
        val before = state.origins.single()
        val corrected = before.corrected(0, "訂正済み", "social", 95, 77)
        val wire = state.encode(Change.Replace(before, corrected))
        assertEquals(state.generation, wire.getLong("generation"))
        val update = wire.getJSONObject("observation")
        assertEquals(message, update.getString("message_id"))
        assertEquals(revision, update.getLong("revision"))
        assertEquals(3, update.length())
        val changes = update.getJSONArray("changes")
        assertEquals(2, changes.length())
        assertEquals("訂正済み", changes.getJSONObject(0).getString("text"))
        assertEquals("持ち主に返す", changes.getJSONObject(1).getString("text"))
        assertEquals("小さな貝殻を預かった", before.changes[0].getString("text"))
        assertFalse(before.changes[1].getBoolean("completed"))
        assertTrue(before.toggleGoal(1)[1].getBoolean("completed"))
        assertThrows(ProtocolError::class.java) { state.encode(Change.Pin(before.copy())) }
        assertThrows(IllegalArgumentException::class.java) { before.corrected(0, "訂正", "social", 120, 77) }
        assertThrows(IllegalArgumentException::class.java) { before.corrected(0, "文".repeat(1500), "social", 90, 77) }
        assertEquals(3, before.corrected(2, "追加", "semantic", 99, 99).size)
    }

    @Test fun hiddenSourcesCannotBeEditedAndOnlyExplicitlyForgottenSourcesAreRestorable() {
        val original = decode()
        val before = original.origins.single()
        assertTrue(original.encode(Change.Pin(before)).getJSONObject("observation").getBoolean("pinned"))
        assertTrue(original.encode(Change.Forget(before)).getJSONObject("observation").getBoolean("forgotten"))
        val data = state()
        val hidden = data.getJSONArray("sources").getJSONObject(0).put("visible", false).put("forgotten", true)
        assertThrows(ProtocolError::class.java) { decode(data) }
        hidden.put("changes", JSONArray())
        val projection = data.getJSONObject("projection").put("visible_message_ids", JSONArray()).put("notes", "")
        projection.getJSONObject("state").put("memories", JSONArray()).put("goals", JSONObject())
        val result = decode(data)
        val source = result.origins.single()
        assertFalse(source.editable)
        assertThrows(IllegalArgumentException::class.java) { result.encode(Change.Pin(source)) }
        assertFalse(result.encode(Change.Forget(source)).getJSONObject("observation").getBoolean("forgotten"))
        hidden.put("forgotten", false)
        val stale = decode(data)
        assertThrows(IllegalArgumentException::class.java) { stale.encode(Change.Forget(stale.origins.single())) }
    }

    @Test fun velliumPolicyFieldsSurviveAMobileSaveAndItsStateIsSummarized() {
        val data = state()
        data.getJSONObject("policy").put("engine", "vellium").put("analysis_model", "")
            .put("vellium", JSONObject().put("chatMode", "rp")).put("tools", JSONObject().put("allowed", true))
        val view = JSONObject()
            .put("state", JSONObject()
                .put("emotions", JSONObject().put("mood", 0.25).put("values", JSONObject().put("joy", 0.5).put("stress", -0.2)))
                .put("relationships", JSONArray().put(JSONObject().put("target", "user").put("targetName", "あなた")
                    .put("interactions", 3).put("effective", JSONObject().put("trust", 0.6))))
                .put("development", JSONObject().put("effective", JSONObject().put("openness", 0.83))
                    .put("notes", JSONArray().put(JSONObject().put("note", "少し打ち解けた"))))
                .put("moodSummary", "穏やか"))
            .put("salient", JSONArray().put(JSONObject().put("key", "joy").put("value", 0.5)))
            .put("profile", JSONObject().put("traits", JSONObject().put("openness", 0.8)).put("lockedTraits", JSONArray().put("openness")))
            .put("context", JSONObject().put("text", "背景").put("usedTokens", 42).put("includedMemoryIds", JSONArray().put("m1")))
            .put("data", JSONObject()
                .put("memories", JSONArray().put(JSONObject().put("id", "m1").put("content", "貝殻を預かった")
                    .put("importance", 0.7).put("confidence", 0.9).put("pinned", true).put("anchorMessageId", message)))
                .put("beliefs", JSONArray()).put("goals", JSONArray().put(JSONObject().put("id", "g").put("title", "返す")
                    .put("priority", 0.4).put("anchorMessageId", message)))
                .put("events", JSONArray().put(JSONObject().put("kind", "emotion").put("reason", "喜んだ")
                    .put("reverted", false).put("position", 1).put("seq", 0).put("anchorMessageId", message)))
                .put("done", JSONArray().put(message)))
        data.getJSONObject("projection").put("vellium", view)
        val decoded = decode(data)
        assertEquals("vellium", decoded.engine)
        assertNotNull(decoded.vellium)
        // The server replaces the whole policy: a mobile save must not reset the engine or its settings.
        val sent = decoded.encode(Change.Settings(decoded.policy.copy(budget = 900))).getJSONObject("policy")
        assertEquals("vellium", sent.getString("engine"))
        assertEquals("rp", sent.getJSONObject("vellium").getString("chatMode"))
        assertTrue(sent.getJSONObject("tools").getBoolean("allowed"))
        assertEquals(900, sent.getInt("budget_chars"))

        val summary = VelliumSummary.decode(decoded.vellium!!)
        assertEquals(1, summary.analyzed)
        assertEquals(25, summary.mood)
        assertEquals(listOf("joy" to 50), summary.salient)
        assertEquals(setOf("joy" to 50, "stress" to -20), summary.emotions.toSet())
        assertEquals(listOf("openness" to 83), summary.traits)
        assertEquals(setOf("openness"), summary.locked)
        assertEquals("あなた", summary.relations.single().name)
        assertTrue(summary.memories.single().tags.contains("背景文に採用"))
        assertEquals(message, summary.memories.single().anchor)
        assertEquals("目標　優先度 40", summary.goals.single().label)
        assertEquals(42, summary.contextTokens)
        assertTrue(summary.history.single().label.contains("感情"))

        // A classic chat has no Vellium view even when the field is present.
        val classic = state()
        classic.getJSONObject("projection").put("vellium", view)
        assertNull(decode(classic).vellium)
        assertEquals("classic", decode(classic).engine)
    }

    @Test fun strictPolicyRoundTripAndGroupOnlyAttendance() {
        assertEquals(policy, Policy.decode(policy.encode(false), false))
        val absent = policy.copy(present = false)
        assertEquals(absent, Policy.decode(absent.encode(true), true))
        assertThrows(IllegalArgumentException::class.java) { absent.encode(false) }
        assertThrows(IllegalArgumentException::class.java) { policy.copy(interval = 0).encode(false) }
        assertThrows(IllegalArgumentException::class.java) { policy.copy(budget = 8193).encode(false) }
        assertThrows(ProtocolError::class.java) { Policy.decode(policy.encode(false).put("enabled", 1), false) }
        assertThrows(ProtocolError::class.java) { decode(state().put("generation", 7.2)) }
    }

    @Test fun noCacheReadsAndExactlyOneRequestPerExplicitAction() = runBlocking<Unit> {
        var calls = 0
        val engine = Engine(fake { method, args ->
            calls++
            val path = "/api/conversations/$conversation/character-engine/" + speaker.id
            when (calls) {
                1 -> {
                    assertEquals("get", method)
                    assertEquals(path, args[0])
                    assertEquals(false, args[2])
                    JsonReply(state())
                }
                2 -> {
                    assertEquals("send", method)
                    assertEquals("PUT", args[0])
                    assertEquals(path, args[1])
                    assertEquals(7L, (args[2] as JSONObject).getLong("generation"))
                    JsonReply(state(8))
                }
                3 -> {
                    assertEquals("POST", args[0])
                    assertEquals("$path/analysis", args[1])
                    val body = args[2] as JSONObject
                    assertEquals(1, body.length())
                    assertEquals(8L, body.getLong("generation"))
                    JsonReply(state(10))
                }
                else -> error("Unexpected retry")
            }
        })
        val first = engine.read(conversation, speaker)
        val next = engine.apply(first, Change.Settings(policy))
        assertEquals(10L, engine.apply(next, Change.Analyze).generation)
        assertEquals(3, calls)
    }

    @Test fun revokedOrMixedSessionResponsesAreNeverExposed() {
        fun denied(block: () -> JsonReply) {
            val engine = Engine(fake { _, _ -> block() })
            assertEquals(403, assertThrows(RequestError::class.java) {
                runBlocking { engine.read(conversation, speaker) }
            }.status)
        }
        denied { JsonReply(state(), offline = true) }
        denied { grants.value++; JsonReply(state()) }
        denied { generation = "renewed"; JsonReply(state()) }
        denied { space.value = "other"; JsonReply(state()) }
        denied { project.value = "other"; JsonReply(state()) }
        denied { owner = "other"; JsonReply(state()) }
        owner = actor
        denied { server = "https://other.invalid"; JsonReply(state()) }
        denied { online.value = false; JsonReply(state()) }
    }

    @Test fun staleMutationResponseProducesConflictWithoutReplaying() {
        var calls = 0
        val engine = Engine(fake { _, _ -> calls++; JsonReply(state(7)) })
        val before = decode()
        assertEquals(409, assertThrows(RequestError::class.java) {
            runBlocking { engine.apply(before, Change.Settings(policy)) }
        }.status)
        assertEquals(1, calls)
    }
}

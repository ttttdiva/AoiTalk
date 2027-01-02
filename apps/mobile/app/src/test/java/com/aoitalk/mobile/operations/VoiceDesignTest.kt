package com.aoitalk.mobile.operations

import com.aoitalk.mobile.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.lang.reflect.Proxy

class VoiceDesignTest {
    private val valid = DesignDraft("高く明るく", "ゆっくり", "こんばんは", 101, 3)
    private val path = "/api/characters/manage/demo"
    private val samples = "$path/voice-assets/preview"

    @Test fun binaryPostsAllowOnlyTheCharacterPreviewEndpoints() {
        assertEquals(16 * 1024 * 1024, voicePreviewLimit(samples))
        assertEquals(64 * 1024 * 1024, voicePreviewLimit("$path/voice-assets/drama3/preview"))
        for (input in listOf(
            "/api/characters/manage/../voice-assets/preview", "$path/voice-assets/drama3",
            "$samples/extra", "$samples?token=x", "$samples#fragment", "$samples/",
            "https://other.invalid$samples", "/api/characters/manage/a%2Fb/voice-assets/preview",
            "$path/voice-assets/other/preview", "/api/characters/manage//voice-assets/preview",
        )) assertThrows(IllegalArgumentException::class.java) { voicePreviewLimit(input) }
    }

    @Test fun templateAndSequenceRespectTheSharedLimits() {
        val edge = valid.copy(voice = "あ".repeat(1000), style = "", text = "音".repeat(1000),
            seed = Int.MAX_VALUE - 7, count = 8)
        assertTrue(edge.valid)
        assertEquals(Int.MAX_VALUE, edge.preview(7).getInt("seed"))
        for (draft in listOf(
            valid.copy(voice = "  "), valid.copy(text = "\n"), valid.copy(text = "a".repeat(1001)),
            valid.copy(style = "a".repeat(1001)), valid.copy(voice = "a".repeat(1001)),
            valid.copy(seed = null), valid.copy(seed = -1), valid.copy(seed = Int.MAX_VALUE),
            valid.copy(count = 0), valid.copy(count = 9), valid.copy(count = null),
        )) {
            assertFalse(draft.valid)
            assertThrows(IllegalArgumentException::class.java) { draft.preview(0) }
        }
        assertThrows(IllegalArgumentException::class.java) { edge.preview(8) }
    }

    private class Fixture {
        val online = MutableStateFlow(true)
        val revision = MutableStateFlow(0L)
        var actor = "actor"
        var scope = "endpoint.owner"
        var voice = true
        var profile = "personal"
        var disabled = false
        var afterPreview: () -> Unit = {}
        var bytes = "RIFF1234WAVEdata".toByteArray()
        val posts = mutableListOf<JSONObject>()
        val writes = mutableListOf<JSONObject>()
        val row = JSONObject("""{"id":"demo","name":"声","voice_engine":"drama3_tts",
            "voice_parameters":{"irodori_reference_assets":[{"id":"r"}],"drama3_reference_assets":[{"id":"d"}],
            "seed":14,"drama3_model":"drama3-small","extra":"keep"}}""")
        private val client = Proxy.newProxyInstance(MobileClient::class.java.classLoader,
            arrayOf(MobileClient::class.java)) { _, method, args ->
            when (method.name) {
                "getOnline" -> online
                "getPermissionRevision" -> revision
                "getUserId" -> actor
                "getScope" -> scope
                "get" -> when (args[0]) {
                    "/api/capabilities" -> JsonReply(JSONObject().put("profile", profile)
                        .put("features", JSONObject().put("tts_output", voice))
                        .put("user", JSONObject().put("id", actor)), offline = disabled)
                    "/api/characters/manage/demo" -> JsonReply(JSONObject().put("success", true)
                        .put("character", JSONObject(row.toString())))
                    else -> error("unexpected GET")
                }
                "postMediaBytes" -> {
                    assertEquals("/api/characters/manage/demo/voice-assets/preview", args[0])
                    assertEquals(16 * 1024 * 1024, args[2])
                    posts.add(args[1] as JSONObject)
                    afterPreview()
                    bytes
                }
                "send" -> {
                    assertEquals("PUT", args[0])
                    assertEquals("/api/characters/manage/demo", args[1])
                    val request = args[2] as JSONObject
                    writes.add(request)
                    val saved = JSONObject(row.toString())
                    for (name in request.keys()) saved.put(name, request.get(name))
                    JsonReply(JSONObject().put("success", true).put("character", saved))
                }
                else -> error("unexpected access " + method.name)
            }
        } as MobileClient
        val session = DesignSession(client, "demo")
    }

    @Test fun auditionsDoNotSaveAndSelectionLeavesOtherVoiceSettingsIntact() = runBlocking<Unit> {
        val fixture = Fixture()
        val initial = fixture.session.verify()
        val takes = mutableListOf<DesignTake>()
        fixture.session.generate(valid, {}, { takes.add(it) })
        assertEquals(listOf(101, 102, 103), takes.map { it.seed })
        assertTrue(fixture.writes.isEmpty())
        for (post in fixture.posts) {
            assertEquals("v5-small", post.getString("irodori_model"))
            assertEquals(0, post.getJSONArray("reference_asset_ids").length())
            assertEquals(valid.text, post.getString("text"))
        }
        val saved = fixture.session.save(initial, takes[1])
        assertEquals("irodori_tts", saved.getString("voice_engine"))
        val parameters = saved.getJSONObject("voice_parameters")
        assertEquals(102, parameters.getInt("seed"))
        assertTrue(parameters.getBoolean("no_ref"))
        assertEquals("keep", parameters.getString("extra"))
        assertEquals("drama3-small", parameters.getString("drama3_model"))
        for (field in listOf("drama3_reference_assets", "irodori_reference_assets"))
            assertEquals(1, parameters.getJSONArray(field).length())
        assertEquals(14, initial.getJSONObject("voice_parameters").getInt("seed"))
        assertEquals(1, fixture.writes.size)
        assertFalse(parameters.has("text"))
    }

    @Test fun unconfirmedIdentityOrDisabledSpeechNeverSubmitsAnAudition() {
        for (deny in listOf<Fixture.() -> Unit>(
            { online.value = false }, { revision.value++ }, { actor = "other" },
            { scope = "different" }, { voice = false }, { profile = "enterprise" }, { disabled = true },
            { row.put("shared_link", JSONObject().put("managed_by_other_user", true)) },
        )) {
            val f = Fixture().apply(deny)
            assertThrows(RequestError::class.java) { runBlocking { f.session.generate(valid, {}, {}) } }
            assertTrue(f.posts.isEmpty())
            assertTrue(f.writes.isEmpty())
        }
    }

    @Test fun revocationOrInvalidAudioEndsTheBatchWithoutRetryOrExposure() {
        for (malformed in listOf(false, true)) {
            val f = Fixture()
            if (malformed) f.bytes = "not a valid voice".toByteArray() else f.afterPreview = { f.revision.value++ }
            val failure = runCatching { runBlocking { f.session.generate(valid, {}, { fail("late result") }) } }.exceptionOrNull()
            assertTrue(if (malformed) failure is ProtocolError else failure is RequestError)
            assertEquals(1, f.posts.size)
            assertTrue(f.writes.isEmpty())
        }
    }

    @Test fun overwritingAChangedVoiceRequiresReloadingIt() {
        val f = Fixture()
        val initial = runBlocking { f.session.verify() }
        f.row.getJSONObject("voice_parameters").put("seed", 72)
        val take = DesignTake(1, "低め", "静か", f.bytes)
        val failure = assertThrows(RequestError::class.java) { runBlocking { f.session.save(initial, take) } }
        assertEquals(409, failure.status)
        assertTrue(f.writes.isEmpty())
    }
}

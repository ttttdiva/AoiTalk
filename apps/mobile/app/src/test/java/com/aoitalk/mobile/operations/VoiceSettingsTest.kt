package com.aoitalk.mobile.operations

import com.aoitalk.mobile.*
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class VoiceSettingsTest {
    private val references = voiceList(JSONObject("""{
        "success":true,"total_duration_seconds":7,"max_duration_seconds":120,"assets":[
        {"id":"a","duration_seconds":3,"transcript":"  こんにちは。\n"},
        {"id":"b","duration_seconds":4,"transcript":"さようなら。"}]}"""))

    @Test fun personal_voice_requires_confirmed_identity_and_output_feature() {
        val payload = JSONObject("""{"user":{"id":"u"},"features":{"tts_output":true},"profile":"personal"}""")
        assertTrue(characterFeatures(JsonReply(payload), "u").voice)
        assertThrows(RequestError::class.java) { characterFeatures(JsonReply(payload), "v") }
        assertThrows(RequestError::class.java) { characterFeatures(JsonReply(payload, offline = true), "u") }
        assertFalse(characterFeatures(JsonReply(payload.put("profile", "enterprise")), "u").voice)
        payload.getJSONObject("features").put("tts_output", false)
        assertFalse(characterFeatures(JsonReply(payload.put("profile", "personal")), "u").voice)
    }

    @Test fun another_character_or_unverified_profile_is_blocked() {
        val row = JSONObject().put("id", "c").put("name", "なぎ")
        val result = JsonReply(JSONObject().put("success", true).put("character", row))
        assertSame(row, checkedVoiceCharacter(result, "c", "u"))
        assertThrows(RequestError::class.java) { checkedVoiceCharacter(result, "other", "u") }
        row.put("shared_character_id", "shared")
        assertThrows(RequestError::class.java) { checkedVoiceCharacter(result, "c", "u") }
        row.put("shared_profile_snapshot", JSONObject().put("owner_user_id", "other"))
        assertThrows(RequestError::class.java) { checkedVoiceCharacter(result, "c", "u") }
    }

    @Test fun preview_uses_ids_or_server_voice_and_never_sends_recordings() {
        val draft = VoiceDraft(model = "drama3-q5_k", temperature = "0.5", seed = "9007199254740991",
            topK = "4097", topP = "1")
        val preview = draft.preview("  試聴。", "request", references)
        assertEquals("none", preview.getString("voice"))
        assertEquals("  試聴。", preview.getString("text"))
        assertEquals(listOf("a", "b"), preview.strings("reference_asset_ids"))
        assertEquals(9007199254740991L, preview.getLong("seed"))
        assertFalse(preview.toString().contains("こんにちは"))
        val fixed = draft.copy(fixed = true, file = "D:\\speech\\voice.voice.gguf").preview("声", "id", references)
        assertEquals(0, fixed.getJSONArray("reference_asset_ids").length())
        assertFalse(fixed.has("drama3_reference_assets"))
        assertEquals(listOf("b", "a"), references.reordered(0, 1))
        assertEquals("  こんにちは。\n", references.rows[0].transcript)
    }

    @Test fun save_updates_only_drama_fields_without_echoing_server_owned_references() {
        val original = JSONObject().put("voice_parameters", JSONObject().put("irodori", "keep")
            .put("drama3_seed", 5).put("drama3_reference_assets", JSONArray().put(JSONObject().put("path", "private"))))
        val draft = VoiceDraft(model = "drama3-q4_k", emotion = "[明るく]")
        val saved = draft.save(original)
        val parameters = saved.getJSONObject("voice_parameters")
        assertEquals("keep", parameters.getString("irodori"))
        assertFalse(parameters.has("drama3_seed"))
        assertFalse(parameters.has("drama3_reference_assets"))
        assertEquals("[明るく]", parameters.getString("drama3_emotion"))
        assertTrue(draft.matches(saved))
        assertTrue(original.toString().contains("private"))
        assertFalse(saved.toString().contains("private"))
    }

    @Test fun requires_consent_exact_transcript_and_safe_server_paths() {
        val raw = "  一行。\n二行。 "
        assertEquals(raw, voiceUploadFields("test.wav", raw, true)["transcript"])
        assertThrows(IllegalArgumentException::class.java) { voiceUploadFields("test.wav", raw, false) }
        assertThrows(IllegalArgumentException::class.java) { voiceUploadFields("test.wav", "  ", true) }
        val input = VoiceDraft(fixed = true)
        for (file in listOf("content://sample.voice.gguf", "file:///a.voice.gguf", "../voice.voice.gguf",
            "/tmp/../a.voice.gguf", "https://example.invalid/a.voice.gguf", "/a.wav"))
            assertNotNull(input.copy(file = file).error())
        assertNotNull(VoiceDraft(topP = "0").error())
        assertNotNull(VoiceDraft(topK = "4098").error())
        assertNotNull(VoiceDraft(seed = "9007199254740992").error())
        assertNotNull(VoiceDraft(temperature = "NaN").error())
        assertNotNull(VoiceDraft(model = "unknown").error())
    }

    @Test fun v2_model_is_selectable_and_older_models_stay_the_same() {
        assertEquals(listOf("drama3-small" to "Small", "drama3-q4_k" to "Q4_K", "drama3-q5_k" to "Q5_K"),
            voiceModels.dropLast(1))
        assertEquals(DRAMA_V2 to "v2", voiceModels.last())
        val draft = VoiceDraft(model = DRAMA_V2, emotion = "[cheerful]")
        assertNull(draft.error())
        val saved = draft.save(JSONObject())
        val parameters = saved.getJSONObject("voice_parameters")
        assertEquals(DRAMA_V2, parameters.getString("drama3_model"))
        assertEquals("[cheerful]", parameters.getString("drama3_emotion"))
        assertTrue(draft.matches(saved))
    }
}

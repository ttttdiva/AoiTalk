package com.aoitalk.mobile.operations

import com.aoitalk.mobile.*
import org.json.JSONArray
import org.json.JSONObject

internal const val DRAMA = "drama3_tts"
internal const val DRAMA_V2 = "drama3-v2-q4_k"
internal val voiceModels = listOf("drama3-small" to "Small", "drama3-q4_k" to "Q4_K",
    "drama3-q5_k" to "Q5_K", DRAMA_V2 to "v2")

private const val REFERENCES = "drama3_reference_assets"
private val scalarKeys = listOf("model", "voice", "emotion", "seed", "temperature", "top_k", "top_p")

internal data class CharacterFeatures(val personal: Boolean, val voice: Boolean)
internal fun characterFeatures(reply: JsonReply, userId: String): CharacterFeatures {
    val data = reply.obj()
    if (reply.offline || userId.isBlank() || data.optJSONObject("user")?.stringOrNull("id") != userId)
        throw RequestError(403)
    val personal = data.opt("profile") == "personal"
    return CharacterFeatures(personal, personal && data.optJSONObject("features")?.opt("tts_output") == true)
}

internal fun checkedVoiceCharacter(reply: JsonReply, id: String, userId: String): JSONObject {
    val info = reply.obj()
    if (id.isBlank() || userId.isBlank() || reply.offline || !info.flag("success")) throw ProtocolError()
    val row = info.getJSONObject("character")
    if (row.required("id") != id || row.optJSONObject("shared_link")?.opt("managed_by_other_user") == true)
        throw RequestError(403)
    row.required("name")
    val owner = row.optJSONObject("shared_profile_snapshot")?.stringOrNull("owner_user_id")
    if (owner != null && owner != userId) throw RequestError(403)
    if (row.stringOrNull("shared_character_id") != null && owner == null &&
        row.optJSONObject("shared_link")?.opt("managed_by_other_user") != false) throw RequestError(403)
    if (!row.isNull("voice_parameters") && row.optJSONObject("voice_parameters") == null) throw ProtocolError()
    return row
}

internal data class VoiceReference(val id: String, val name: String, val transcript: String, val seconds: Double)
internal data class VoiceList(val rows: List<VoiceReference>, val seconds: Double, val maximum: Double) {
    val canAdd: Boolean get() = rows.size < 32 && seconds < maximum
    fun reordered(at: Int, offset: Int): List<String> {
        require(offset == 1 || offset == -1)
        val ids = rows.map { it.id }.toMutableList()
        require(at in ids.indices && at + offset in ids.indices)
        ids.add(at + offset, ids.removeAt(at))
        return ids
    }
}

internal fun voiceList(data: JSONObject): VoiceList {
    if (!data.flag("success")) throw ProtocolError()
    val rows = data.getJSONArray("assets").objects().mapIndexed { index, asset ->
        val duration = asset.getDouble("duration_seconds")
        if (!duration.isFinite() || duration < 0) throw ProtocolError()
        val id = asset.required("id")
        segment(id)
        VoiceReference(id, asset.label("display_name", "name").ifBlank { "音声 " + (index + 1) },
            asset.required("transcript"), duration)
    }
    val total = data.getDouble("total_duration_seconds")
    val max = data.getDouble("max_duration_seconds")
    if (rows.size > 32 || rows.distinctBy { it.id }.size != rows.size ||
        !total.isFinite() || total < 0 || !max.isFinite() || max <= 0) throw ProtocolError()
    return VoiceList(rows, total, max)
}

internal fun voiceUploadFields(name: String, transcript: String, consent: Boolean): Map<String, String> {
    require(consent && transcript.isNotBlank())
    val clean = name.substringAfterLast('/').substringAfterLast('\\').filterNot { it.isISOControl() }
    require(clean.endsWith(".wav", true))
    return mapOf("transcript" to transcript, "display_name" to clean.dropLast(4).trim().take(200).ifBlank { "参照音声" })
}

/** All values are scoped to a single character. Never persist a picked URI or client-side asset list. */
internal data class VoiceDraft(
    val model: String = "drama3-small", val fixed: Boolean = false, val file: String = "",
    val emotion: String = "", val seed: String = "", val temperature: String = "",
    val topK: String = "", val topP: String = "",
) {
    companion object {
        fun read(character: JSONObject): VoiceDraft {
            val p = character.optJSONObject("voice_parameters") ?: JSONObject()
            fun value(key: String) = p.opt("drama3_" + key)?.takeUnless { it == JSONObject.NULL }?.toString().orEmpty()
            val path = value("voice").trim().takeUnless { it.equals("none", true) }.orEmpty()
            return VoiceDraft(value("model").ifBlank { "drama3-small" }, path.isNotBlank(), path, value("emotion"),
                value("seed"), value("temperature"), value("top_k"), value("top_p"))
        }
    }

    fun error(): String? {
        if (voiceModels.none { it.first == model }) return "モデルを選択してください。"
        val path = file.trim()
        val absolute = (path.startsWith('/') && !path.startsWith("//")) ||
            Regex("""^[A-Za-z]:[/\\]""").containsMatchIn(path) || Regex("""^\\\\[^\\/]+\\[^\\/]+\\""").containsMatchIn(path)
        if (fixed && (!absolute || !path.endsWith(".voice.gguf", true) || path.length > 1000 ||
            path.any { it.isISOControl() } || path.split('/', '\\').any { it == ".." }))
            return "サーバーにある .voice.gguf の絶対パスを入力してください。"
        if (emotion.length > 1000) return "感情タグは1,000文字以内で入力してください。"
        if (seed.isNotBlank() && seed.trim().toLongOrNull()?.let { it in 0..9007199254740991L } != true)
            return "シードは0～9,007,199,254,740,991の整数です。"
        if (temperature.isNotBlank() && temperature.trim().toDoubleOrNull()?.let { it.isFinite() && it > 0 } != true)
            return "Temperatureは0より大きい数値です。"
        if (topK.isNotBlank() && topK.trim().toIntOrNull()?.let { it in 1..4097 } != true)
            return "Top Kは1～4,097の整数です。"
        if (topP.isNotBlank() && topP.trim().toDoubleOrNull()?.let { it > 0 && it <= 1 } != true)
            return "Top Pは0より大きく1以下の数値です。"
        return null
    }

    private fun settings(): JSONObject {
        require(error() == null)
        return JSONObject().put("model", model).put("voice", if (fixed) file.trim() else "none").apply {
            if (emotion.isNotBlank()) put("emotion", emotion)
            if (seed.isNotBlank()) put("seed", seed.trim().toLong())
            if (temperature.isNotBlank()) put("temperature", temperature.trim().toDouble())
            if (topK.isNotBlank()) put("top_k", topK.trim().toInt())
            if (topP.isNotBlank()) put("top_p", topP.trim().toDouble())
        }
    }

    fun matches(character: JSONObject): Boolean = settings().toString() == read(character).settings().toString()

    fun save(current: JSONObject): JSONObject {
        val parameters = JSONObject(current.optJSONObject("voice_parameters")?.toString() ?: "{}")
        parameters.remove(REFERENCES) // The service reprojects this key from the locked row.
        val values = settings()
        for (key in scalarKeys) {
            val field = "drama3_" + key
            if (values.has(key)) parameters.put(field, values.get(key)) else parameters.remove(field)
        }
        return JSONObject().put("voice_engine", DRAMA).put("voice_parameters", parameters)
    }

    fun preview(text: String, request: String, references: VoiceList): JSONObject {
        require(text.isNotBlank() && text.length <= 20000 && request.isNotBlank() && request.length <= 128)
        val ids = if (fixed) emptyList() else references.rows.map { it.id }
        require(ids.size <= 32 && ids.toSet().size == ids.size)
        return settings().put("request_id", request).put("text", text)
            .put("response_format", "wav").put("reference_asset_ids", JSONArray(ids))
    }
}

internal class VoiceSession(private val client: MobileClient, val id: String) {
    private val character = "/api/characters/manage/" + segment(id)
    val base = character + "/voice-assets/drama3"
    val actor = client.userId
    val scope = client.scope

    suspend fun verify(): JSONObject {
        if (!client.online.value || client.userId != actor || client.scope != scope) throw RequestError(401)
        if (!characterFeatures(client.get("/api/capabilities"), actor).voice) throw RequestError(403)
        return checkedVoiceCharacter(client.get(character), id, actor)
    }

    suspend fun references() = voiceList(client.get(base).obj())

    suspend fun save(initial: JSONObject, draft: VoiceDraft): JSONObject {
        val latest = verify()
        if (VoiceDraft.read(initial) != VoiceDraft.read(latest) || initial.opt("voice_engine") != latest.opt("voice_engine"))
            throw RequestError(409)
        val updated = checkedVoiceCharacter(client.send("PUT", character, draft.save(latest)), id, actor)
        if (updated.opt("voice_engine") != DRAMA || !draft.matches(updated)) throw ProtocolError()
        return updated
    }
}

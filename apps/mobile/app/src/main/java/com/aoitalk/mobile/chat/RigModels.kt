package com.aoitalk.mobile.chat

import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.RequestError
import com.aoitalk.mobile.segment
import com.aoitalk.mobile.stringOrNull
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.IOException
import java.util.UUID

internal fun rigPath(character: String) = "/api/characters/manage/" + segment(character) + "/rig"
private val sha256 = Regex("^[0-9a-f]{64}$")
private fun String.identifier(): String {
    if (!runCatching { UUID.fromString(this).toString().equals(this, ignoreCase = true) }.getOrDefault(false)) throw ProtocolError()
    return this
}

internal data class RigCandidate(
    val id: String,
    val revision: Int,
    val title: String,
    val status: String,
    val format: String,
    val production: Boolean,
    val missing: Boolean,
    val capabilities: JSONObject,
) {
    val supported get() = format == "seethrough-rig"
    val playable get() = supported && status == "ready" && !missing
    val running get() = status in setOf("queued", "creating", "exporting", "validating", "running")
    val label get() = when {
        missing -> "ファイルがありません。同じ ZIP を取り込み直してください。"
        !supported && status == "ready" -> "旧形式・再生不可"
        status == "ready" -> if (production) "制作プロジェクト" else "取込パッケージ"
        status == "queued" -> "制作待ち"
        status == "creating" -> "制作の準備中"
        status == "validating" -> "モデルを検証中"
        status == "exporting" -> "モデルを出力中"
        status == "running" -> "制作中"
        status == "failed" -> "制作に失敗しました"
        status in setOf("cancelled", "canceled") -> "中止済み"
        status == "needs_input" -> "追加素材が必要です"
        else -> "利用できません"
    }

    companion object {
        fun read(row: JSONObject): RigCandidate {
            val revision = row.getInt("revision")
            if (revision <= 0) throw ProtocolError()
            val name = row.textValue("display_name").trim().takeUnless { runCatching { UUID.fromString(it) }.isSuccess }
            return RigCandidate(row.requiredStr("id").identifier(), revision,
                if (name.isNullOrBlank()) "版" + revision else name + " · v" + revision,
                row.requiredStr("status"), row.textValue("model_format"), row.opt("has_production_project") == true,
                row.opt("package_available") == false, row.optJSONObject("capabilities") ?: JSONObject())
        }
    }
}

internal data class RigCatalog(
    val character: String, val active: String?, val source: Boolean,
    val production: Boolean, val provider: Boolean, val builds: List<RigCandidate>, val offline: Boolean,
) {
    val selected get() = builds.firstOrNull { it.id == active }
    fun candidate(id: String?) = builds.firstOrNull { it.id == id }
    companion object {
        fun read(row: JSONObject, expected: String?, offline: Boolean = false): RigCatalog {
            val ownerCharacter = row.requiredStr("character_id").identifier()
            if (expected != null && ownerCharacter != expected) throw ProtocolError()
            val rows = row.objList("builds").map(RigCandidate::read)
            if (rows.map { it.id }.toSet().size != rows.size) throw ProtocolError()
            return RigCatalog(ownerCharacter, row.stringOrNull("active_revision")?.identifier(),
                row.opt("has_source") == true, row.opt("production_enabled") == true,
                row.opt("provider_ready") == true, rows.sortedByDescending(RigCandidate::revision), offline)
        }
    }
}

internal data class Playback(
    val character: String, val build: String, val manifest: String, val revision: Long,
    val editable: Boolean, val defaults: JSONObject, val effective: JSONObject, val offline: Boolean = false,
) {
    val path get() = rigPath(character) + "/builds/" + segment(build) + "/playback-settings"

    fun request(settings: JSONObject?): JSONObject {
        if (!editable || offline) throw DeliveryError("この版では再生設定を変更できません。")
        return JSONObject().put("manifest_sha256", manifest).put("expected_revision", revision)
            .apply { if (settings != null) put("settings", settings) }
    }

    companion object {
        const val MODE = "conversation-v1"
        fun read(data: JSONObject, character: String, build: String, offline: Boolean = false): Playback {
            if (data.opt("character_id") != character || data.opt("build_id") != build ||
                data.opt("mode") != MODE || data.opt("schema_version") != 1 || data.opt("revision") !is Number ||
                data.opt("editable") !is Boolean) throw ProtocolError()
            val manifest = data.requiredStr("manifest_sha256")
            val revision = data.getLong("revision")
            if (revision < 0 || !sha256.matches(manifest)) throw ProtocolError()
            val defaults = data.getJSONObject("defaults")
            val settings = data.getJSONObject("effective")
            if (defaults.opt("version") != 1 || settings.opt("version") != 1) throw ProtocolError()
            return Playback(character, build, manifest, revision, data.getBoolean("editable"), defaults, settings, offline)
        }
    }
}

/** Only verified projections are cached. Authorization and validation failures never fall back to disk. */
internal class RigApi(private val client: MobileClient) {
    private val write = Mutex()
    private val mode = mapOf("mode" to Playback.MODE)

    private suspend fun generation() = withContext(Dispatchers.IO) { client.mediaGeneration() }

    private suspend fun persist(key: String, data: JSONObject?) {
        try { client.writeLocal(key, data) } catch (e: Exception) {
            if (e is CancellationException) throw e
            // An unavailable optional cache must not turn an acknowledged save into another POST.
            if (data != null) try { client.writeLocal(key, null) } catch (io: Exception) {
                if (io is CancellationException) throw io
            }
        }
    }

    private suspend fun <T> snapshot(path: String, query: Map<String, String>, project: (JSONObject, Boolean) -> T): T {
        val mark = generation()
        val key = "chat.rig." + path + "." + query["mode"].orEmpty()
        val payload = try { client.get(path, query).obj().checked() }
        catch (e: IOException) {
            val stored = client.readLocal(key)
            if (stored?.opt("generation") != mark || generation() != mark) throw e
            return project(stored.getJSONObject("data"), true)
        } catch (e: RequestError) {
            if (e.status in setOf(401, 403, 404, 409)) persist(key, null)
            throw e
        }
        if (generation() != mark) throw RequestError(403)
        val result = project(payload, false)
        persist(key, JSONObject().put("generation", mark).put("data", payload))
        if (generation() != mark) throw RequestError(403)
        return result
    }

    suspend fun catalog(character: String, expected: String? = character) = write.withLock {
        snapshot(rigPath(character), emptyMap()) { data, offline -> RigCatalog.read(data, expected, offline) }
    }

    suspend fun playback(character: String, build: String): Playback = write.withLock {
        val path = rigPath(character) + "/builds/" + segment(build) + "/playback-settings"
        snapshot(path, mode) { data, offline -> Playback.read(data, character, build, offline) }
    }

    suspend fun save(base: Playback, patch: JSONObject?): Playback = write.withLock {
        val mark = generation()
        val data = client.send(if (patch == null) "DELETE" else "PATCH", base.path, base.request(patch), mode).obj()
        val result = Playback.read(data, base.character, base.build)
        if (result.manifest != base.manifest || result.revision != base.revision + 1 || generation() != mark) throw ProtocolError()
        persist("chat.rig." + base.path + "." + Playback.MODE, JSONObject().put("generation", mark).put("data", data))
        result
    }

    suspend fun activate(previous: RigCatalog, selected: String?): RigCatalog {
        val fresh = catalog(previous.character)
        if (fresh.offline || fresh.active != previous.active) throw RequestError(409)
        if (selected != null && fresh.candidate(selected)?.playable != true) throw RequestError(409)
        client.send("PUT", rigPath(previous.character) + "/active",
            JSONObject().put("revision", selected ?: JSONObject.NULL)).obj().checked()
        val current = catalog(previous.character)
        if (current.offline || current.active != selected) throw DeliveryError("切り替え結果を取得できません。再読み込みしてください。")
        return current
    }
}

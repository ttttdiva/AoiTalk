package com.aoitalk.mobile.rig

import android.content.Context
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.RequestError
import com.aoitalk.mobile.chat.RigApi
import com.aoitalk.mobile.chat.rigPath
import com.aoitalk.mobile.objects
import com.aoitalk.mobile.segment
import com.aoitalk.mobile.sha256
import com.aoitalk.mobile.stringOrNull
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import org.json.JSONObject
import java.io.File
import java.io.IOException

internal class RigTexture(val width: Int, val height: Int, val bytes: ByteArray)
internal class RigAssets(val input: String, val textures: List<RigTexture>)

internal class RigManifest(val json: JSONObject) {
    private val files = mutableMapOf<String, Pair<Int, String>>()
    init {
        require(json.opt("schema_version") == 1 && json.opt("model_format") == "seethrough-rig" &&
            json.opt("model_format_version") == 1 && json.optJSONObject("profile") != null)
        val runtime = json.getJSONObject("runtime")
        require(runtime.opt("abi") == 1)
        val feature = listOf("0.1.0", "0.2.0", "0.3.0", "0.4.0").indexOf(runtime.opt("version"))
        require(feature >= 0)
        val requirements = runtime.optJSONArray("requires")
        require(!runtime.has("requires") || requirements != null)
        if (feature == 0) require((requirements?.length() ?: 0) == 0)
        else {
            val provenance = json.optJSONObject("provenance")
            require(requirements?.length() == 1 && requirements.get(0) == "continuous-eyes-v$feature" &&
                runtime.stringOrNull("core_ref") == null && provenance?.stringOrNull("core_ref") == null &&
                provenance?.opt("commit") != "46c0037779fb5e59715030925d66abdc6c09ca12")
        }
        val entries = json.getJSONArray("files")
        require(entries.length() in 2..63)
        var total = 0L
        val names = mutableSetOf<String>()
        for (item in entries.objects()) {
            val name = item.getString("path")
            val bytes = item.opt("size")
            val hash = item.getString("sha256").lowercase()
            require(bytes is Int && bytes in 1..64 * 1024 * 1024 && hash.matches(Regex("[a-f0-9]{64}")))
            total += bytes
            require(total <= 128L * 1024 * 1024)
            require(name.matches(Regex("[A-Za-z0-9_-][A-Za-z0-9_.-]{0,190}")) &&
                ".." !in name && names.add(name.lowercase()) && !name.equals("manifest.json", true))
            files[name] = bytes to hash
        }
        require(json.getString("model") == "model.json" && "model.json" in files)
        require(json.getString("preview") == "preview.png" && "preview.png" in files)
        require(size("model.json") <= 24 * 1024 * 1024)
        require(json.isNull("settings") || json.getString("settings") in files)
    }

    fun size(name: String) = files.getValue(name).first
    fun verified(name: String, bytes: ByteArray) =
        size(name) == bytes.size && files.getValue(name).second == sha256(bytes)
}

internal suspend fun loadRig(
    context: Context, client: MobileClient, character: String, revision: String, playbackManifest: String?,
): RigAssets {
    val mark = client.mediaGeneration()
    val path = rigPath(character) + "/assets/" + segment(revision)
    val slot = "rig:" + sha256((client.scope + ":" + mark + ":" + path).toByteArray())
    suspend fun ensure() {
        currentCoroutineContext().ensureActive()
        if (mark != client.mediaGeneration()) throw RequestError(403)
    }
    val raw = try {
        client.mediaBytes("$path/manifest.json", 1024 * 1024)
    } catch (offline: IOException) {
        ensure()
        client.readLocal(slot)?.stringOrNull("manifest")?.toByteArray() ?: throw offline
    } catch (error: RequestError) {
        if (error.status in setOf(403, 404)) client.writeLocal(slot, null)
        throw error
    }
    val manifest = RigManifest(JSONObject(raw.toString(Charsets.UTF_8)))
    val playback = if (playbackManifest == null) RigApi(client).playback(character, revision) else null
    require((playbackManifest ?: playback?.manifest) == sha256(raw))
    ensure()
    val folder = File(context.cacheDir, "rig")
    folder.mkdirs()
    suspend fun bytes(name: String): ByteArray {
        ensure()
        val size = manifest.size(name)
        require(size > 0)
        val key = "$slot:$name"
        val file = File(folder, sha256(key.toByteArray()))
        if (file.length() == size + 28L) {
            val cached = runCatching { client.openMedia(key, file.readBytes()) }.getOrNull()
            if (cached != null && manifest.verified(name, cached)) {
                ensure()
                file.setLastModified(System.currentTimeMillis())
                return cached
            }
        }
        val content = client.mediaBytes(path + "/" + segment(name), size)
        ensure()
        require(manifest.verified(name, content))
        try {
            val temporary = File.createTempFile("rig", ".partial", folder)
            try {
                temporary.writeBytes(client.sealMedia(key, content))
                temporary.renameTo(file)
            } finally { temporary.delete() }
        } catch (_: IOException) {
            // Cache pressure must not replace a verified remote texture with stale content.
        }
        return content
    }
    val model = JSONObject(bytes(manifest.json.getString("model")).toString(Charsets.UTF_8))
    val settings = manifest.json.stringOrNull("settings")?.let { JSONObject(bytes(it).toString(Charsets.UTF_8)) }
    val atlases = model.getJSONArray("atlases")
    require(atlases.length() in 1..16)
    var pixels = 0L
    var total = 0L
    val textures = atlases.objects().map { atlas ->
        val name = atlas.getString("file")
        val width = atlas.getInt("width")
        val height = atlas.getInt("height")
        require(width in 1..8192 && height in 1..8192)
        require(name.endsWith(".png") || name.endsWith(".webp"))
        pixels += width.toLong() * height
        total += manifest.size(name)
        require(pixels <= 67_108_864 && total <= 96L * 1024 * 1024)
        RigTexture(width, height, bytes(name))
    }
    ensure()
    client.writeLocal(slot, JSONObject().put("manifest", raw.toString(Charsets.UTF_8)))
    var retained = 0L
    folder.listFiles()?.filter { it.isFile && it.name.length == 64 }?.sortedByDescending { it.lastModified() }
        ?.forEach {
            retained += it.length()
            if (retained > 256L * 1024 * 1024) it.delete()
        }
    ensure()
    return RigAssets(JSONObject().put("manifest", manifest.json).put("model", model)
        .put("settings", settings).put("playback", playback?.takeIf { it.editable }?.effective).toString(), textures)
}

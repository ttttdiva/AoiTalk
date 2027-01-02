package com.aoitalk.mobile.chat

import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.RequestError
import com.aoitalk.mobile.sha256
import com.aoitalk.mobile.stringOrNull
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.nio.ByteBuffer
import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

/** The 3D pages the server hands over: 108 (front3d, room life), 112 (front3d112, rigged), 113 (front3d113, expressions and motions) and Aoi (front3db, view only). */
internal val model3dPages = listOf("front3d", "front3d112", "front3d113", "front3db")
private const val PAGE_LIMIT = 64 * 1024
private const val SCRIPT_LIMIT = 32 * 1024 * 1024
private val script = Regex("<script (?:type=\"module\" )?src=\"(engine|model2?|home)\\.js\\?v=([a-f0-9]{12})\"></script>")

/** The page names each of its own scripts with the start of the script's SHA-256. */
internal fun front3dScripts(html: String): Map<String, String> {
    val named = script.findAll(html).associate { it.groupValues[1] + ".js" to it.groupValues[2] }
    require(named.keys == setOf("engine.js", "model.js", "home.js") ||
        named.keys == setOf("engine.js", "model.js", "model2.js", "home.js"))
    return named
}

private fun fileCipher(mode: Int, secret: ByteArray, iv: ByteArray, slot: String): Cipher =
    Cipher.getInstance("AES/GCM/NoPadding").apply {
        init(mode, SecretKeySpec(secret, "AES"), GCMParameterSpec(128, iv))
        updateAAD(slot.toByteArray())
    }

/*
 * The Android Keystore passes every byte through its own process, which takes seconds for the model.
 * It seals a one-time key only, and that key seals the file inside the app.
 */
private fun sealFile(client: MobileClient, slot: String, content: ByteArray): ByteArray {
    val random = SecureRandom()
    val secret = ByteArray(32).also(random::nextBytes)
    val iv = ByteArray(12).also(random::nextBytes)
    val wrapped = client.sealMedia(slot, secret)
    val sealed = fileCipher(Cipher.ENCRYPT_MODE, secret, iv, slot).doFinal(content)
    return ByteBuffer.allocate(4 + wrapped.size + iv.size + sealed.size)
        .putInt(wrapped.size).put(wrapped).put(iv).put(sealed).array()
}

private fun openFile(client: MobileClient, slot: String, bytes: ByteArray): ByteArray {
    val buffer = ByteBuffer.wrap(bytes)
    val size = buffer.getInt()
    require(size in 1..512)
    val wrapped = ByteArray(size).also { buffer.get(it) }
    val iv = ByteArray(12).also { buffer.get(it) }
    return fileCipher(Cipher.DECRYPT_MODE, client.openMedia(slot, wrapped), iv, slot)
        .doFinal(bytes, buffer.position(), buffer.remaining())
}

/** False when the server now has another page than [html], or no longer hands it to this account. */
internal suspend fun front3dCurrent(client: MobileClient, html: String, page: String = "front3d"): Boolean = try {
    client.mediaBytes("/api/companion/$page/index.html", PAGE_LIMIT).toString(Charsets.UTF_8) == html
} catch (_: IOException) {
    true
} catch (error: RequestError) {
    error.status !in setOf(403, 404)
}

/**
 * The files of the 3D page, by the name [frontAsset] gives them; empty when this server has none.
 * The model may not be redistributed, so it is not part of the public APK: the signed-in server hands it
 * over once and the device keeps it sealed for this account.
 */
internal suspend fun loadFront3d(cache: File, client: MobileClient, page: String = "front3d"): Map<String, ByteArray> =
    withContext(Dispatchers.IO) {
        require(page in model3dPages)
        val mark = client.mediaGeneration()
        val slot = "$page:" + sha256((client.scope + ":" + mark).toByteArray())
        suspend fun ensure() {
            currentCoroutineContext().ensureActive()
            if (mark != client.mediaGeneration()) throw RequestError(403)
        }
        val folder = File(cache, page)
        val html = try {
            client.mediaBytes("/api/companion/$page/index.html", PAGE_LIMIT)
        } catch (offline: IOException) {
            ensure()
            client.readLocal(slot)?.stringOrNull("page")?.toByteArray() ?: throw offline
        } catch (error: RequestError) {
            if (error.status !in setOf(403, 404)) throw error
            client.writeLocal(slot, null)
            folder.deleteRecursively()
            if (error.status == 404) return@withContext emptyMap()
            throw error
        }
        val text = html.toString(Charsets.UTF_8)
        folder.mkdirs()
        val kept = mutableSetOf<String>()
        val files = front3dScripts(text).mapValues { (name, version) ->
            ensure()
            val key = "$slot:$name:$version"
            val file = File(folder, sha256(key.toByteArray()))
            kept += file.name
            fun genuine(bytes: ByteArray) = sha256(bytes).startsWith(version)
            val cached = if (file.isFile) runCatching { openFile(client, key, file.readBytes()) }.getOrNull() else null
            cached?.takeIf(::genuine) ?: client.mediaBytes("/api/companion/$page/$name", SCRIPT_LIMIT, mapOf("v" to version)).also { content ->
                ensure()
                // The server switched versions between the page and this file: a retry reads both again.
                if (!genuine(content)) throw IOException("front3d version changed")
                try {
                    val temporary = File.createTempFile("front3d", ".partial", folder)
                    try {
                        temporary.writeBytes(sealFile(client, key, content))
                        temporary.renameTo(file)
                    } finally { temporary.delete() }
                } catch (_: IOException) {
                    // A full disk only means the next visit downloads it again.
                }
            }
        }
        ensure()
        client.writeLocal(slot, JSONObject().put("page", text))
        folder.listFiles()?.forEach { if (it.name !in kept) it.delete() }
        (files + ("index.html" to html)).mapKeys { "$page/" + it.key }
    }

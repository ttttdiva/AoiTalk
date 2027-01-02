package com.aoitalk.mobile.docs

import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.appPrivatePath
import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.RequestError
import com.aoitalk.mobile.segment
import com.aoitalk.mobile.sha256
import com.aoitalk.mobile.text
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.DataInputStream
import java.io.EOFException
import java.io.File
import java.io.IOException
import java.io.InputStream
import java.io.RandomAccessFile
import java.util.UUID

internal const val GIB = 1024L * 1024 * 1024
internal const val RESERVE = 16L * 1024 * 1024
internal const val PART_SIZE = 256 * 1024
private const val SEAL_BYTES = 12 + 16 // MemoryStore: fresh GCM nonce and authentication tag.
private const val FRAME_SIZE = PART_SIZE + SEAL_BYTES
private val digestPattern = Regex("[a-f0-9]{64}")
private val partialPattern = Regex("[0-9a-f-]{36}\\.partial")

internal fun storedLength(size: Long): Long {
    require(size > 0)
    val parts = (size - 1) / PART_SIZE + 1
    return Math.addExact(size, Math.multiplyExact(parts, SEAL_BYTES.toLong()))
}

internal data class Original(val path: String, val key: String, val size: Long) {
    init {
        require(path.startsWith("/api/docs/") && key.matches(digestPattern))
        storedLength(size)
    }
}

internal fun albumOriginal(item: JSONObject): Original {
    val id = segment(item.text("id"))
    val identity = listOf("album", segment(item.text("node_id")), id, segment(item.text("asset_id")))
    return Original("$DOCS/album-media/$id/file/original",
        sha256(identity.joinToString("\u0000").toByteArray()), item.getLong("size_bytes"))
}

internal fun docOriginal(attachment: JSONObject): Original {
    val id = segment(attachment.text("id"))
    val identity = listOf("attachment", segment(attachment.text("node_id")), id)
    return Original("$DOCS/attachments/$id",
        sha256(identity.joinToString("\u0000").toByteArray()), attachment.getLong("size_bytes"))
}

internal data class Usage(val count: Int = 0, val bytes: Long = 0)
internal class CapacityError(message: String) : Exception(message)
internal class GrantChanged : Exception("メディアの権限を再確認してください。")

// One single writer across the app. Readers pin their file until playback or
// decoding finishes. Manual clears never unlink a file currently in use.
private val writer = Mutex()
private val files = Any()
private val pins = mutableMapOf<File, Int>()

internal data class EntrySize(val key: String, val bytes: Long, val accessed: Long, val pinned: Boolean)

internal fun evictions(
    inventory: List<EntrySize>, bytes: Long, maximum: Long, free: Long,
): List<String> {
    require(bytes >= 0 && maximum >= 0)
    if (bytes > maximum) throw CapacityError("1件のサイズがキャッシュ上限を超えます。")
    var used = inventory.sumOf { it.bytes }
    var available = free
    val removed = mutableListOf<String>()
    for (item in inventory.sortedBy { it.accessed }) {
        if (used <= maximum - bytes && available - RESERVE >= bytes) break
        if (item.pinned) continue
        removed.add(item.key)
        used -= item.bytes
        available += item.bytes
    }
    if (used > maximum - bytes) throw CapacityError("再生中のメディアを閉じてください。")
    if (available - RESERVE < bytes) throw CapacityError("端末の空き容量が不足しています。")
    return removed
}

private fun File.requireRemoved() {
    if (exists() && !delete()) throw IOException("cache eviction failed")
}

private fun File.ownedFiles(): List<File> = listFiles()?.filter {
    it.isFile && it.canonicalFile == it.absoluteFile && digestPattern.matches(it.name)
} ?: if (exists()) throw IOException("cache directory unavailable") else emptyList()

private fun File.removePartials() {
    listFiles()?.filter { it.isFile && it.canonicalFile == it.absoluteFile && it.name.matches(partialPattern) }
        ?.forEach { it.requireRemoved() }
}

/** Active profile + authorization generation. Filenames never contain a
 * display name, document title, token or original media identifier. */
internal class MediaVault(private val client: MobileClient, private val cacheDir: File) {
    private val account = sha256(client.scope.toByteArray())
    private val profile get() = appPrivatePath(cacheDir, "docs-media-v1", account)
    private fun directory(generation: String) =
        appPrivatePath(cacheDir, "docs-media-v1", account, sha256(generation.toByteArray()))
    private fun File.slot(original: Original) = "$name:" + original.key + ":" + original.size

    private fun verify(generation: String) {
        if (generation != client.mediaGeneration()) throw GrantChanged()
    }

    private fun inventory(folder: File): List<EntrySize> =
        folder.ownedFiles().map { EntrySize(it.name, it.length(), it.lastModified(), pins.containsKey(it)) }

    private fun trim(folder: File, incoming: Long, maximum: Long): Usage {
        val entries = inventory(folder)
        val removed = evictions(entries, incoming, maximum, folder.usableSpace).toSet()
        for (id in removed) File(folder, id).requireRemoved()
        val retained = entries.filterNot { it.key in removed }
        return Usage(retained.size, retained.sumOf { it.bytes })
    }

    suspend fun usage(maximum: Long? = null, clear: Boolean = false): Usage = withContext(Dispatchers.IO) {
        writer.withLock {
            val current = directory(client.mediaGeneration())
            synchronized(files) {
                // Superseded permissions are unusable even if the OS has not
                // reclaimed the bytes yet. Only visit this account's directory.
                val folders = profile.listFiles().orEmpty().filter {
                    it.isDirectory && it.canonicalFile == it.absoluteFile && it.name.matches(digestPattern)
                }
                if (clear && folders.any { dir -> pins.keys.any { it.parentFile == dir } }) {
                    throw CapacityError("再生中のメディアを閉じてください。")
                }
                for (folder in folders) {
                    folder.removePartials()
                    if (folder != current || clear) {
                        for (record in folder.ownedFiles()) if (!pins.containsKey(record)) record.requireRemoved()
                        if (folder.list()?.isEmpty() == true) folder.requireRemoved()
                    }
                }
                if (maximum != null && current.isDirectory) trim(current, 0, maximum)
                else inventory(current).let { Usage(it.size, it.sumOf { entry -> entry.bytes }) }
            }
        }
    }

    suspend fun discard(original: Original) = withContext(Dispatchers.IO) {
        writer.withLock {
            synchronized(files) {
                val folder = directory(client.mediaGeneration())
                if (!folder.exists()) return@synchronized
                val record = appPrivatePath(folder, original.key)
                record.requireRemoved()
            }
        }
    }

    suspend fun open(original: Original): MediaReader? {
        // withContext may cancel after acquisition but before delivering the handle.
        var acquired: MediaReader? = null
        return try {
            withContext(Dispatchers.IO) {
                acquire(original).also { acquired = it }
            }
        } catch (cancelled: CancellationException) {
            acquired?.close()
            throw cancelled
        }
    }

    private fun acquire(original: Original): MediaReader? {
        val generation = client.mediaGeneration()
        val folder = directory(generation)
        if (!folder.exists()) return null
        val file = appPrivatePath(folder, original.key)
        return synchronized(files) {
            if (!file.isFile || file.canonicalFile != file.absoluteFile || file.length() != storedLength(original.size)) {
                return@synchronized null
            }
            val handle = RandomAccessFile(file, "r")
            pins[file] = pins.getOrDefault(file, 0) + 1
            file.setLastModified(System.currentTimeMillis())
            val grant = mediaGrant(client.scope)
            MediaReader(handle, original.size, {
                if (mediaGrant(client.scope) != grant) throw GrantChanged()
            }, { index, bytes ->
                verify(generation)
                if (!file.exists()) throw GrantChanged()
                try {
                    client.openMedia(folder.slot(original) + ":$index", bytes)
                } catch (failure: java.security.GeneralSecurityException) {
                    synchronized(files) { file.requireRemoved() }
                    throw failure
                }
            }) {
                synchronized(files) {
                    val remaining = pins.getOrDefault(file, 1) - 1
                    if (remaining <= 0) pins.remove(file) else pins[file] = remaining
                }
            }
        }
    }

    /** Returns zero on a warm hit. A cancelled, truncated, oversized or
     * reauthorized stream is never published as a complete cache entry. */
    suspend fun fetch(
        original: Original,
        generation: String,
        maximum: Long,
        checkNetwork: () -> Unit = {},
    ): Long = withContext(Dispatchers.IO) {
        writer.withLock {
            val context = currentCoroutineContext()
            verify(generation)
            val folder = directory(generation)
            if (!folder.isDirectory && !folder.mkdirs()) throw IOException("media storage unavailable")
            val record = appPrivatePath(folder, original.key)
            val length = storedLength(original.size)
            val hit = synchronized(files) {
                if (record.isFile && record.length() == length && record.canonicalFile == record.absoluteFile) true
                else {
                    if (pins.containsKey(record)) throw CapacityError("このファイルは再生中です。")
                    record.requireRemoved()
                    trim(folder, length, maximum)
                    false
                }
            }
            if (hit) return@withLock 0L
            val partial = appPrivatePath(folder, UUID.randomUUID().toString() + ".partial")
            check(partial.createNewFile())
            try {
                checkNetwork()
                partial.outputStream().use { output ->
                    client.streamMedia(original.path) { source ->
                        val input = DataInputStream(source)
                        var remaining = original.size
                        var index = 0L
                        val buffer = ByteArray(PART_SIZE)
                        while (remaining > 0L) {
                            context.ensureActive()
                            if (index % 8L == 0L) {
                                verify(generation)
                                checkNetwork()
                                if (folder.usableSpace - RESERVE < FRAME_SIZE) throw CapacityError("端末の空き容量が不足しています。")
                            }
                            val count = minOf(remaining, PART_SIZE.toLong()).toInt()
                            input.readFully(buffer, 0, count)
                            val chunk = if (count == buffer.size) buffer else buffer.copyOf(count)
                            val encrypted = client.sealMedia(folder.slot(original) + ":$index", chunk)
                            if (encrypted.size != count + SEAL_BYTES) throw ProtocolError()
                            output.write(encrypted)
                            remaining -= count
                            index++
                        }
                        if (input.read() != -1) throw ProtocolError()
                        output.fd.sync()
                    }
                }
                context.ensureActive()
                verify(generation)
                if (partial.length() != length || !partial.renameTo(record)) throw IOException("media cache publish failed")
                original.size
            } catch (denied: RequestError) {
                if (denied.status in setOf(401, 403, 404)) record.requireRemoved()
                throw denied
            } finally {
                partial.requireRemoved()
            }
        }
    }
}

/** Random access over independently sealed chunks for MediaPlayer and BitmapFactory. */
internal class MediaReader(
    private val file: RandomAccessFile,
    val length: Long,
    private val checkGrant: () -> Unit,
    private val decrypt: (Long, ByteArray) -> ByteArray,
    private val release: () -> Unit,
) : InputStream() {
    private var closed = false
    private var offset = 0L
    private var number = -1L
    private var plain = ByteArray(0)

    @Synchronized
    fun readAt(position: Long, target: ByteArray, start: Int, count: Int): Int {
        check(!closed)
        checkGrant()
        require(position >= 0 && start >= 0 && count >= 0 && start <= target.size - count)
        if (count == 0) return 0
        if (position >= length) return -1
        val index = position / PART_SIZE
        if (index != number) {
            val width = minOf(PART_SIZE.toLong(), length - index * PART_SIZE).toInt()
            val bytes = ByteArray(width + SEAL_BYTES)
            file.seek(index * FRAME_SIZE)
            file.readFully(bytes)
            plain.fill(0)
            number = -1L
            plain = decrypt(index, bytes)
            if (plain.size != width) throw EOFException()
            number = index
        }
        val within = (position % PART_SIZE).toInt()
        val copied = minOf(count, plain.size - within)
        plain.copyInto(target, start, within, within + copied)
        return copied
    }

    fun rewind() { offset = 0 }
    override fun read(buffer: ByteArray, off: Int, len: Int): Int =
        readAt(offset, buffer, off, len).also { if (it > 0) offset += it }
    override fun read(): Int {
        val one = ByteArray(1)
        return if (read(one, 0, 1) == -1) -1 else one[0].toInt() and 255
    }
    @Synchronized
    override fun close() {
        if (closed) return
        closed = true
        plain.fill(0)
        try { file.close() } finally { release() }
    }
}

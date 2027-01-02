package com.aoitalk.mobile

import java.io.IOException

/** What the Files tab can show without a download. Anything else keeps the explicit save flow. */
internal enum class FileMediaKind { Image, Video }

private val imageTypes = setOf("jpg", "jpeg", "png", "webp", "gif", "bmp")
private val videoTypes = setOf("mp4", "webm", "mov", "mkv", "m4v", "3gp")

internal fun fileMediaKind(name: String): FileMediaKind? {
    val type = name.substringAfterLast('/').substringAfterLast('\\').substringAfterLast('.', "").lowercase()
    return when (type) {
        in imageTypes -> FileMediaKind.Image
        in videoTypes -> FileMediaKind.Video
        else -> null
    }
}

/** Largest original an image view keeps in memory. Larger files stay available through the explicit save. */
internal const val IMAGE_VIEW_LIMIT = 48 * 1024 * 1024

/** The longest edge of the decoded bitmap. Four times zoom on a phone still reads sharp. */
internal const val IMAGE_VIEW_EDGE = 3072

/** Power-of-two sample size that keeps the longest side at or under [edge]. */
internal fun imageSampleSize(width: Int, height: Int, edge: Int = IMAGE_VIEW_EDGE): Int {
    require(edge > 0)
    val largest = maxOf(width, height)
    if (largest <= 0) return 1
    var sample = 1
    while (largest.toLong() > edge.toLong() * sample) sample *= 2
    return sample
}

internal fun mediaFailureMessage(failure: Throwable, kind: FileMediaKind): String = when (failure) {
    is MediaTooLarge -> "画像が大きすぎるため、アプリ内では表示できません。端末に保存して開いてください。"
    is MediaNotRangeable -> "この動画はサーバーから部分的に読み込めないため、アプリ内では再生できません。端末に保存して開いてください。"
    is MediaChanged -> "表示中にファイルが変更されました。開き直してください。"
    is MediaUndecodable -> if (kind == FileMediaKind.Image) "この画像を表示できません。形式が壊れているか、対応していません。"
        else "この動画を再生できません。形式に対応していない可能性があります。端末に保存して開いてください。"
    else -> failureMessage(failure)
}

internal class MediaTooLarge : Exception("画像が大きすぎます。")
internal class MediaNotRangeable : Exception("範囲読み込みに対応していません。")
internal class MediaChanged : Exception("ファイルが変更されました。")
internal class MediaUndecodable : Exception("メディアを読み込めません。")

/** One verified answer to a byte range request. */
internal class RangeChunk(val start: Long, val data: ByteArray, val total: Long, val version: String?)

/** Reads one inclusive byte range. Implementations must fail rather than return other bytes. */
internal fun interface RangeFetcher {
    fun fetch(start: Long, endInclusive: Long, version: String?): RangeChunk
}

/**
 * Random access reader over a remote file. It fetches fixed-size blocks in runs, so
 * sequential playback is one request per run while the small hops a decoder makes between
 * its audio and video positions stay inside the cache. While the reader moves forward, the
 * next run is already on its way ([ahead]), so a slow link does not stall playback at every run.
 * Nothing is written to disk.
 */
internal class RangedBytes(
    private val fetcher: RangeFetcher,
    private val blockSize: Int = 512 * 1024,
    private val runBlocks: Int = 2,
    private val maxRunBlocks: Int = 16,
    private val cachedBlocks: Int = 40,
    private val ahead: java.util.concurrent.ExecutorService? = null,
) {
    private class Pending(val first: Long, val last: Long, val result: java.util.concurrent.Future<RangeChunk>)

    private val blocks = object : LinkedHashMap<Long, ByteArray>(64, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<Long, ByteArray>?) = size > cachedBlocks
    }
    private var lastEnd = -1L
    private var run = runBlocks
    private var streaming = false
    private var version: String? = null
    private var length = -1L
    @Volatile private var pending: Pending? = null
    @Volatile private var closed = false
    var requests = 0
        private set

    init {
        require(blockSize > 0 && runBlocks > 0 && maxRunBlocks >= runBlocks && cachedBlocks >= maxRunBlocks * 2)
    }

    /** Total size of the file. The first call asks the server for the opening range. */
    @Synchronized
    fun size(): Long {
        if (length < 0) fill(0)
        return length
    }

    /** Stops every later read and abandons a run that is still on its way. */
    fun close() {
        closed = true
        pending?.result?.cancel(true)
    }

    /** Reads up to [size] bytes at [position]. Returns -1 at the end, never a short read before it. */
    @Synchronized
    fun read(position: Long, buffer: ByteArray, offset: Int, size: Int): Int {
        if (closed) throw IOException("closed")
        if (size == 0) return 0
        if (position < 0) throw IOException("negative position")
        if (length < 0) fill(0)
        if (position >= length) return -1
        var copied = 0
        var at = position
        while (copied < size && at < length) {
            val index = at / blockSize
            val block = blocks[index] ?: fill(index)
            val inside = (at - index * blockSize).toInt()
            val take = minOf(size - copied, block.size - inside)
            if (take <= 0) throw IOException("unexpected block size")
            System.arraycopy(block, inside, buffer, offset + copied, take)
            copied += take
            at += take
        }
        return copied
    }

    private fun fill(index: Long): ByteArray {
        if (closed) throw IOException("closed")
        val first = index * blockSize
        val waiting = pending
        if (waiting != null) {
            pending = null
            if (first >= waiting.first && first <= waiting.last) {
                val chunk = try {
                    waiting.result.get()
                } catch (failure: java.util.concurrent.ExecutionException) {
                    throw failure.cause ?: failure
                } catch (interrupted: InterruptedException) {
                    throw IOException("interrupted", interrupted)
                } catch (cancelled: java.util.concurrent.CancellationException) {
                    throw IOException("closed", cancelled)
                }
                streaming = true
                accept(chunk, waiting.first, waiting.last)
                schedule()
                return blocks[index] ?: throw IOException("empty range")
            }
            waiting.result.cancel(true)
        }
        val sequential = first == lastEnd
        run = if (sequential) minOf(run * 2, maxRunBlocks) else runBlocks
        streaming = sequential
        var count = run.toLong()
        if (length >= 0) count = minOf(count, (length - first + blockSize - 1) / blockSize)
        val last = minOf(first + count * blockSize - 1, if (length >= 0) length - 1 else Long.MAX_VALUE)
        requests++
        accept(fetcher.fetch(first, last, version), first, last)
        schedule()
        return blocks[index] ?: throw IOException("empty range")
    }

    /** Checks the answer against what is already known, then keeps its whole blocks. */
    private fun accept(chunk: RangeChunk, first: Long, last: Long) {
        if (chunk.start != first || chunk.data.isEmpty() && chunk.total > first) throw IOException("range mismatch")
        if (length >= 0 && chunk.total != length) throw MediaChanged()
        if (version != null && chunk.version != null && chunk.version != version) throw MediaChanged()
        if (version == null) version = chunk.version
        length = chunk.total
        if (chunk.data.size.toLong() > last - first + 1) throw IOException("range overflow")
        var cursor = 0
        var key = first / blockSize
        var stored = 0
        while (cursor < chunk.data.size) {
            val size = minOf(blockSize, chunk.data.size - cursor)
            // A partial tail is only a valid block at the very end of the file.
            if (size < blockSize && first + cursor + size != length) {
                if (stored == 0) throw IOException("short range")
                break
            }
            blocks[key] = chunk.data.copyOfRange(cursor, cursor + size)
            stored++
            cursor += size
            key++
        }
        lastEnd = first + cursor
    }

    /** Start the next run while the reader is still working through this one. */
    private fun schedule() {
        val executor = ahead ?: return
        if (closed || !streaming || pending != null || length < 0 || lastEnd >= length) return
        val first = lastEnd
        run = minOf(run * 2, maxRunBlocks)
        val count = minOf(run.toLong(), (length - first + blockSize - 1) / blockSize)
        val last = minOf(first + count * blockSize - 1, length - 1)
        val tag = version
        requests++
        pending = Pending(first, last, executor.submit<RangeChunk> { fetcher.fetch(first, last, tag) })
    }
}

/** Parsed `Content-Range: bytes a-b/total`. */
internal class ContentRange(val start: Long, val end: Long, val total: Long)

internal fun parseContentRange(header: String?): ContentRange? {
    val match = Regex("bytes (\\d+)-(\\d+)/(\\d+)").matchEntire(header?.trim() ?: return null) ?: return null
    val (start, end, total) = match.destructured
    val range = ContentRange(start.toLong(), end.toLong(), total.toLong())
    return range.takeIf { it.start <= it.end && it.end < it.total }
}

/** A strong validator is the only thing If-Range may carry. */
internal fun strongVersion(tag: String?): String? = tag?.takeIf { Regex("\"[!#-~]+\"").matches(it) }

/**
 * Accept only the bytes that were asked for, from the file that was first seen.
 * A 200 answer to a conditional request means the file changed; to the opening request
 * it means the server ignores ranges. Neither is ever read as media.
 */
internal fun readRangeResponse(response: okhttp3.Response, start: Long, endInclusive: Long, version: String?): RangeChunk {
    if (!response.isSuccessful) response.jsonReply()
    if (response.code == 200) throw if (version != null) MediaChanged() else MediaNotRangeable()
    if (response.code != 206) throw ProtocolError()
    if (!response.header("Content-Encoding", "identity").equals("identity", true)) throw ProtocolError()
    val range = parseContentRange(response.header("Content-Range")) ?: throw ProtocolError()
    if (range.start != start || range.end > endInclusive) throw ProtocolError()
    val tag = strongVersion(response.header("ETag"))
    if (version != null && tag != version) throw MediaChanged()
    val body = response.body ?: throw ProtocolError()
    val expected = range.end - range.start + 1
    if (body.contentLength().let { it != -1L && it != expected }) throw ProtocolError()
    val source = body.source()
    val data = source.readByteArray(expected)
    if (!source.exhausted()) throw ProtocolError()
    return RangeChunk(range.start, data, range.total, tag)
}

/** Clamp pan so a zoomed picture never leaves a gap larger than the screen edge. */
internal fun clampPan(offset: Float, scale: Float, container: Float, content: Float): Float {
    val shown = content * scale
    val overflow = (shown - container) / 2f
    return if (overflow <= 0f) 0f else offset.coerceIn(-overflow, overflow)
}

/** New pan offset after zooming from [scale] to [next] so the point under [anchor] stays put. */
internal fun zoomedOffset(offset: Float, scale: Float, next: Float, anchor: Float, center: Float): Float {
    val ratio = next / scale
    return anchor - center - ratio * (anchor - center - offset)
}

internal fun formatClock(millis: Long): String {
    val seconds = (millis.coerceAtLeast(0) / 1000).toInt()
    val hours = seconds / 3600
    val minutes = seconds % 3600 / 60
    val rest = seconds % 60
    return if (hours > 0) String.format(java.util.Locale.ROOT, "%d:%02d:%02d", hours, minutes, rest)
        else String.format(java.util.Locale.ROOT, "%d:%02d", minutes, rest)
}

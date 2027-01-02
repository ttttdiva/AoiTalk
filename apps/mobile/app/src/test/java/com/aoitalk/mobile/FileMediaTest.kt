package com.aoitalk.mobile

import okhttp3.MediaType
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody
import okio.Buffer
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException

class FileMediaTest {
    @Test fun kindFollowsTheExtensionOfTheFileNameOnly() {
        assertEquals(FileMediaKind.Image, fileMediaKind("IMG_0001.JPG"))
        assertEquals(FileMediaKind.Image, fileMediaKind("フォルダ/写真.webp"))
        assertEquals(FileMediaKind.Image, fileMediaKind("a.tar.gif"))
        assertEquals(FileMediaKind.Video, fileMediaKind("clip.MP4"))
        assertEquals(FileMediaKind.Video, fileMediaKind("C:\\movies\\scene.mkv"))
        assertEquals(FileMediaKind.Video, fileMediaKind("take.webm"))
        assertNull(fileMediaKind("memo.md"))
        assertNull(fileMediaKind("archive.zip"))
        assertNull(fileMediaKind("png"))
        assertNull(fileMediaKind("photo.png/readme"))
        assertNull(fileMediaKind(""))
    }

    @Test fun imageIsDownsampledByPowersOfTwoToTheEdgeLimit() {
        assertEquals(1, imageSampleSize(3072, 2000))
        assertEquals(2, imageSampleSize(4000, 3000))
        assertEquals(4, imageSampleSize(12000, 9000))
        assertEquals(8, imageSampleSize(24000, 100))
        assertEquals(1, imageSampleSize(0, 0))
        assertEquals(2, imageSampleSize(100, 3073))
        assertEquals(1, imageSampleSize(100, 200, edge = 200))
    }

    @Test fun panStaysInsideTheZoomedPictureAndIsZeroWhenItFits() {
        assertEquals(0f, clampPan(500f, 1f, 1000f, 1000f), 0f)
        assertEquals(0f, clampPan(-40f, 1.5f, 1000f, 600f), 0f)
        assertEquals(500f, clampPan(900f, 2f, 1000f, 1000f), 0f)
        assertEquals(-500f, clampPan(-900f, 2f, 1000f, 1000f), 0f)
        assertEquals(120f, clampPan(120f, 2f, 1000f, 1000f), 0f)
    }

    @Test fun zoomKeepsThePointUnderTheFingerFixed() {
        val center = 500f
        val anchor = 800f
        val next = zoomedOffset(0f, 1f, 3f, anchor, center)
        // Screen position of a content point is center + offset + scale * (point - center).
        val point = center + (anchor - center - 0f) / 1f
        assertEquals(anchor, center + next + 3f * (point - center), 0.001f)
        assertEquals(0f, zoomedOffset(0f, 1f, 3f, center, center), 0f)
        // Zooming back out through the same anchor returns to the start.
        assertEquals(0f, zoomedOffset(next, 3f, 1f, anchor, center), 0.001f)
    }

    @Test fun clockShowsHoursOnlyWhenNeeded() {
        assertEquals("0:00", formatClock(-5))
        assertEquals("0:09", formatClock(9_999))
        assertEquals("1:05", formatClock(65_000))
        assertEquals("1:01:01", formatClock(3_661_000))
    }

    @Test fun contentRangeMustBeWellFormedAndInsideTheFile() {
        val range = parseContentRange("bytes 100-199/1000")
        assertEquals(100L, range?.start)
        assertEquals(199L, range?.end)
        assertEquals(1000L, range?.total)
        assertNull(parseContentRange(null))
        assertNull(parseContentRange("bytes 5-4/10"))
        assertNull(parseContentRange("bytes 0-10/10"))
        assertNull(parseContentRange("bytes */10"))
        assertNull(parseContentRange("items 0-1/2"))
    }

    @Test fun onlyStrongValidatorsCanGuardARangeRead() {
        assertEquals("\"abc\"", strongVersion("\"abc\""))
        assertNull(strongVersion("W/\"abc\""))
        assertNull(strongVersion("abc"))
        assertNull(strongVersion(null))
    }

    // --- Ranged reads over a fake server -------------------------------------------------

    private val content = ByteArray(1000) { (it * 31 + 7).toByte() }

    private class Fake(var data: ByteArray, var version: String? = "\"v1\"") {
        val asked: MutableList<LongRange> = java.util.Collections.synchronizedList(mutableListOf())
        val threads: MutableSet<Thread> = java.util.Collections.synchronizedSet(mutableSetOf())
        var fail: Exception? = null
        var shortBy = 0
        val fetcher = RangeFetcher { start, end, expected ->
            fail?.let { throw it }
            threads += Thread.currentThread()
            asked += start..end
            if (expected != null && expected != version) throw MediaChanged()
            val last = minOf(end, data.size - 1L)
            val body = data.copyOfRange(start.toInt(), last.toInt() + 1)
            RangeChunk(start, body.copyOf(maxOf(0, body.size - shortBy)), data.size.toLong(), version)
        }
    }

    private fun reader(fake: Fake) = RangedBytes(fake.fetcher, blockSize = 16, runBlocks = 2, maxRunBlocks = 8, cachedBlocks = 16)

    private fun RangedBytes.readAll(step: Int): ByteArray {
        val out = java.io.ByteArrayOutputStream()
        val buffer = ByteArray(step)
        var at = 0L
        while (true) {
            val count = read(at, buffer, 0, step)
            if (count < 0) break
            out.write(buffer, 0, count)
            at += count
        }
        return out.toByteArray()
    }

    @Test fun sequentialReadReturnsTheFileInFewRequestsAndNeverAsksPastTheEnd() {
        val fake = Fake(content)
        val bytes = reader(fake)
        assertArrayEquals(content, bytes.readAll(5))
        assertEquals(1000L, bytes.size())
        // Runs grow while the reads stay sequential, so 63 blocks need far fewer requests.
        assertTrue("requests=${bytes.requests}", bytes.requests <= 10)
        assertTrue(fake.asked.drop(1).all { it.last <= 999 })
        assertEquals(fake.asked.size, bytes.requests)
    }

    @Test fun firstRequestOnlyAsksForTheOpeningRun() {
        val fake = Fake(content)
        val bytes = reader(fake)
        assertEquals(1000L, bytes.size())
        assertEquals(listOf(0L..31L), fake.asked)
    }

    @Test fun seekingFetchesJustTheTargetRunAndReturnsExactBytes() {
        val fake = Fake(content)
        val bytes = reader(fake)
        val buffer = ByteArray(10)
        assertEquals(10, bytes.read(900, buffer, 0, 10))
        assertArrayEquals(content.copyOfRange(900, 910), buffer)
        assertEquals(10, bytes.read(3, buffer, 0, 10))
        assertArrayEquals(content.copyOfRange(3, 13), buffer)
        // The opening run, then the run around 900 (aligned to a block), then back to 0 is cached.
        assertTrue(fake.asked.size <= 3)
        assertTrue(fake.asked.none { it.first > 900 })
    }

    @Test fun smallHopsBetweenTwoPositionsStayInTheCache() {
        val fake = Fake(content)
        val bytes = reader(fake)
        val buffer = ByteArray(8)
        bytes.read(0, buffer, 0, 8)
        val before = bytes.requests
        repeat(20) { round ->
            bytes.read(2L + round % 4, buffer, 0, 8)
            bytes.read(18L + round % 4, buffer, 0, 8)
        }
        assertEquals(before, bytes.requests)
    }

    @Test fun readsAcrossBlocksAndStopAtTheEnd() {
        val fake = Fake(content)
        val bytes = reader(fake)
        val buffer = ByteArray(100)
        assertEquals(100, bytes.read(10, buffer, 0, 100))
        assertArrayEquals(content.copyOfRange(10, 110), buffer)
        assertEquals(40, bytes.read(960, buffer, 0, 100))
        assertArrayEquals(content.copyOfRange(960, 1000), buffer.copyOf(40))
        assertEquals(-1, bytes.read(1000, buffer, 0, 10))
        assertEquals(-1, bytes.read(5000, buffer, 0, 10))
        assertEquals(0, bytes.read(10, buffer, 0, 0))
    }

    @Test fun fileThatEndsInsideAFirstBlockIsReadWhole() {
        val fake = Fake(content.copyOf(10))
        val bytes = reader(fake)
        assertEquals(10L, bytes.size())
        assertArrayEquals(content.copyOf(10), bytes.readAll(3))
        assertEquals(1, bytes.requests)
    }

    @Test fun replacedFileIsNeverMixedWithTheOldBytes() {
        val fake = Fake(content)
        val bytes = reader(fake)
        val buffer = ByteArray(4)
        bytes.read(0, buffer, 0, 4)
        fake.data = ByteArray(1200) { 9 }
        fake.version = "\"v2\""
        assertThrows(MediaChanged::class.java) { bytes.read(500, buffer, 0, 4) }
    }

    @Test fun sameLengthButNewVersionIsRejectedEvenWhenTheServerIgnoresIfRange() {
        val fake = Fake(content)
        val bytes = RangedBytes(RangeFetcher { s, e, _ -> fake.fetcher.fetch(s, e, null) }, 16, 2, 8, 16)
        val buffer = ByteArray(4)
        bytes.read(0, buffer, 0, 4)
        fake.version = "\"v2\""
        assertThrows(MediaChanged::class.java) { bytes.read(500, buffer, 0, 4) }
    }

    @Test fun truncatedRangeIsAFailureNotAShortFile() {
        val fake = Fake(content).apply { shortBy = 25 }
        val bytes = reader(fake)
        assertThrows(IOException::class.java) { bytes.read(0, ByteArray(4), 0, 4) }
    }

    @Test fun truncatedTailIsDroppedButWholeBlocksStayExact() {
        val fake = Fake(content).apply { shortBy = 5 }
        val bytes = reader(fake)
        val buffer = ByteArray(16)
        assertEquals(16, bytes.read(0, buffer, 0, 16))
        assertArrayEquals(content.copyOf(16), buffer)
        // The dropped partial block is fetched again when it is actually needed.
        assertEquals(16, bytes.read(16, buffer, 0, 16))
        assertArrayEquals(content.copyOfRange(16, 32), buffer)
    }

    @Test fun lengthChangeIsRejectedWhenTheServerIgnoresTheCondition() {
        val fake = Fake(content)
        val bytes = RangedBytes(RangeFetcher { s, e, _ -> fake.fetcher.fetch(s, e, null) }, 16, 2, 8, 16)
        bytes.read(0, ByteArray(4), 0, 4)
        fake.data = ByteArray(1200) { 9 }
        assertThrows(MediaChanged::class.java) { bytes.read(500, ByteArray(4), 0, 4) }
    }

    private fun withAhead(block: (java.util.concurrent.ExecutorService) -> Unit) {
        val pool = java.util.concurrent.Executors.newSingleThreadExecutor { Thread(it, "test-ahead").apply { isDaemon = true } }
        try {
            block(pool)
        } finally {
            pool.shutdownNow()
        }
    }

    @Test fun readAheadFetchesEachRunOnceOnAnotherThreadAndKeepsTheBytesExact() = withAhead { pool ->
        val fake = Fake(content)
        val bytes = RangedBytes(fake.fetcher, 16, 2, 8, 16, pool)
        assertArrayEquals(content, bytes.readAll(5))
        val runs = fake.asked.sortedBy { it.first }
        assertEquals(0L, runs.first().first)
        assertEquals(999L, runs.last().last)
        // No byte is asked for twice and none is skipped.
        assertTrue(runs.zipWithNext().all { (a, b) -> b.first == a.last + 1 })
        assertTrue("fetched on the reader thread only", fake.threads.any { it !== Thread.currentThread() })
        assertEquals(runs.size, bytes.requests)
    }

    @Test fun readAheadIsDroppedWhenTheReaderJumpsAway() = withAhead { pool ->
        val fake = Fake(content)
        val bytes = RangedBytes(fake.fetcher, 16, 2, 8, 16, pool)
        val buffer = ByteArray(40)
        for (at in 0L until 160L step 40) bytes.read(at, buffer, 0, 40)
        assertEquals(40, bytes.read(900, buffer, 0, 40))
        assertArrayEquals(content.copyOfRange(900, 940), buffer)
        assertEquals(40, bytes.read(20, buffer, 0, 40))
        assertArrayEquals(content.copyOfRange(20, 60), buffer)
    }

    @Test fun aFailedReadAheadOnlyShowsWhenThatRunIsActuallyNeeded() = withAhead { pool ->
        val fake = Fake(content)
        val bytes = RangedBytes(RangeFetcher { s, e, v ->
            if (s >= 480) throw RequestError(503)
            fake.fetcher.fetch(s, e, v)
        }, 16, 2, 8, 16, pool)
        val buffer = ByteArray(5)
        var at = 0L
        while (at + 5 <= 470) {
            assertEquals(5, bytes.read(at, buffer, 0, 5))
            at += 5
        }
        val denied = assertThrows(RequestError::class.java) { bytes.read(480, buffer, 0, 5) }
        assertEquals(503, denied.status)
        // What was already fetched stays readable.
        assertEquals(5, bytes.read(10, buffer, 0, 5))
        assertArrayEquals(content.copyOfRange(10, 15), buffer)
    }

    @Test fun closingStopsReadAheadAndEveryRead() = withAhead { pool ->
        val fake = Fake(content)
        val bytes = RangedBytes(fake.fetcher, 16, 2, 8, 16, pool)
        bytes.read(0, ByteArray(40), 0, 40)
        bytes.close()
        assertThrows(IOException::class.java) { bytes.read(0, ByteArray(4), 0, 4) }
        assertThrows(IOException::class.java) { bytes.read(500, ByteArray(4), 0, 4) }
    }

    @Test fun cacheMustHoldTheCurrentRunAndTheOneFetchedAhead() {
        assertThrows(IllegalArgumentException::class.java) {
            RangedBytes(Fake(content).fetcher, blockSize = 16, runBlocks = 2, maxRunBlocks = 8, cachedBlocks = 15)
        }
    }

    @Test fun failuresReachTheCallerUnchangedAndClosingStopsEveryRead() {
        val fake = Fake(content)
        val bytes = reader(fake)
        fake.fail = RequestError(403)
        val denied = assertThrows(RequestError::class.java) { bytes.read(0, ByteArray(4), 0, 4) }
        assertEquals(403, denied.status)
        fake.fail = null
        assertEquals(4, bytes.read(0, ByteArray(4), 0, 4))
        bytes.close()
        assertThrows(IOException::class.java) { bytes.read(0, ByteArray(4), 0, 4) }
        assertThrows(IOException::class.java) { bytes.read(900, ByteArray(4), 0, 4) }
    }

    // --- Response validation ---------------------------------------------------------------

    private fun reply(
        code: Int, body: ByteArray = ByteArray(0), range: String? = null, tag: String? = "\"v1\"",
        length: Long = body.size.toLong(), encoding: String? = null,
    ): Response = Response.Builder().request(Request.Builder().url("$DIRECT_AT/api/explorer/download").build())
        .code(code).protocol(Protocol.HTTP_1_1).message("test")
        .apply {
            if (range != null) header("Content-Range", range)
            if (tag != null) header("ETag", tag)
            if (encoding != null) header("Content-Encoding", encoding)
        }
        .body(object : ResponseBody() {
            private val data = Buffer().write(body)
            override fun source() = data
            override fun contentType(): MediaType? = null
            override fun contentLength() = length
        }).build()

    @Test fun acceptsExactlyTheRequestedRangeFromTheSameFile() {
        val chunk = readRangeResponse(reply(206, ByteArray(100) { 1 }, "bytes 100-199/1000"), 100, 199, "\"v1\"")
        assertEquals(100L, chunk.start)
        assertEquals(100, chunk.data.size)
        assertEquals(1000L, chunk.total)
        assertEquals("\"v1\"", chunk.version)
    }

    @Test fun shorterAnswerAtTheEndOfTheFileIsAccepted() {
        val chunk = readRangeResponse(reply(206, ByteArray(40), "bytes 960-999/1000"), 960, 1023, null)
        assertEquals(40, chunk.data.size)
    }

    @Test fun serverThatIgnoresRangesOrTheFileChangedIsNeverReadAsMedia() {
        assertThrows(MediaNotRangeable::class.java) { readRangeResponse(reply(200, ByteArray(10)), 0, 9, null) }
        assertThrows(MediaChanged::class.java) { readRangeResponse(reply(200, ByteArray(10)), 0, 9, "\"v1\"") }
    }

    @Test fun mismatchedRangeVersionOrBodyIsRejected() {
        assertThrows(ProtocolError::class.java) {
            readRangeResponse(reply(206, ByteArray(100), "bytes 200-299/1000"), 100, 199, null)
        }
        assertThrows(ProtocolError::class.java) {
            readRangeResponse(reply(206, ByteArray(200), "bytes 100-299/1000"), 100, 199, null)
        }
        assertThrows(MediaChanged::class.java) {
            readRangeResponse(reply(206, ByteArray(100), "bytes 100-199/1000", tag = "\"v2\""), 100, 199, "\"v1\"")
        }
        assertThrows(MediaChanged::class.java) {
            readRangeResponse(reply(206, ByteArray(100), "bytes 100-199/1000", tag = "W/\"v1\""), 100, 199, "\"v1\"")
        }
        assertThrows(ProtocolError::class.java) {
            readRangeResponse(reply(206, ByteArray(100), "bytes 100-199/1000", length = 99), 100, 199, null)
        }
        assertThrows(ProtocolError::class.java) {
            readRangeResponse(reply(206, ByteArray(101), "bytes 100-199/1000", length = -1), 100, 199, null)
        }
        assertThrows(ProtocolError::class.java) {
            readRangeResponse(reply(206, ByteArray(100), "bytes 100-199/1000", encoding = "gzip"), 100, 199, null)
        }
        assertThrows(ProtocolError::class.java) { readRangeResponse(reply(206, ByteArray(100)), 100, 199, null) }
        assertThrows(ProtocolError::class.java) { readRangeResponse(reply(204), 0, 9, null) }
    }

    @Test fun accessErrorsKeepTheirStatusSoTheSessionCanReact() {
        listOf(401, 403, 404, 416).forEach { status ->
            val error = assertThrows(RequestError::class.java) { readRangeResponse(reply(status), 0, 9, null) }
            assertEquals(status, error.status)
        }
    }

    @Test fun failureMessagesSayWhatToDoNext() {
        assertTrue(mediaFailureMessage(MediaTooLarge(), FileMediaKind.Image).contains("保存"))
        assertTrue(mediaFailureMessage(MediaNotRangeable(), FileMediaKind.Video).contains("保存"))
        assertTrue(mediaFailureMessage(MediaChanged(), FileMediaKind.Video).contains("開き直"))
        assertEquals("対象が見つかりません。", mediaFailureMessage(RequestError(404), FileMediaKind.Image))
        assertEquals("この操作は許可されていません。", mediaFailureMessage(RequestError(403), FileMediaKind.Video))
        assertFalse(mediaFailureMessage(MediaUndecodable(), FileMediaKind.Image) == mediaFailureMessage(MediaUndecodable(), FileMediaKind.Video))
    }
}

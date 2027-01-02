package com.aoitalk.mobile

import okhttp3.*
import okio.Buffer
import org.junit.Assert.*
import org.junit.Test
import java.io.ByteArrayOutputStream

class FileDownloadTest {
    private val transfer = FileDownload()
    private val bytes = ByteArrayOutputStream()
    private val tag = "\"version1\""

    private fun request() = transfer.request(Request.Builder().url("$DIRECT_AT/api/explorer/download"))
    private fun reply(text: String, length: Long, code: Int = 200, etag: String = tag, range: String? = null) =
        Response.Builder().request(request()).code(code).protocol(Protocol.HTTP_1_1).message("test")
            .header("ETag", etag).header("Accept-Ranges", "bytes")
            .apply { if (range != null) header("Content-Range", range) }
            .body(object : ResponseBody() {
                private val data = Buffer().writeUtf8(text)
                override fun source() = data
                override fun contentType(): MediaType? = null
                override fun contentLength() = length
            }).build()

    private fun receive(response: Response) = response.use { r ->
        transfer.receive(r) { b, n -> bytes.write(b, 0, n) }
    }

    @Test fun resumesAtLastWrittenByteOnTheSameFile() {
        assertFalse(receive(reply("abc", 6)))
        val second = reply("def", 3, 206, range = "bytes 3-5/6")
        assertEquals("bytes=3-", second.request.header("Range"))
        assertEquals(tag, second.request.header("If-Range"))
        assertTrue(receive(second))
        assertEquals("abcdef", bytes.toString())
    }

    @Test fun rejectsReplacedFileWithoutAppending() {
        assertFalse(receive(reply("abc", 6)))
        assertThrows(ProtocolError::class.java) { receive(reply("abcdef", 6)) }
        assertEquals("abc", bytes.toString())
    }

    @Test fun rejectsChangedTag() {
        assertFalse(receive(reply("abc", 6)))
        assertThrows(ProtocolError::class.java) { receive(reply("def", 3, 206, "\"other\"", "bytes 3-5/6")) }
        assertEquals("abc", bytes.toString())
    }

    @Test fun weakValidatorCannotResume() {
        assertThrows(ProtocolError::class.java) { receive(reply("abc", 6, etag = "W/$tag")) }
    }

    @Test fun secondInterruptionCannotRetry() {
        assertFalse(receive(reply("abc", 6)))
        assertThrows(ProtocolError::class.java) { receive(reply("d", 3, 206, range = "bytes 3-5/6")) }
    }

    @Test fun localWriteFailureCannotRetry() {
        reply("abc", 3).use { response ->
            assertThrows(java.io.IOException::class.java) {
                transfer.receive(response) { _, _ -> throw java.io.IOException("storage full") }
            }
        }
    }

    @Test fun mismatchedOffsetFailsClosed() {
        assertFalse(receive(reply("abc", 6)))
        assertThrows(ProtocolError::class.java) { receive(reply("cde", 3, 206, range = "bytes 2-4/6")) }
        assertEquals("abc", bytes.toString())
    }
}

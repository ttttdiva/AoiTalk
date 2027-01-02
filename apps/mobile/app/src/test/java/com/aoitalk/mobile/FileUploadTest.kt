package com.aoitalk.mobile

import kotlinx.coroutines.runBlocking
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import okio.blackholeSink
import okio.buffer
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.io.IOException
import java.io.InputStream
import java.util.UUID

class FileUploadTest {
    private val personal = "/api/user/attachments"
    private val type = "application/pdf".toMediaType()
    private val ok = JsonReply(JSONObject().put("success", true))

    private fun uploader(exchange: suspend (Request) -> JsonReply) = FileUpload({ path, query ->
        Request.Builder().url("https://example.test/".toHttpUrl().resource(path, query))
    }, exchange, {})

    private fun ack(received: Long, status: Int = 200) =
        Response.Builder().request(Request.Builder().url("https://example.test/").build())
            .protocol(Protocol.HTTP_1_1).message("test").code(status)
            .body("""{"received":$received}""".toResponseBody()).build().use { it.uploadReply() }

    // Generates bytes on demand. No full-size fixture, even above the signed Int boundary.
    private fun source(size: Long) = UploadSource(size) {
        object : InputStream() {
            var at = 0L
            override fun read() = if (at == size) -1 else (at++ % 251).toInt()
            override fun read(b: ByteArray, off: Int, len: Int): Int {
                assertTrue(len <= 65536)
                if (at == size) return -1
                val n = minOf(len.toLong(), size - at).toInt()
                b[off] = (at % 251).toByte()
                at += n
                return n
            }
            override fun skip(n: Long): Long = 0
        }
    }

    private fun Request.form() = (body as MultipartBody).parts.associate {
        it.headers!!["Content-Disposition"]!!.substringAfter("name=\"").substringBefore('"') to
            Buffer().apply { it.body.writeTo(this) }.readUtf8()
    }

    @Test fun exactlyOneChunkIsStillOneMultipartPost() = runBlocking {
        val file = source(UPLOAD_CHUNK)
        val upload = uploader { request ->
            assertEquals("POST", request.method)
            val part = (request.body as MultipartBody).part(0)
            assertEquals(UPLOAD_CHUNK, part.body.contentLength())
            assertTrue(part.headers!!["Content-Disposition"]!!.contains("filename=\"a.pdf\""))
            blackholeSink().buffer().use { part.body.writeTo(it) }
            ok
        }
        assertSame(ok, file.use { upload.send(personal, emptyMap(), emptyMap(), "file", "a.pdf", type, it) })
    }

    @Test fun interruptedPutProbesAndResumesAtPartialServerOffset() {
        val progress = mutableListOf<Int?>()
        runBlocking(UploadProgress { progress += it }) {
            val total = UPLOAD_CHUNK + 11
            val offsets = mutableListOf<Long>()
            var id = ""
            val upload = uploader { request ->
                if (request.method == "POST") {
                    assertEquals("/api/explorer/upload", request.url.encodedPath)
                    assertEquals("notes", request.url.queryParameter("path"))
                    assertEquals("false", request.url.queryParameter("overwrite"))
                    assertEquals(mapOf("upload_id" to id, "name" to "a.pdf", "content_type" to "application/pdf",
                        "relative_path" to "a.pdf"), request.form())
                    return@uploader ok
                }
                assertEquals("PUT", request.method)
                val key = request.url.pathSegments.last()
                if (id.isEmpty()) id = UUID.fromString(key).toString()
                assertEquals("/api/uploads/$id", request.url.encodedPath)
                assertEquals(total.toString(), request.url.queryParameter("total"))
                val offset = request.url.queryParameter("offset")!!.toLong()
                offsets += offset
                val body = request.body!!
                when (offsets.size) {
                    1 -> {
                        assertEquals(UPLOAD_CHUNK, body.contentLength())
                        blackholeSink().buffer().use { body.writeTo(it) }
                        throw IOException("lost response")
                    }
                    2 -> {
                        assertEquals(0L, body.contentLength())
                        ack(7, 409)
                    }
                    3 -> {
                        assertEquals(UPLOAD_CHUNK, body.contentLength())
                        blackholeSink().buffer().use { body.writeTo(it) }
                        ack(offset + UPLOAD_CHUNK)
                    }
                    else -> {
                        val bytes = Buffer().apply { body.writeTo(this) }
                        assertEquals(4L, bytes.size)
                        assertEquals((offset % 251).toByte(), bytes.readByte())
                        ack(total)
                    }
                }
            }
            source(total).use {
                upload.send("/api/explorer/upload", mapOf("path" to "notes", "overwrite" to "false"),
                    emptyMap(), "file", "a.pdf", type, it)
            }
            assertEquals(listOf(0L, 0L, 7L, UPLOAD_CHUNK + 7), offsets)
            assertTrue(50 in progress)
            assertEquals(listOf(100, null), progress.takeLast(2))
        }
    }

    @Test fun longOffsetsAndProjectFolderSurvivePublication() = runBlocking {
        val total = 5L * 1024 * 1024 * 1024 + 1
        var last = 0L
        val upload = uploader { request ->
            if (request.method == "PUT") {
                assertEquals(last.toString(), request.url.queryParameter("offset"))
                last += request.body!!.contentLength()
                ack(last)
            } else {
                assertEquals("false", request.url.queryParameter("overwrite"))
                assertFalse("relative_path" in request.form())
                ok
            }
        }
        source(total).use {
            upload.send("/api/projects/p/files/upload", mapOf("overwrite" to "false"), emptyMap(), "file", "a.pdf", type, it)
        }
        assertEquals(total, last)
    }

    @Test fun failedPublicationIsNeverRepeatedAndDeletesFromTheSameAlbum() {
        val methods = mutableListOf<String>()
        val upload = uploader { request ->
            methods += request.method
            if (request.method == "POST") throw IOException("uncertain")
            assertEquals("true", request.url.queryParameter("album"))
            if (request.method == "DELETE") ok
            else ack(request.url.queryParameter("offset")!!.toLong() + request.body!!.contentLength())
        }
        assertThrows(IOException::class.java) {
            runBlocking {
                source(UPLOAD_CHUNK + 1).use {
                    upload.send("/api/docs/nodes/n/album-media", emptyMap(), emptyMap(), "file", "a.pdf", type, it)
                }
            }
        }
        assertEquals(listOf("PUT", "PUT", "POST", "DELETE"), methods)
    }

    @Test fun invalidOffsetCannotPublishTaskAttachment() {
        val methods = mutableListOf<String>()
        val upload = uploader { request ->
            methods += request.method
            if (request.method == "DELETE") ok else ack(-1, 409)
        }
        assertThrows(ProtocolError::class.java) {
            runBlocking {
                source(UPLOAD_CHUNK + 1).use {
                    upload.send("/api/tasks/t/attachments", emptyMap(), emptyMap(), "file", "a.pdf", type, it)
                }
            }
        }
        assertEquals(listOf("PUT", "DELETE"), methods)
    }
}

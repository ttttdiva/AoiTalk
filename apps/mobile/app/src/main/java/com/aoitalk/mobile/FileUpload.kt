package com.aoitalk.mobile

import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.MediaType
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okio.BufferedSink
import okio.ForwardingSink
import okio.buffer
import okio.sink
import org.json.JSONObject
import java.io.Closeable
import java.io.EOFException
import java.io.IOException
import java.io.InputStream
import java.util.UUID
import java.util.Base64
import kotlin.coroutines.AbstractCoroutineContextElement
import kotlin.coroutines.CoroutineContext

internal const val UPLOAD_CHUNK = 32L * 1024 * 1024

/** Finish Base64 padding without closing the surrounding JSON request. */
internal fun BufferedSink.writeBase64(write: (BufferedSink) -> Unit) {
    val target = object : ForwardingSink(this) {
        override fun close() = Unit
    }
    Base64.getEncoder().wrap(target.buffer().outputStream()).sink().buffer().use(write)
}

private fun statementBody(fields: Map<String, String>, file: RequestBody) = object : RequestBody() {
    override fun contentType() = jsonMedia
    override fun isOneShot() = true
    override fun writeTo(sink: BufferedSink) {
        val data = JSONObject(fields)
        fields["column_map"]?.let { data.put("column_map", JSONObject(it)) }
        sink.writeUtf8(data.toString().dropLast(1)).writeUtf8(",\"content_base64\":\"")
        sink.writeBase64(file::writeTo)
        sink.writeUtf8("\"}")
    }
}

/** Scoped to the initiating action, including its IO work. Concurrent screens never share progress. */
internal class UploadProgress(val report: (Int?) -> Unit) : AbstractCoroutineContextElement(Key) {
    companion object Key : CoroutineContext.Key<UploadProgress>
}

/** Keep a provider stream open between consecutive PUTs. Only a rewind needs another open. */
internal class UploadSource(
    val size: Long,
    private val open: () -> InputStream,
) : Closeable {
    private var input: InputStream? = null
    private var position = 0L
    private val buffer = ByteArray(64 * 1024)

    override fun close() {
        input?.close()
        input = null
        position = 0L
    }

    fun part(offset: Long, length: Long, type: MediaType?, check: () -> Unit, progress: (Long) -> Unit) =
        object : RequestBody() {
            override fun contentType() = type
            override fun contentLength() = length
            override fun isOneShot() = true
            override fun writeTo(sink: BufferedSink) {
                if (position > offset) close()
                val stream = input ?: open().also { input = it }
                while (position < offset) {
                    check()
                    val skipped = stream.skip(offset - position)
                    if (skipped > 0) position += skipped
                    else if (stream.read() < 0) throw EOFException() else position++
                }
                val end = offset + length
                while (position < end) {
                    check()
                    val count = stream.read(buffer, 0, minOf(buffer.size.toLong(), end - position).toInt())
                    if (count <= 0) throw EOFException()
                    position += count
                    sink.write(buffer, 0, count)
                    progress(position)
                }
                if (end == size && stream.read() != -1) throw IOException("Upload source changed")
            }
        }
}

internal fun Response.uploadReply(): JsonReply =
    if (code == 409) JsonReply(JSONObject(boundedText(65536)), status = code) else jsonReply()

internal class FileUpload(
    private val request: (String, Map<String, String>) -> Request.Builder,
    private val execute: suspend (Request) -> JsonReply,
    private val check: () -> Unit,
) {
    suspend fun send(
        path: String, query: Map<String, String>, fields: Map<String, String>,
        field: String, name: String, type: MediaType?, source: UploadSource,
    ): JsonReply {
        val progress = currentCoroutineContext()[UploadProgress]
        val total = source.size
        var last = -1
        fun report(bytes: Long) {
            if (progress == null || total == 0L) return
            val percent = (bytes.toDouble() / total * 100).toInt().coerceAtMost(99)
            if (percent != last) {
                last = percent
                progress.report(percent)
            }
        }
        val id = if (total > UPLOAD_CHUNK && supportsChunks(path)) UUID.randomUUID().toString() else null
        val destination = if (path.endsWith("/album-media")) mapOf("album" to "true") else emptyMap()
        var completed = false
        try {
            report(0)
            val form = MultipartBody.Builder().setType(MultipartBody.FORM)
            fields.forEach { (key, value) -> form.addFormDataPart(key, value) }
            val body: RequestBody
            if (id == null) {
                val part = source.part(0, total, type, check, ::report)
                body = if (path == "/api/personal-finance/imports") statementBody(fields, part)
                    else form.addFormDataPart(field, name, part).build()
            } else {
                transfer(id, destination, source, ::report)
                form.addFormDataPart("upload_id", id)
                form.addFormDataPart("name", name)
                if (type != null) form.addFormDataPart("content_type", type.toString())
                if (path == "/api/explorer/upload" && "relative_path" !in fields) {
                    form.addFormDataPart("relative_path", name)
                }
                body = form.build()
            }
            // The final POST may create a new attachment. Never repeat it on an ambiguous reply.
            val reply = execute(request(path, query).post(body).build())
            completed = true
            progress?.report(100)
            return reply
        } finally {
            progress?.report(null)
            if (id != null && !completed) withContext(NonCancellable) {
                withTimeoutOrNull(5000) {
                    runCatching { execute(request("/api/uploads/$id", destination).delete().build()) }
                }
            }
        }
    }

    private suspend fun transfer(
        id: String, destination: Map<String, String>, source: UploadSource, report: (Long) -> Unit,
    ) {
        val total = source.size
        var offset = 0L
        var failures = 0
        var probe = false
        val type = "application/octet-stream".toMediaType()
        while (offset < total) {
            currentCoroutineContext().ensureActive()
            val length = minOf(UPLOAD_CHUNK, total - offset)
            val params = destination + mapOf("offset" to offset.toString(), "total" to total.toString())
            val reply = try {
                // After a lost response, a zero-byte PUT discovers even a partially written chunk.
                val bytes = if (probe) ByteArray(0).toRequestBody(type)
                    else source.part(offset, length, type, check, report)
                execute(request("/api/uploads/$id", params).put(bytes).build())
            } catch (e: Exception) {
                if ((!isTransient(e) && !(e is RequestError && e.status in 500..599)) || failures >= 5) throw e
                probe = true
                delay(500L shl failures++)
                continue
            }
            val received = when (val n = reply.obj().opt("received")) {
                is Int -> n.toLong()
                is Long -> n
                else -> throw ProtocolError()
            }
            if (received !in 0L..(offset + length) ||
                (reply.status != 409 && !probe && received != offset + length)) throw ProtocolError()
            if (received > offset) failures = 0 else if (!probe && ++failures > 5) throw ProtocolError()
            probe = false
            offset = received
            report(offset)
        }
    }

    private fun supportsChunks(path: String) = path == "/api/user/attachments" ||
        path == "/api/documents/upload" || path == "/api/explorer/upload" ||
        path.startsWith("/api/tasks/") && path.endsWith("/attachments") ||
        path.startsWith("/api/projects/") && path.endsWith("/files/upload") ||
        path.startsWith("/api/docs/nodes/") && path.endsWith("/album-media")
}

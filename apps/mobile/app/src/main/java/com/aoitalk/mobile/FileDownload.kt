package com.aoitalk.mobile

import okhttp3.Request
import okhttp3.Response
import java.io.IOException

/** One export, one open document. Only a partially read GET may resume once.
 * A changed file, a write error or an unverified range never appends data. */
internal class FileDownload {
    private var offset = 0L
    private var length = -1L
    private var etag: String? = null
    private var resumed = false

    fun request(builder: Request.Builder): Request {
        builder.header("Accept", "*/*").header("Accept-Encoding", "identity")
        if (offset > 0) {
            check(!resumed)
            resumed = true
            builder.header("Range", "bytes=$offset-").header("If-Range", checkNotNull(etag))
        }
        return builder.build()
    }

    fun receive(response: Response, write: (ByteArray, Int) -> Unit): Boolean {
        val body = response.body ?: throw ProtocolError()
        val tag = response.header("ETag")
        if (!response.header("Content-Encoding", "identity").equals("identity", true)) throw ProtocolError()
        if (!resumed) {
            if (response.code != 200 || response.header("Content-Range") != null) throw ProtocolError()
            length = body.contentLength()
            if (response.header("Accept-Ranges").equals("bytes", true) &&
                tag != null && tag.matches(Regex("\"[!#-~]+\""))) etag = tag
        } else if (response.code != 206 || tag != etag || body.contentLength() != length - offset ||
            response.header("Content-Range") != "bytes $offset-${length - 1}/$length") {
            throw ProtocolError()
        }

        val input = body.byteStream()
        val buffer = ByteArray(64 * 1024)
        while (true) {
            val count = try {
                input.read(buffer)
            } catch (error: IOException) {
                if (error is javax.net.ssl.SSLException || resumed || etag == null || offset !in 1 until length)
                    throw error
                return false
            }
            if (count == -1) {
                if (length >= 0 && offset != length) {
                    if (!resumed && etag != null && offset in 1 until length) return false
                    throw ProtocolError()
                }
                if (offset == 0L) write(buffer, 0)
                return true
            }
            if (length >= 0 && count > length - offset) throw ProtocolError()
            write(buffer, count)
            offset += count
        }
    }
}

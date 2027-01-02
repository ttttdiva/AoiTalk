package com.aoitalk.mobile

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class FileRevisionTest {
    private val digest = "e".repeat(64)
    private fun current() = JSONObject().put("content", "旧\r\n")
        .put("encoding", "cp932").put("etag", digest).put("editable", true)

    @Test fun sendsOriginalByteVersionAndLetsTheServerKeepTheEncoding() {
        val data = fileEditPayload("旧.txt", current(), "旧\r\n", "新\n", digest)
        assertEquals("旧.txt", data.getString("path"))
        assertEquals("新\n", data.getString("content"))
        assertEquals(digest, data.getString("etag"))
        assertFalse(data.has("encoding"))
    }

    @Test fun neverSavesAfterChangeEvenWhenTheDecodedTextLooksIdentical() {
        for (file in listOf(
            current().put("etag", "b".repeat(64)),
            current().put("content", "旧\n"),
            current().put("etag", JSONObject.NULL),
            current().put("converted", true),
            current().put("editable", false),
            current().put("truncated", true),
        )) {
            assertThrows(RequestError::class.java) {
                fileEditPayload("旧.txt", file, "旧\r\n", "新", digest)
            }
        }
        assertNull(editableVersion(JSONObject().put("content", "旧")))
    }
}

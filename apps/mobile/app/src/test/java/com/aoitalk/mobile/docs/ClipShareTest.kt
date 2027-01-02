package com.aoitalk.mobile.docs

import org.junit.Assert.*
import org.junit.Test

class ClipShareTest {
    private val own = "com.aoitalk.mobile"
    private val first = "content://media/external/images/1"
    private val second = "content://media/external/images/2"

    @Test fun textAndPageTitleBecomeOneSource() {
        assertEquals(SharedClip("https://example.test/a", emptyList()), sharedClip("https://example.test/a", null, emptyList()))
        assertEquals("記事の題名\nhttps://example.test/a",
            sharedClip("https://example.test/a", " 記事の題名 ", emptyList())?.text)
        assertEquals("題名つき https://example.test/a",
            sharedClip("題名つき https://example.test/a", "題名つき", emptyList())?.text)
        assertEquals("件名だけ", sharedClip(null, "件名だけ", emptyList())?.text)
    }

    @Test fun filesKeepTheirOrderAndASubjectAloneDoesNotBecomeText() {
        val shared = requireNotNull(sharedClip(null, "IMG_0001", listOf(first, second, first)))
        assertEquals("", shared.text)
        assertEquals(listOf(first, second), shared.uris)
    }

    @Test fun emptyShareIsIgnoredButRefusedFilesAreReported() {
        assertNull(sharedClip(" \n", null, emptyList()))
        assertNull(sharedClip(null, null, emptyList()))
        assertEquals(SharedClip("", emptyList(), 2), sharedClip(null, "private", emptyList(), rejected = 2))
    }

    @Test fun onlyContentGrantedByAnotherAppIsAccepted() {
        assertTrue(acceptsShared("content", "media", own))
        assertTrue(acceptsShared("content", "com.aoitalk.mobileother.files", own))
        assertFalse(acceptsShared("file", "", own))
        assertFalse(acceptsShared("content", null, own))
        assertFalse(acceptsShared("content", "$own.updates", own))
        assertFalse(acceptsShared("content", "0@$own.updates", own))
        assertFalse(acceptsShared("content", own, own))
        assertFalse(acceptsShared("https", "example.test", own))
    }

    @Test fun aSecondShareIsAddedToTheWaitingOne() {
        val merged = SharedClip("一つ目", listOf(first), 1).merge(SharedClip("二つ目", listOf(first, second), 1))
        assertEquals(SharedClip("一つ目\n\n二つ目", listOf(first, second), 2), merged)
        assertEquals("入力", joinClipText("入力", ""))
        assertEquals("共有", joinClipText("", "共有"))
        assertEquals("同じ", joinClipText("同じ", "同じ"))
    }
}

package com.aoitalk.mobile.chat

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class FrontTouchTest {
    @Test fun onlyTheTwoFactsOfAFrontTouchAreSent() {
        val body = frontTouch("""{"type":"companion-touch","part":"head","reaction":"accept","extra":1}""")!!
        assertEquals(setOf("part", "reaction"), body.keys().asSequence().toSet())
        assertEquals("head", body.getString("part"))
        assertEquals("accept", body.getString("reaction"))
    }

    @Test fun otherMessagesAreIgnored() {
        listOf("", "[]", """{"type":"companion-say","part":"head","reaction":"accept"}""",
            """{"type":"companion-touch","part":"head"}""").forEach { assertNull(it, frontTouch(it)) }
    }
}

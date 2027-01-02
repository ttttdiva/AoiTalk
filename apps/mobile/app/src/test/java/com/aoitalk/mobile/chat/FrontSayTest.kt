package com.aoitalk.mobile.chat

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class FrontSayTest {
    @Test fun greetingPoolsByHour() {
        assertEquals(frontGreetings.getValue("morning")[0], frontGreeting(8, 0.0))
        assertEquals(frontGreetings.getValue("day")[2], frontGreeting(12, 0.99))
        assertEquals(frontGreetings.getValue("evening")[1], frontGreeting(19, 0.5))
        assertEquals(frontGreetings.getValue("night")[0], frontGreeting(23, 0.0))
        assertEquals(frontGreetings.getValue("late")[2], frontGreeting(2, 0.99))
    }
    @Test fun idleLinesCycle() {
        assertEquals(frontIdleLines[0], frontIdleLine(8))
        assertEquals(frontIdleLines[7], frontIdleLine(-1))
    }
    @Test fun sayPayloadIsRecorded() {
        val say = frontSay("おかえり！ 待ってたよ。", "happy", 0.68, "wave")
        assertEquals("companion-say", say.getString("type"))
        assertTrue(say.getBoolean("recorded"))
        assertEquals("wave", say.getString("gesture"))
        assertEquals("none", frontSay("んー、少し伸びしよっと。", "neutral", 0.4).getString("gesture"))
    }
}

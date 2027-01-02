package com.aoitalk.mobile.character

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class VelliumFormTest {
    @Test
    fun `an edit changes one nested setting and keeps the rest`() {
        val policy = JSONObject("""{"engine":"vellium","vellium":{"engine":{"mode":"balanced","retrievalTopK":6},"promptStack":[1]}}""")
        val next = policy.with(listOf("vellium", "engine", "retrievalTopK"), 9)
            .with(listOf("vellium", "session", "subsystems", "memory"), false)
        assertEquals(6, policy.at(listOf("vellium", "engine", "retrievalTopK")))
        assertEquals(9, next.at(listOf("vellium", "engine", "retrievalTopK")))
        assertEquals("balanced", next.at(listOf("vellium", "engine", "mode")))
        assertEquals(false, next.at(listOf("vellium", "session", "subsystems", "memory")))
        assertEquals(1, next.getJSONObject("vellium").getJSONArray("promptStack").length())
    }

    @Test
    fun `numbers stay inside the server ranges`() {
        assertTrue(settingsValid(JSONObject("""{"vellium":{"engine":{"contextTokenBudget":700}}}""")))
        assertFalse(settingsValid(JSONObject("""{"vellium":{"engine":{"contextTokenBudget":100}}}""")))
        assertTrue(settingsValid(JSONObject()))
    }
}

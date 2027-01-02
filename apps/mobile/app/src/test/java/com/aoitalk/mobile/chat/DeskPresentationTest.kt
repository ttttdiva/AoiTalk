package com.aoitalk.mobile.chat

import com.aoitalk.mobile.ProtocolError
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class DeskPresentationTest {
    @Test fun originalRequestUsesTheExplicitClientIdOnly() {
        val original = Line("row", "user", "依頼", "", clientId = "a")
        val other = Line("another", "user", "別依頼", "", clientId = "b")
        val response = Line("response", "assistant", "回答", "", clientId = "a", replyTo = "a")
        val mapping = deskOrigins(listOf(original,other,response))
        assertEquals(0, mapping[response.replyTo])
        assertNull(mapping["row"])
        assertEquals("依頼 本文", deskExcerpt("   依頼\n\t本文  "))
        assertEquals("あ".repeat(21) + "🌿…", deskExcerpt("あ".repeat(21) + "🌿続き"))
    }

    @Test fun settingsAreValidatedBeforeSendingAndBlankResetsToAuto() {
        assertNull(contextPatch(JSONObject().put("compaction_percent","101")))
        assertNull(contextPatch(JSONObject().put("context_window_tokens","1023")))
        assertNull(contextPatch(JSONObject().put("cache_retention","forever")))
        val patch = contextPatch(JSONObject().put("cache_reuse","auto").put("context_window_tokens","").put("max_output_tokens","1024"))!!
        assertTrue(patch.has("context_window_tokens") && patch.isNull("context_window_tokens"))
        assertEquals(1024,patch.getInt("max_output_tokens"))
        assertFalse(patch.has("retain_history_tokens"))
        assertEquals("auto",patch.getString("cache_reuse"))
    }

    @Test fun permissionsAndConfirmedRoutingRemainIndependent() {
        val input = JSONObject().put("mode","local").put("can_update",false)
            .put("runtime",JSONObject().put("state","idle"))
            .put("paused_harnesses",JSONArray(listOf("b","a")))
        assertFalse(confirmedDeskControls(input).getBoolean("can_update"))
        confirmedDeskControls(input,JSONObject().put("paused_harnesses",JSONArray(listOf("a","b"))))
        assertThrows(ProtocolError::class.java) { confirmedDeskControls(input,JSONObject().put("adult_routing_enabled",true)) }
        assertThrows(ProtocolError::class.java) { confirmedDeskControls(input,JSONObject().put("mode","cloud")) }
        assertThrows(ProtocolError::class.java) { confirmedDeskControls(input.put("can_update","false")) }
    }


}

package com.aoitalk.mobile.chat

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class SceneStateTest {
    @Test fun readsTheServerStateAndSendsTheSameFieldsBack() {
        val state = SceneState.read(JSONObject().put("outfit_stage", "underwear").put("outfit_description", "浴衣")
            .put("condition_tags", JSONArray(listOf("blush", " Blush ", "")))
            .put("location", "縁側").put("pose", "座る").put("expression", JSONObject.NULL))
        assertEquals(SceneState("underwear", "浴衣", listOf("blush"), "縁側", "座る", ""), state)
        val payload = state.payload()
        assertEquals(setOf("outfit_stage", "outfit_description", "condition_tags", "location", "pose", "expression"),
            payload.keys().asSequence().toSet())
        assertEquals("blush", payload.getJSONArray("condition_tags").getString(0))
    }

    @Test fun unknownOrMissingValuesFallBackToTheDefault() {
        assertEquals(SceneState(), SceneState.read(null))
        assertEquals("clothed", SceneState.read(JSONObject().put("outfit_stage", "other")).stage)
    }

    @Test fun tagsAreSplitOnBothCommas() {
        assertEquals(listOf("wet", "sweat", "汗"), sceneTags("wet, sweat、汗,, WET"))
    }
}

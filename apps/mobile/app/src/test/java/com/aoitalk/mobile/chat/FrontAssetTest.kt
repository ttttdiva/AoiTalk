package com.aoitalk.mobile.chat

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class FrontAssetTest {
    private val origin = "https://appassets.androidplatform.net/"

    @Test fun bothPagesReadTheirOwnFilesAndShareTheVoice() {
        assertEquals("front/home.js", frontAsset(origin + "front/home.js?v=1"))
        assertEquals("front3d/index.html", frontAsset(origin + "front3d/index.html"))
        assertEquals("front3d/model.js", frontAsset(origin + "front3d/model.js?v=2"))
        assertEquals("front3d113/index.html", frontAsset(origin + "front3d113/index.html"))
        assertEquals("front3d113/model2.js", frontAsset(origin + "front3d113/model2.js?v=2"))
        assertEquals("front3db/index.html", frontAsset(origin + "front3db/index.html"))
        assertEquals("front3db/model.js", frontAsset(origin + "front3db/model.js?v=2"))
        assertEquals("front/voice.js", frontAsset(origin + "front/voice.js"))
    }

    @Test fun nothingElseIsServed() {
        for (path in listOf("life/index.html", "front3d/voice.js", "front3d/../life/life.js", "front/"))
            assertNull(path, frontAsset(origin + path))
        assertNull(frontAsset("https://example.com/front/home.js"))
    }
}

package com.aoitalk.mobile.rig

import android.graphics.Bitmap
import android.opengl.GLES30
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer

@RunWith(AndroidJUnit4::class)
class RigEngineUnitTest {
    // Same three-vertex ABI1 model as test_seethrough_package_import.py. Its only drawable
    // is controlled by MouthOpenY, so a solid, static preview cannot pass this test.
    private fun texture(): RigTexture {
        val image = Bitmap.createBitmap(8, 8, Bitmap.Config.ARGB_8888)
        val bytes = ByteArrayOutputStream()
        try {
            image.eraseColor(0x80ff0000.toInt())
            check(image.compress(Bitmap.CompressFormat.PNG, 100, bytes))
        } finally { image.recycle() }
        return RigTexture(8, 8, bytes.toByteArray())
    }

    private fun coverage(): Int {
        val pixels = ByteBuffer.allocateDirect(64 * 64 * 4)
        GLES30.glReadPixels(0, 0, 64, 64, GLES30.GL_RGBA, GLES30.GL_UNSIGNED_BYTE, pixels)
        assertEquals(GLES30.GL_NO_ERROR, GLES30.glGetError())
        return (0 until 64 * 64).count { (pixels[it * 4 + 3].toInt() and 255) > 20 }
    }

    @Test fun fixedRuntimeDrawsAndReleasesTheVerifiedGeometryOnGles3() {
        val instrument = InstrumentationRegistry.getInstrumentation()
        val original = instrument.context.assets.open("rig-abi1.json").bufferedReader().use { it.readText() }
        val data = JSONObject().put("model", JSONObject(original)).put("manifest", JSONObject()
            .put("profile", JSONObject().put("idle", false).put("breath", false))
            .put("runtime", JSONObject().put("version", "0.1.0").put("abi", 1)))
        val surfaceData = RigAssets(data.toString(), listOf(texture()))
        val active = RigControls("fixture", state = "speaking")
        repeat(2) {
            RigSurface().use { surface ->
                surface.open(null)
                RigEngine().use { engine ->
                    val caps = engine.initialize(instrument.targetContext.assets, surfaceData)
                    assertTrue(caps.getBoolean("mouth"))
                    assertEquals("full", caps.getJSONArray("views").getString(0))
                    val audio = RigAudio.begin("fixture", byteArrayOf(), JSONArray().put(
                        JSONObject().put("start", .3).put("end", .7).put("open", 1.0)))
                    try {
                        RigAudio.position(audio, 0, true)
                        engine.draw(active, 64, 64, .033)
                        assertEquals(0, coverage())
                        RigAudio.position(audio, 450, true)
                        engine.draw(active, 64, 64, .033)
                        assertTrue("mouth-open triangle missing", coverage() > 1200)
                        RigAudio.position(audio, 800, true)
                        engine.draw(active, 64, 64, .033)
                        assertEquals(0, coverage())
                    } finally { RigAudio.end(audio) }
                }
            }
        }
    }
}

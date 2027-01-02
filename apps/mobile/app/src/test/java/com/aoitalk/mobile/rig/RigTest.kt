package com.aoitalk.mobile.rig

import com.aoitalk.mobile.sha256
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.nio.ByteBuffer
import java.nio.ByteOrder

class RigTest {
    private val data = "fixture".toByteArray()
    private fun manifest() = JSONObject().put("model_format", "seethrough-rig")
        .put("schema_version", 1).put("model_format_version", 1)
        .put("runtime", JSONObject().put("abi", 1).put("version", "0.1.0"))
        .put("profile", JSONObject()).put("model", "model.json").put("preview", "preview.png")
        .put("files", JSONArray(listOf("model.json", "preview.png", "atlas.webp").map {
            JSONObject().put("path", it).put("sha256", sha256(data)).put("size", data.size)
        }))

    @Test fun signedAtlasRequiresContentHashAndSafeLocalPath() {
        val packageData = RigManifest(manifest())
        assertTrue(packageData.verified("atlas.webp", data))
        assertFalse(packageData.verified("atlas.webp", data.reversedArray()))
        assertThrows(NoSuchElementException::class.java) { packageData.size("remote") }
        for (bad in listOf("https://elsewhere/a", "..", "../atlas.png", "model.json", "manifest.json", "%2f")) {
            val sample = manifest()
            sample.getJSONArray("files").getJSONObject(2).put("path", bad)
            assertThrows(IllegalArgumentException::class.java) { RigManifest(sample) }
        }
    }

    @Test fun continuousEyesRequiresExactDeclaredFeatureAndCanonicalCore() {
        for (n in 1..3) {
            val sample = manifest()
            val declaration = sample.getJSONObject("runtime").put("version", "0." + (n + 1) + ".0")
            assertThrows(IllegalArgumentException::class.java) { RigManifest(sample) }
            declaration.put("requires", JSONArray().put("continuous-eyes-v$n"))
            RigManifest(sample)
            declaration.put("core_ref", "other")
            assertThrows(IllegalArgumentException::class.java) { RigManifest(sample) }
        }
    }

    @Test fun waveUsesPlayerTimeAndStopsWithItsOwner() {
        val wav = ByteBuffer.allocate(44 + 1024).order(ByteOrder.LITTLE_ENDIAN)
        wav.putInt(0x46464952).putInt(wav.capacity() - 8).putInt(0x45564157)
        wav.putInt(0x20746d66).putInt(16).putShort(1).putShort(1).putInt(16000)
            .putInt(32000).putShort(2).putShort(16)
            .putInt(0x61746164).putInt(1024)
        repeat(512) { wav.putShort(10_000) }
        val id = RigAudio.begin("subject", wav.array())
        try {
            RigAudio.position(id, 0, true)
            assertEquals(1.0, RigAudio.sample("subject")!!.getDouble("open"), .0001)
            RigAudio.position(id, 32, true)
            assertEquals(0.0, RigAudio.sample("subject")!!.getDouble("open"), .0001)
            RigAudio.position(id, 0, false)
            assertNull(RigAudio.sample("subject"))
        } finally { RigAudio.end(id) }
    }

    @Test fun visemesObeyBoundariesAndIgnoreStaleAudioCallbacks() {
        val id = RigAudio.begin("subject", byteArrayOf())
        val next = RigAudio.begin("subject", byteArrayOf(), JSONArray().put(JSONObject()
            .put("start", .1).put("end", .17).put("open", .8).put("shape", -.1)))
        try {
            RigAudio.position(next, 100, true)
            RigAudio.position(id, 999, false)
            RigAudio.end(id)
            assertEquals(.8, RigAudio.sample("subject")!!.getDouble("open"), .0001)
            assertNull(RigAudio.sample("other"))
            RigAudio.position(next, 170, true)
            assertEquals(0.0, RigAudio.sample("subject")!!.getDouble("open"), .0001)
        } finally { RigAudio.end(next) }
    }
}

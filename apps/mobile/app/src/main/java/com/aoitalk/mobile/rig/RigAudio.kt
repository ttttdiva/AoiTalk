package com.aoitalk.mobile.rig

import org.json.JSONArray
import org.json.JSONObject
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.sqrt

/** Receives the player's actual media clock, without opening a microphone or another player. */
object RigAudio {
    private class Stream(val id: Long, val wave: ByteArray, val visemes: JSONArray?) {
        var position = 0L
        var playing = false
        private val view = ByteBuffer.wrap(wave).order(ByteOrder.LITTLE_ENDIAN)
        private var format = 0
        private var channels = 0
        private var sampleRate = 0
        private var depth = 0
        private var start = 0
        private var end = 0

        fun decode() {
            if (wave.size < 44 || view.getInt(0) != 0x46464952 || view.getInt(8) != 0x45564157) return
            var i = 12
            while (i <= wave.size - 8) {
                val tag = view.getInt(i)
                val count = view.getInt(i + 4)
                i += 8
                if (count !in 0..wave.size - i) return
                if (tag == 0x20746d66 && count >= 16) {
                    format = view.getShort(i).toInt()
                    channels = view.getShort(i + 2).toInt()
                    sampleRate = view.getInt(i + 4)
                    depth = view.getShort(i + 14).toInt()
                }
                if (tag == 0x61746164) {
                    start = i
                    end = i + count
                }
                i += count + count % 2
            }
        }

        fun sample(): JSONObject {
            val result = JSONObject().put("open", 0.0).put("form", 0.0)
            if (visemes != null && visemes.length() > 0) {
                val time = position / 1000.0
                for (i in 0 until visemes.length()) {
                    val v = visemes.optJSONObject(i) ?: continue
                    if (time >= v.optDouble("start") && time < v.optDouble("end")) {
                        result.put("open", v.optDouble("open", 0.0).coerceIn(0.0, 1.0))
                        result.put("form", v.optDouble("shape", 0.0).coerceIn(-1.0, 1.0))
                        break
                    }
                }
                return result
            }
            if (channels !in 1..8 || sampleRate !in 8000..192000 || start == 0 ||
                !(format == 1 && depth == 16 || format == 3 && depth == 32)) return result
            val stride = channels * (depth / 8)
            val offset = start + position.coerceIn(0L, 86_400_000L) * sampleRate / 1000 * stride
            if (offset >= end) return result
            var i = offset.toInt()
            var sum = 0.0
            var count = 0
            while (i + stride <= end && count < 512) {
                val sample = if (format == 1) view.getShort(i) / 32768.0 else view.getFloat(i).toDouble()
                if (sample.isFinite()) sum += sample * sample
                count++
                i += stride
            }
            return result.put("open", ((sqrt(sum / count.coerceAtLeast(1)) - .012) * 7).coerceIn(0.0, 1.0))
        }
    }

    private val playing = mutableMapOf<String, Stream>()
    private var counter = 0L
    @Synchronized fun begin(character: String, wav: ByteArray, visemes: JSONArray? = null): Long {
        val stream = Stream(++counter, wav, visemes)
        stream.decode()
        playing[character] = stream
        return stream.id
    }
    @Synchronized fun position(owner: Long, positionMs: Long, playing: Boolean) {
        this.playing.values.firstOrNull { it.id == owner }?.apply {
            position = positionMs.coerceAtLeast(0)
            this.playing = playing
        }
    }
    @Synchronized fun end(owner: Long) { playing.entries.removeAll { it.value.id == owner } }
    @Synchronized internal fun sample(character: String): JSONObject? =
        playing[character]?.takeIf { it.playing }?.sample()
}

package com.aoitalk.mobile.chat

import java.time.Instant
import java.time.ZoneId
import org.json.JSONArray
import org.json.JSONObject

// The work seeds and elapsed milliseconds match apps/web/src/features/companion/life.ts.
private val durations = linkedMapOf("write" to 12, "read" to 18, "music" to 8, "rest" to 6, "draw" to 10)
    .mapValues { it.value * 60_000L }

private fun seedAt(time: Long): Int {
    val x = (time xor (time ushr 32)).toInt() * 0x9e3779b1.toInt()
    return (x xor (x ushr 16)) and Int.MAX_VALUE
}

internal class WorkRandom(private var seed: Int) {
    fun next(): Double {
        seed = 1664525 * seed + 1013904223
        return seed.toUInt().toDouble() / 4294967296.0
    }
}

private fun decide(activity: String, elapsed: Map<String, Long>, time: Long): String {
    val random = WorkRandom(seedAt(time))
    val hour = Instant.ofEpochMilli(time).atZone(ZoneId.systemDefault()).hour
    val night = hour < 6 || hour >= 22
    val energy = if (night) 0.2 else 0.65
    return durations.keys.filterNot { it == activity }.maxBy { next ->
        val need = when (next) {
            "rest" -> (1 - energy) * 0.9
            "music" -> 0.35
            "write" -> energy * 0.6
            "draw" -> energy * 0.5
            else -> if (night) 0.55 else 0.4
        }
        need + random.next() + elapsed.getValue(next).toDouble() / durations.getValue(next) * 0.6
    }
}

private fun work(kind: String, time: Long): JSONObject {
    val seed = seedAt(time)
    val names = if (kind == "music") listOf("小夜曲", "子守唄", "四小節", "オルゴール") else listOf("水鏡", "湖畔", "月影", "さざ波")
    val color = listOf("茜色", "薄明", "花霞", "群青", "琥珀", "春風", "桜色", "朝露")[(seed ushr 8) % 8]
    return JSONObject().put("kind", kind).put("id", "$kind-$time").put("createdAt", time).put("seed", seed)
        .put("title", color + "の" + names[(seed ushr 16) % 4])
}

internal fun CompanionHome.advance(
    now: Long, paused: Boolean = false, choose: String? = null, finish: String? = null,
): CompanionHome {
    val life = state.optJSONObject("life") ?: JSONObject()
    val times = life.optJSONObject("elapsed")
    val elapsed = durations.mapValues { (key, length) ->
        times?.optLong(key)?.takeIf { it in 0 until length } ?: 0L
    }.toMutableMap()
    val stored = life.optJSONArray("works") ?: JSONArray()
    val works = (0 until stored.length()).mapNotNull(stored::optJSONObject).toMutableList()
    var cursor = life.optLong("updatedAt", now).coerceIn(now - 86_400_000L, now)
    var active = activity
    while (!paused && cursor < now) {
        val left = durations.getValue(active) - elapsed.getValue(active)
        if (now - cursor < left) {
            elapsed[active] = elapsed.getValue(active) + now - cursor
            break
        }
        cursor += left
        elapsed[active] = 0L
        if ((active == "draw" || active == "music") && works.size < 128 &&
            (works.isEmpty() || cursor - works.first().optLong("createdAt") >= 14_400_000L)) {
            works.add(0, work(active, cursor))
        }
        active = decide(active, elapsed, cursor)
    }
    if (choose != null && choose in durations) active = choose
    if ((finish == "music" || finish == "draw") && works.size < 128 &&
        works.none { it.optString("id") == "$finish-$now" }) {
        works.add(0, work(finish, now))
        elapsed[finish] = 0L
    }
    return edit("life", JSONObject(life.toString()).put("activity", active).put("updatedAt", now)
        .put("elapsed", JSONObject(elapsed)).put("works", JSONArray(works))
        .put("progress", elapsed.getValue(active).toDouble() / durations.getValue(active)))
}

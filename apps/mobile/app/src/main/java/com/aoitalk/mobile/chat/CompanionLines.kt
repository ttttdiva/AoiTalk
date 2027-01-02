package com.aoitalk.mobile.chat

import com.aoitalk.mobile.MobileClient
import org.json.JSONArray
import org.json.JSONException
import org.json.JSONObject

/** 鳴花ヒメがためているセリフ。Web の lines.ts と同じ場面名で、サーバーが持つ物をそのまま使う。 */
internal data class StockedLine(val id: String, val text: String, val face: String, val motion: String,
    /** Its voice is made already. */
    val voiced: Boolean = false)

internal const val LINE_CHARACTER = "meika_hime"

/** 声を受け取って、口を合わせて鳴らせる画面。ほかの3Dは本体で鳴らす。 */
internal val speakingPages = setOf("front", "front3d113")

internal fun lineStock(reply: JSONObject): Map<String, List<StockedLine>> {
    val lines = reply.optJSONArray("lines") ?: return emptyMap()
    return (0 until lines.length()).mapNotNull(lines::optJSONObject)
        .filter { it.optString("state") == "active" && it.optString("id").isNotEmpty() }
        .groupBy({ it.optString("scene") }) {
            StockedLine(it.optString("id"), it.optString("text"), it.optString("face"), it.optString("motion"),
                it.optBoolean("voiced"))
        }
}

/** The stock in the shape the pages read. */
internal fun Map<String, List<StockedLine>>.page(): JSONObject = JSONObject().also { all ->
    forEach { (scene, lines) ->
        all.put(scene, JSONArray(lines.map {
            JSONObject().put("id", it.id).put("text", it.text).put("face", it.face).put("motion", it.motion)
        }))
    }
}

/** A line of [scene] that was not said lately. */
internal fun Map<String, List<StockedLine>>.pick(scene: String, recent: MutableList<String>): StockedLine? {
    // While she thinks, only a line whose voice is ready is heard before the answer.
    val pool = this[scene].orEmpty().filter { '{' !in it.text }
        .let { all -> if (scene == "wait") all.filter { it.voiced }.ifEmpty { all } else all }
    val line = (pool.filter { it.text !in recent }.ifEmpty { pool }).randomOrNull() ?: return null
    recent += line.text
    while (recent.size > 12) recent.removeAt(0)
    return line
}

internal fun greetingScene(hour: Int): String = when {
    hour in 5 until 11 -> "greet.morning"; hour in 11 until 17 -> "greet.day"
    hour in 17 until 22 -> "greet.evening"; hour >= 22 -> "greet.night"; else -> "greet.late"
}

/** A line the page chose for a touch, or null for anything else. */
internal fun frontLine(message: String): JSONObject? = try {
    JSONObject(message).takeIf { it.optString("type") == "companion-line-used" && it.optString("id").isNotEmpty() }
} catch (_: JSONException) { null }

internal suspend fun lineVoice(client: MobileClient, id: String): ByteArray =
    client.mediaBytes("/api/companion/lines/$id/voice", 2 * 1024 * 1024)

internal suspend fun linesUsed(client: MobileClient, id: String) {
    client.send("POST", "/api/companion/lines/used",
        JSONObject().put("character", LINE_CHARACTER).put("ids", JSONArray(listOf(id))))
}

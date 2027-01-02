package com.aoitalk.mobile.chat

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.segment
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject

internal val outfitStages = linkedMapOf(
    "clothed" to "着衣", "disheveled" to "はだけ", "partially_undressed" to "半脱ぎ",
    "underwear" to "下着", "undressed" to "脱衣",
)
internal val conditionChoices = linkedMapOf(
    "torn clothes" to "破れ", "wet" to "濡れ", "wet clothes" to "着衣濡れ",
    "dirty clothes" to "汚れ", "sweat" to "汗", "blush" to "赤面",
)

/** Outfit and scene of one character conversation, as the server keeps them. */
internal data class SceneState(
    val stage: String = "clothed",
    val outfit: String = "",
    val tags: List<String> = emptyList(),
    val location: String = "",
    val pose: String = "",
    val expression: String = "",
) {
    fun payload(): JSONObject = JSONObject()
        .put("outfit_stage", stage)
        .put("outfit_description", outfit)
        .put("condition_tags", JSONArray(tags))
        .put("location", location)
        .put("pose", pose)
        .put("expression", expression)

    companion object {
        fun read(row: JSONObject?): SceneState {
            if (row == null) return SceneState()
            fun text(key: String) = row.opt(key) as? String ?: ""
            val tags = row.optJSONArray("condition_tags")
            return SceneState(
                text("outfit_stage").takeIf { it in outfitStages } ?: "clothed",
                text("outfit_description"),
                sceneTags((0 until (tags?.length() ?: 0)).joinToString(",") { tags!!.optString(it) }),
                text("location"), text("pose"), text("expression"),
            )
        }
    }
}

/** Comma separated words, without blanks and repeats. */
internal fun sceneTags(text: String): List<String> =
    text.split(',', '、').map { it.trim() }.filter { it.isNotEmpty() }.distinctBy { it.lowercase() }

@Composable
internal fun SceneStatePage(client: MobileClient, session: String, close: () -> Unit) {
    val path = "/api/conversations/" + segment(session) + "/outfit-state"
    val scope = rememberCoroutineScope()
    var state by remember(session) { mutableStateOf<SceneState?>(null) }
    var tags by remember(session) { mutableStateOf("") }
    var busy by remember(session) { mutableStateOf(true) }
    var note by remember(session) { mutableStateOf<String?>(null) }
    var failed by remember(session) { mutableStateOf<String?>(null) }
    var attempt by remember(session) { mutableIntStateOf(0) }
    fun request(done: String?, call: suspend () -> JSONObject) {
        busy = true
        note = null
        failed = null
        scope.launch {
            try {
                val next = SceneState.read(call().optJSONObject("scene_state"))
                state = next
                tags = next.tags.joinToString(", ")
                note = done
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                failed = description(e)
            } finally { busy = false }
        }
    }
    LaunchedEffect(session, attempt) { request(null) { client.get(path).obj().checked() } }
    Panel("衣装と状態", close, buttons = {
        TextButton({ request("初期の状態に戻しました。") { client.send("DELETE", path).obj().checked() } },
            enabled = !busy && state != null) { Text("リセット") }
        Button({
            val next = state?.copy(tags = sceneTags(tags)) ?: return@Button
            request("保存しました。") { client.send("PUT", path, next.payload()).obj().checked() }
        }, enabled = !busy && state != null) { Text("保存") }
    }) {
        if (busy) LinearProgressIndicator(Modifier.fillMaxWidth())
        Notice(failed, if (state == null) ({ attempt++ }) else ({ failed = null }), if (state == null) "再試行" else "閉じる")
        note?.let { Note(it) }
        val current = state ?: return@Panel
        Text("衣装の段階", style = MaterialTheme.typography.titleSmall)
        HorizontalChoices {
            outfitStages.forEach { (id, label) ->
                FilterChip(current.stage == id, { state = current.copy(stage = id) }, { Text(label) }, enabled = !busy)
            }
        }
        Text("状態", style = MaterialTheme.typography.titleSmall)
        HorizontalChoices {
            val chosen = sceneTags(tags)
            conditionChoices.forEach { (id, label) ->
                val on = chosen.any { it.equals(id, true) }
                FilterChip(on, {
                    tags = (if (on) chosen.filterNot { it.equals(id, true) } else chosen + id).joinToString(", ")
                }, { Text(label) }, enabled = !busy)
            }
        }
        @Composable
        fun field(label: String, value: String, edit: (String) -> Unit) {
            OutlinedTextField(value, edit, Modifier.fillMaxWidth().padding(top = 6.dp), enabled = !busy,
                label = { Text(label) })
        }
        field("タグ一覧（カンマ区切り）", tags) { tags = it }
        field("衣装の説明", current.outfit) { state = current.copy(outfit = it) }
        field("場所", current.location) { state = current.copy(location = it) }
        field("姿勢", current.pose) { state = current.copy(pose = it) }
        field("表情", current.expression) { state = current.copy(expression = it) }
    }
}

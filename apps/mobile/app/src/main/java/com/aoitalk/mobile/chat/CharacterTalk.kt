package com.aoitalk.mobile.chat

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.RequestError
import com.aoitalk.mobile.stringOrNull
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject

internal data class Speaker(val slug: String, val name: String)

internal fun decodeSpeakers(data: JSONObject): List<Speaker> =
    data.objList("characters").map { Speaker(it.textValue("slug"), it.textValue("name")) }

/**
 * The next speaker of a group without a new message, and the automatic conversation:
 * the same turn repeated (Vellium nextCharacterTurn, apps/web/src/features/chat/personal/AutoTalk.tsx).
 */
@Composable
internal fun SpeakerBar(client: MobileClient, chat: Conversations, room: Room, enabled: Boolean, talking: (Boolean) -> Unit) {
    val path = threadPath(room.thread.id) + "/next-turn"
    val scope = rememberCoroutineScope()
    val last = room.lines.lastOrNull()?.id
    var speakers by remember(room.thread.id) { mutableStateOf<List<Speaker>>(emptyList()) }
    var turns by remember { mutableStateOf("5") }
    var now by remember(room.thread.id) { mutableStateOf<Triple<String, Int, Int>?>(null) }
    var stopping by remember { mutableStateOf(false) }
    var error by remember(room.thread.id) { mutableStateOf<String?>(null) }
    LaunchedEffect(room.thread.id, last) {
        try { speakers = decodeSpeakers(client.get(path).obj()) } catch (e: Exception) {
            if (e is CancellationException) throw e
        }
    }
    val total = turns.toIntOrNull()?.takeIf { it in 1..50 }
    fun begin(count: Int, chosen: Speaker?) {
        if (now != null) return
        stopping = false
        error = null
        talking(true)
        scope.launch {
            try {
                for (done in 0 until count) {
                    if (stopping) break
                    val next = chosen ?: decodeSpeakers(client.get(path).obj()).firstOrNull() ?: break
                    now = Triple(next.name, done, count)
                    client.send("POST", path, JSONObject().put("character", next.slug).put("auto", chosen == null))
                    chat.refreshRoom()
                    if (done + 1 < count && !stopping) delay(500)
                }
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                error = (e as? RequestError)?.message ?: description(e)
                chat.refreshRoom()
            } finally {
                now = null
                talking(false)
            }
        }
    }
    if (speakers.isEmpty()) return
    val current = now
    if (current != null) {
        Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(current.first + "が話しています…" + if (current.third > 1) "　${current.second + 1} / ${current.third}" else "",
                Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
            if (current.third > 1) TextButton({ stopping = true }, enabled = !stopping) {
                Text(if (stopping) "この発言で終了" else "停止")
            }
        }
        LinearProgressIndicator(Modifier.fillMaxWidth())
    } else HorizontalChoices {
        speakers.forEach { row -> AssistChip({ begin(1, row) }, { Text(row.name) }, enabled = enabled) }
        if (speakers.size > 1) {
            OutlinedTextField(turns, { turns = it.take(2) }, Modifier.width(76.dp), singleLine = true, enabled = enabled,
                label = { Text("回数") }, keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number))
            FilledTonalButton({ total?.let { begin(it, null) } }, enabled = enabled && total != null) { Text("自動会話") }
        }
    }
    Notice(error, { error = null }, "閉じる")
}

/** Counts the switch changes, so a bar still shown under the page asks again. */
private var switched by mutableIntStateOf(0)

/** Reply suggestions of the newest answer, made once per answer while the owner has them on. */
@Composable
internal fun SuggestionBar(client: MobileClient, room: Room, enabled: Boolean, pick: (String) -> Unit) {
    val last = room.lines.lastOrNull()?.takeIf { it.role == "assistant" }?.id
    var rows by remember(last) { mutableStateOf<List<String>>(emptyList()) }
    LaunchedEffect(room.thread.id, last, enabled, switched) {
        if (last == null || !enabled) return@LaunchedEffect
        try {
            if (client.get(PREFERENCES).obj().opt("replySuggestionsEnabled") != true) {
                rows = emptyList()
                return@LaunchedEffect
            }
            if (rows.isNotEmpty()) return@LaunchedEffect
            rows = client.send("POST", threadPath(room.thread.id) + "/reply-suggestions", JSONObject()).obj().strings("suggestions")
        } catch (e: Exception) {
            if (e is CancellationException) throw e
        }
    }
    if (rows.isNotEmpty() && enabled) HorizontalChoices {
        rows.forEach { row -> SuggestionChip({ pick(row) }, { Text(row, maxLines = 2) }) }
        TextButton({ rows = emptyList() }) { Text("閉じる") }
    }
}

internal const val PREFERENCES = "/api/character-chat/preferences"

private class ContextDraft(view: JSONObject) {
    private val config = view.optJSONObject("config") ?: JSONObject()
    private val effective = view.optJSONObject("effective") ?: JSONObject()
    var window by mutableStateOf(effective.optInt("contextWindowSize").toString())
    var reserve by mutableStateOf(view.optInt("reservedOutputTokens").toString())
    var messages by mutableStateOf(effective.optInt("maxMessages").toString())
    var reasoning by mutableStateOf(effective.opt("includeReasoning") != false)
    var summary by mutableStateOf(config.stringOrNull("summary") ?: effective.stringOrNull("summary").orEmpty())
    var excluded by mutableStateOf(config.optJSONArray("excludedMessageIds")?.let { list -> List(list.length()) { list.optString(it) } }.orEmpty().toSet())
    val valid get() = window.toIntOrNull()?.let { it in 512..2_097_152 } == true &&
        reserve.toIntOrNull()?.let { it in 1..131_072 } == true && messages.toIntOrNull()?.let { it in 0..10_000 } == true

    fun encode(): JSONObject = JSONObject(config.toString()).put("contextWindowSize", window.toInt()).put("maxOutputTokens", reserve.toInt())
        .put("maxMessages", messages.toInt()).put("includeReasoning", reasoning).put("summary", summary)
        .put("excludedMessageIds", JSONArray(excluded.toList()))
}

/** What the next answer will be sent, and this conversation's limits, summary and left-out messages. */
@Composable
internal fun ContextPage(client: MobileClient, session: String, draft: String, close: () -> Unit) {
    val base = threadPath(session)
    val scope = rememberCoroutineScope()
    var view by remember(session) { mutableStateOf<JSONObject?>(null) }
    var edit by remember(session) { mutableStateOf<ContextDraft?>(null) }
    var suggestions by remember(session) { mutableStateOf<Boolean?>(null) }
    var busy by remember(session) { mutableStateOf(false) }
    var error by remember(session) { mutableStateOf<String?>(null) }
    fun act(work: suspend () -> Unit) {
        if (busy) return
        busy = true
        error = null
        scope.launch {
            try {
                work()
                val next = client.send("POST", "$base/context/preview", JSONObject().put("draft", draft)).obj()
                view = next
                edit = ContextDraft(next)
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                error = (e as? RequestError)?.message ?: description(e)
            } finally { busy = false }
        }
    }
    LaunchedEffect(session) { act { suggestions = client.get(PREFERENCES).obj().opt("replySuggestionsEnabled") == true } }
    Panel("文脈の管理", close, buttons = {
        TextButton({ act { client.send("PATCH", "$base/context", JSONObject().put("reset", true)) } }, enabled = !busy && view != null) { Text("既定に戻す") }
        Button({ edit?.let { value -> act { client.send("PATCH", "$base/context", JSONObject().put("config", value.encode())) } } },
            enabled = !busy && edit?.valid == true) { Text("適用") }
    }) {
        if (busy) LinearProgressIndicator(Modifier.fillMaxWidth())
        Notice(error, { act {} })
        suggestions?.let { on ->
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Text("返信の候補を出す", Modifier.weight(1f))
                Switch(on, { next -> act {
                    suggestions = client.send("PATCH", PREFERENCES, JSONObject().put("replySuggestionsEnabled", next)).obj()
                        .opt("replySuggestionsEnabled") == true
                    switched++
                } }, enabled = !busy)
            }
        }
        val current = view ?: return@Panel
        val value = edit ?: return@Panel
        val window = current.optJSONObject("effective")?.optInt("contextWindowSize") ?: 0
        val used = current.optInt("inputTokens")
        Text("約 $used / $window トークン", style = MaterialTheme.typography.titleMedium)
        LinearProgressIndicator({ if (window > 0) (used.toFloat() / window).coerceIn(0f, 1f) else 0f }, Modifier.fillMaxWidth())
        if (current.opt("overBudget") == true) Notice("上限を超えています。会話を圧縮するか、発言を外してください。")
        OutlinedButton({ act { client.send("POST", "$base/compress", JSONObject()) } },
            enabled = !busy && current.children("history").size > 1) { Text("会話を圧縮") }
        @Composable
        fun number(label: String, text: String, change: (String) -> Unit) = OutlinedTextField(text, change, Modifier.fillMaxWidth(),
            enabled = !busy, singleLine = true, label = { Text(label) },
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number))
        number("文脈の上限（トークン）", value.window) { value.window = it }
        number("返答用に空ける量（トークン）", value.reserve) { value.reserve = it }
        number("送る発言の上限（0 で制限なし）", value.messages) { value.messages = it }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Checkbox(value.reasoning, { value.reasoning = it }, enabled = !busy)
            Text("過去の推論も送る")
        }
        OutlinedTextField(value.summary, { value.summary = it }, Modifier.fillMaxWidth(), enabled = !busy, minLines = 3, label = { Text("要約") })
        Text("送る発言", style = MaterialTheme.typography.titleSmall)
        current.children("history").filter { it.textValue("id") != "__draft__" }.asReversed().forEach { row ->
            val id = row.textValue("id")
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Checkbox(id !in value.excluded, { on -> value.excluded = if (on) value.excluded - id else value.excluded + id }, enabled = !busy)
                Column(Modifier.weight(1f)) {
                    Text(row.textValue("content"), maxLines = 2, style = MaterialTheme.typography.bodyMedium)
                    if (row.opt("included") != true) Note("今は送りません")
                }
            }
        }
    }
}

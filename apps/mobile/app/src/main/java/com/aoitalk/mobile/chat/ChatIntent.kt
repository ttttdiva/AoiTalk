package com.aoitalk.mobile.chat

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.selection.selectable
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.ProtocolError
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.withTimeout
import org.json.JSONObject

internal data class IntentLabel(val id: String, val title: String, val score: Double)
internal data class IntentSelection(val session: String, val project: String?, val original: String, val label: IntentLabel) {
    fun apply(room: Room): String {
        if (room.thread.id != session || room.thread.projectId != project || room.draft.text != original || room.direct) {
            throw DeliveryError("会話または入力が変わりました。もう一度確認してください。")
        }
        return original.trim() + "\n\n[意図: " + label.title + "]"
    }
}

internal fun intentLabels(data: JSONObject): List<IntentLabel> {
    data.requiredStr("model")
    val list = data.objList("candidates").map {
        val key = it.requiredStr("id")
        val label = it.requiredStr("label")
        val score = (it.opt("score") as? Number)?.toDouble() ?: throw ProtocolError()
        if (!key.matches(Regex("[a-z_]{1,40}")) || label.length > 80 || score !in 0.0..1.0 ||
            label.any { c -> c == '[' || c == ']' || c.isISOControl() }) throw ProtocolError()
        IntentLabel(key, label, score)
    }
    if (list.size !in 2..32 || list.map { it.id }.toSet().size != list.size) throw ProtocolError()
    return list.sortedByDescending { it.score }
}

/** One lookup budget per unchanged draft. Opening never dispatches or rewrites a message. */
internal class DraftIntent(private val thread: Thread, val text: String) {
    var attempts = 0
        private set
    var choices: List<IntentLabel> = emptyList()
        private set

    suspend fun load(client: MobileClient): List<IntentLabel> {
        if (choices.isNotEmpty()) return choices
        if (text.codePointCount(0, text.length) > 4000) throw DeliveryError("意図確認は 4,000 文字以内の本文に対応します。")
        if (attempts >= 3) throw DeliveryError("意図確認の上限に達しました。本文は保持しています。")
        attempts++
        val body = JSONObject().put("text", text).ifPresent("session_id", thread.id.takeUnless { thread.local })
            .ifPresent("project_id", thread.projectId)
        choices = intentLabels(withTimeout(20_000) { client.send("POST", "/api/chat/intent-candidates", body).obj() })
        return choices
    }

    fun select(item: IntentLabel): IntentSelection {
        if (item !in choices) throw ProtocolError()
        return IntentSelection(thread.id, thread.projectId, text, item)
    }
}

@Composable
internal fun IntentPanel(client: MobileClient, request: DraftIntent, close: () -> Unit, send: (IntentSelection) -> Unit) {
    var choices by remember(request) { mutableStateOf(request.choices) }
    var selected by remember(request) { mutableStateOf<IntentLabel?>(null) }
    var error by remember(request) { mutableStateOf<String?>(null) }
    var retry by remember(request) { mutableIntStateOf(0) }
    LaunchedEffect(request, retry) {
        try { choices = request.load(client) }
        catch (e: Exception) {
            if (e is CancellationException && e !is TimeoutCancellationException) throw e
            error = if (e is TimeoutCancellationException) "意図候補の取得がタイムアウトしました。" else description(e)
        }
    }
    Panel("送信する意図を選択", close, buttons = {
        Button({
            selected?.let { send(request.select(it)) }
            close()
        }, enabled = selected != null) { Text("意図を添えて送信") }
    }) {
        Text(request.text.take(300) + if (request.text.length > 300) "…" else "")
        if (error == null && choices.isEmpty()) LinearProgressIndicator(Modifier.fillMaxWidth())
        if (error != null) {
            Notice(error, if (request.attempts in 1..2) ({ error = null; retry++ }) else null)
        }
        for (option in choices) {
            Row(Modifier.fillMaxWidth().selectable(selected == option, role = Role.RadioButton,
                onClick = { selected = option }).heightIn(min = 48.dp),
                verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                RadioButton(selected == option, onClick = null)
                Text(option.title)
            }
        }
    }
}

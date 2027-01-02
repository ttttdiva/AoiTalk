package com.aoitalk.mobile.operations

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import org.json.JSONArray
import org.json.JSONObject
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter

/** Content and draft state never live outside the current signed-in client. */
@Composable
fun OperationsScreen(client: MobileClient, open: (String) -> Unit, initialAutomations: Boolean = false) {
    val work = LocalWorkLinks.current.store
    if (initialAutomations && work != null) {
        Automations(client, open) { open("apps") }
    } else {
        if (work != null) ItemRow("AoiDots") { open("preferences/models") }
        AppsScreen(client, open)
    }
}

@Composable
internal fun WorkSettings(client: MobileClient, open: (String) -> Unit, close: () -> Unit) {
    val work = LocalWorkLinks.current.store
    var page by rememberSaveable { mutableStateOf("") }
    fun up() { page = "" }
    BackHandler(page.isNotEmpty()) { up() }
    if (work == null) {
        ModelPolicy(client, close)
        return
    }
    when (page) {
        "agents" -> Agents(client, open, ::up)
        "models" -> ModelPolicy(client, ::up)
        "resources" -> Resources(client, open, ::up)
        "skills" -> SkillList(client, ::up)
        "tools" -> com.aoitalk.mobile.settings.Mcp(client)
        "usage" -> com.aoitalk.mobile.settings.Usage(client)
        "auto" -> Automations(client, open, ::up)
        else -> Sheet {
            ItemRow("モデルの選出ルールと優先設定") { page = "models" }
            ItemRow("担当者一覧") { page = "agents" }
            WorkerLimit(client)
            ItemRow("利用枠") { page = "usage" }
            ItemRow("自動化") { page = "auto" }
            ItemRow("共有リソース") { page = "resources" }
            ItemRow("スキル") { page = "skills" }
            ItemRow("外部ツールと MCP") { page = "tools" }
            ItemRow("サーバーと用途別モデル") { open("device") }
        }
    }
}

@Composable
private fun WorkerLimit(client: MobileClient) {
    val online by client.online.collectAsStateWithLifecycle()
    val action = rememberAction(client)
    val path = "/api/aoidots/kanban"
    if (!online) {
        Notice("同時に動く担当の数　オフライン")
        return
    }
    Load(client, action.revision, fetch = {
        val data = client.get(path).obj()
        Triple(data.getInt("max_concurrent"), data.getInt("max_concurrent_limit"), data.flag("can_update"))
    }) { (current, limit, editable) ->
        val enabled = editable && !action.busy
        fun set(count: Int) = action.run {
            client.send("PATCH", path, JSONObject().put("max_concurrent", count))
            action.refresh()
        }
        Text("同時に動く担当の数", style = MaterialTheme.typography.bodyMedium)
        Row(verticalAlignment = Alignment.CenterVertically) {
            TextButton({ set(current - 1) }, enabled = enabled && current > 1) { Text("減らす") }
            Text("${current}人")
            TextButton({ set(current + 1) }, enabled = enabled && current < limit) { Text("増やす") }
        }
        ActionStatus(action)
    }
}

@Composable
fun PreferencesScreen(client: MobileClient, open: (String) -> Unit, models: Boolean = false) {
    var page by remember(client, models) { mutableStateOf(if (models) "models" else "") }
    fun close() { page = "" }
    BackHandler(page.isNotEmpty()) { close() }
    when (page) {
        "models" -> WorkSettings(client, open, ::close)
        "profile" -> ProfilePreferences(client, ::close)
        "embedding" -> EmbeddingSettings(client, ::close)
        "characters" -> SharedCharacters(client, ::close)
        "notifications" -> NotificationPreferences(client, ::close)
        else -> Sheet {
            ItemRow("プロフィール", client.username) { page = "profile" }
            ItemRow("タスクの通知") { page = "notifications" }
            ItemRow("共有キャラクター") { page = "characters" }
            ItemRow("AoiDots") { page = "models" }
            ItemRow("意味検索") { page = "embedding" }
            ItemRow("記憶") { open("memory") }
            ItemRow("アプリ") { open("apps") }
        }
    }
}

@Composable
internal fun PageTitle(name: String, back: () -> Unit, refresh: (() -> Unit)? = null) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        TextButton(back) { Text("戻る") }
        Text(name, Modifier.weight(1f), style = MaterialTheme.typography.titleMedium)
        if (refresh != null) TextButton(refresh) { Text("再取得") }
    }
}

@Composable
internal fun Section(text: String) {
    Text(text, Modifier.padding(top = 8.dp), style = MaterialTheme.typography.titleMedium,
        color = MaterialTheme.colorScheme.primary)
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun Choices(content: @Composable FlowRowScope.() -> Unit) {
    FlowRow(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp), content = content)
}

@Composable
internal fun Confirm(
    title: String,
    body: String,
    confirm: String,
    dismiss: () -> Unit,
    accept: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = dismiss,
        title = { Text(title) },
        text = { Text(body) },
        confirmButton = { TextButton({ dismiss(); accept() }) { Text(confirm) } },
        dismissButton = { TextButton(dismiss) { Text("キャンセル") } },
    )
}

@Composable
internal fun ToggleLine(label: String, checked: Boolean, enabled: Boolean, change: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).toggleable(
        value = checked, enabled = enabled, role = Role.Switch, onValueChange = change,
    ), verticalAlignment = Alignment.CenterVertically) {
        Text(label, Modifier.weight(1f), style = MaterialTheme.typography.bodyLarge)
        Switch(checked = checked, onCheckedChange = null, enabled = enabled)
    }
}

internal fun JSONObject.required(key: String): String = stringOrNull(key) ?: throw ProtocolError()

internal fun JSONObject.flag(key: String): Boolean = opt(key) as? Boolean ?: throw ProtocolError()

internal fun JSONObject.strings(key: String): List<String> {
    if (isNull(key)) return emptyList()
    val values = getJSONArray(key)
    return List(values.length()) { values.get(it) as? String ?: throw ProtocolError() }
}

internal fun JSONObject.optionalRows(key: String) = if (isNull(key)) emptyList() else getJSONArray(key).objects()

internal fun stamp(raw: String?): String {
    if (raw.isNullOrBlank()) return "未設定"
    val time = runCatching { OffsetDateTime.parse(raw) }.getOrElse {
        runCatching { LocalDateTime.parse(raw).atOffset(ZoneOffset.UTC) }.getOrNull() ?: return raw
    }
    return DateTimeFormatter.ofPattern("yyyy/MM/dd HH:mm").format(time.atZoneSameInstant(ZoneId.systemDefault()))
}

internal fun stateName(key: String): String = when (key) {
    "completed", "succeeded" -> "完了"
    "queued", "pending", "waiting" -> "待機中"
    "running" -> "実行中"
    "starting", "dispatching", "accepted" -> "開始中"
    "stopping" -> "停止中"
    "failed" -> "失敗"
    "cancelled", "canceled" -> "中止"
    "paused", "stopped" -> "停止"
    "blocked" -> "保留"
    "skipped" -> "スキップ"
    "unknown" -> "未確認"
    else -> key
}

internal fun display(value: Any?): String = when (value) {
    null, JSONObject.NULL -> ""
    is JSONObject -> value.toString(2)
    is JSONArray -> value.toString(2)
    else -> value.toString()
}

package com.aoitalk.mobile.settings

import com.aoitalk.mobile.Reveal
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import org.json.JSONObject

private val topics = linkedMapOf(
    "character" to "既定のキャラクター", "custom_instructions" to "カスタム指示",
    "audio" to "音声と音楽", "voice_design" to "声デザイン", "media_storage" to "メディアの保存",
    "web_search" to "Web 検索", "mcp" to "外部ツールと MCP",
    "model_roles" to "用途別モデル", "provider_usage" to "モデルの利用枠", "remote_servers" to "リモートサーバー",
    "wifi" to "Wi-Fi とインターネットの切り替え",
    "server_power" to "PC サーバーの起動・停止",
)

@Composable
internal fun NativeSettings(client: AuthenticatedClient, open: (String) -> Unit) {
    var page by rememberSaveable { mutableStateOf("") }
    var models by rememberSaveable(client.scope) { mutableStateOf(false) }
    if (models && client.role == "admin") ModelSelection(client) { models = false }
    BackHandler(page.isNotBlank()) { page = "" }
    if (page.isBlank()) {
        val online by client.online.collectAsStateWithLifecycle()
        val permission by client.permissionRevision.collectAsStateWithLifecycle()
        var accepted by remember(client, client.scope) { mutableLongStateOf(permission) }
        LazyColumn {
            items(topics.toList(), key = { it.first }) { (key, label) ->
                when {
                    key == "model_roles" -> if (client.role == "admin") {
                        ItemRow(label, status = "管理者") { models = true }
                    }
                    key != "voice_design" -> ItemRow(label) { page = key }
                    !online -> Unit
                    accepted != permission -> TextButton({ accepted = permission }) { Text("音声機能を再確認") }
                    else -> Load(client, accepted, fetch = {
                        com.aoitalk.mobile.operations.characterFeatures(client.get("/api/capabilities"), client.userId)
                    }) { features ->
                        if (features.voice) ItemRow(label) { page = key }
                    }
                }
            }
        }
        return
    }
    ToolRow(topics.getValue(page), "戻る") { page = "" }
    when (page) {
        "web_search" -> WebSearch(client)
        "provider_usage" -> Usage(client)
        "custom_instructions" -> CustomInstructions(client)
        "media_storage" -> com.aoitalk.mobile.docs.MediaStorage(client)
        "server_power" -> ServerPower(client)
        "wifi" -> NetworkSettings(client)
        "character" -> CharacterPreferences(client, open)
        "mcp" -> Mcp(client)
        "remote_servers" -> RemoteServers(client)
        "audio" -> Audio(client)
        "voice_design" -> com.aoitalk.mobile.operations.VoiceDesignSettings(client)
    }
}

@Composable
private fun Toggle(name: String, value: Boolean, enabled: Boolean, set: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth().heightIn(min = 48.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(name, Modifier.weight(1f))
        Switch(value, set, enabled = enabled)
    }
}

private const val USER_SETTINGS = "/api/users/me/settings"
private const val SERVER_SETTINGS = "/api/settings"

@Composable
internal fun CustomInstructions(client: MobileClient) {
    val action = rememberAction()
    Load(client, fetch = { client.get(USER_SETTINGS).obj().getJSONObject("settings") }) { source ->
        var saved by remember { mutableStateOf(source.label("custom_instructions")) }
        var draft by remember { mutableStateOf(saved) }
        Sheet {
            TextFieldLine("応答時の希望", draft, { draft = it }, 7, !action.busy)
            ActionStatus(action)
            Button({
                action.run {
                    val normalized = draft.trim()
                    val reply = client.send("PATCH", USER_SETTINGS, JSONObject().put("custom_instructions", normalized))
                        .obj().getJSONObject("settings")
                    val persisted = reply.label("custom_instructions")
                    require(persisted == normalized)
                    saved = persisted
                    draft = persisted
                    action.message = "指示を保存しました。"
                }
            }, enabled = draft.trim() != saved && !action.busy) { Text("保存") }
        }
    }
}

@Composable
internal fun Audio(client: MobileClient) {
    val action = rememberAction()
    Sheet {
        com.aoitalk.mobile.tts.LocalTtsSettingsPanel(client = client)
        HorizontalDivider(Modifier.padding(vertical = 8.dp))
        Text("音楽プレイヤー設定（サーバー同期）", style = MaterialTheme.typography.titleMedium)
        Load(client, action.revision, fetch = {
            client.get(USER_SETTINGS).obj().getJSONObject("settings").optJSONObject("audio_player") ?: JSONObject()
        }) { source ->
            var playback by remember(source) { mutableStateOf(source.stringOrNull("playback_scope") ?: "folder_loop") }
            var shuffle by remember(source) { mutableStateOf(source.optBoolean("shuffle")) }
            var repeat by remember(source) { mutableStateOf(source.optBoolean("repeat_one")) }
            Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                OptionPicker("再生範囲", playback, listOf("folder_loop" to "同じフォルダでループ",
                    "global_next" to "フォルダをまたいで再生")) { playback = it }
                Toggle("シャッフル", shuffle, !action.busy) { shuffle = it }
                Toggle("1曲を繰り返す", repeat, !action.busy) { repeat = it }
                ActionStatus(action)
                Button({
                    action.run {
                        val data = JSONObject().put("playback_scope", playback).put("shuffle", shuffle).put("repeat_one", repeat)
                        val result = client.send("PATCH", USER_SETTINGS, JSONObject().put("audio_player", data))
                            .obj().getJSONObject("settings").getJSONObject("audio_player")
                        require(result.opt("playback_scope") == playback && result.opt("shuffle") == shuffle &&
                            result.opt("repeat_one") == repeat)
                        action.refresh("再生設定を保存しました。")
                    }
                }, enabled = !action.busy) { Text("保存") }
            }
        }
    }
}

@Composable
internal fun CharacterPreferences(client: MobileClient, open: (String) -> Unit) {
    val action = rememberAction()
    var editing by remember(client) { mutableStateOf<String?>(null) }
    editing?.let { id ->
        com.aoitalk.mobile.operations.SharedCharacters(client, {
            editing = null
            action.refresh()
        }, initialCharacter = id)
        return
    }
    Load(client, action.revision, fetch = {
        val choices = client.get("/api/characters/manage", mapOf("enabled_only" to "true")).rows("characters")
            .filter { it.opt("is_enabled") != false && it.stringOrNull("slug") != null }
        choices to client.readLocal("chat.defaultCharacter")?.stringOrNull("slug")
    }) { (choices, selected) ->
        ActionStatus(action)
        if (choices.isEmpty()) Notice("利用できるキャラクターはありません。")
        TextButton({ open("preferences") }) { Text("共有プロフィールの管理") }
        LazyColumn {
            items(choices, key = { it.text("slug") }) { choice ->
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Box(Modifier.weight(1f)) {
                        ItemRow(choice.label("name", "slug"), choice.stringOrNull("description"),
                            if (choice.text("slug") == selected) "既定" else null) {
                            action.run {
                                client.writeLocal("chat.defaultCharacter", JSONObject().put("slug", choice.text("slug")))
                                action.refresh("新しい会話の既定に設定しました。")
                            }
                        }
                    }
                    choice.stringOrNull("id")?.let { id ->
                        OutlinedButton({ editing = id }, enabled = !action.busy) { Text("詳細") }
                    }
                }
            }
        }
    }
}

internal fun setting(data: JSONObject, path: String): Any? {
    var result: Any? = data
    val parts = if (path == "mcp_enabled") "agents.mcp.enabled" else path
    for (key in parts.split('.')) result = (result as? JSONObject)?.opt(key)
    return result
}

private suspend fun persist(client: MobileClient, name: String, value: Any) {
    val response = client.send("PATCH", SERVER_SETTINGS,
        JSONObject().put("key", name).put("value", value).put("persist", true)).obj()
    if (response.opt("success") != true || response.opt("persisted") != true ||
        response.opt("key") != name || response.opt("value") != value) throw ProtocolError()
}

@Composable
private fun ServerOptions(client: MobileClient, booleans: Map<String, String>, providers: Map<String, String>) {
    val action = rememberAction()
    var proposed by remember { mutableStateOf<Pair<String, Any>?>(null) }
    proposed?.let { (key, value) ->
        Confirm("サーバーの「" + (booleans[key] ?: providers[key]) + "」を変更しますか？", "変更",
            { proposed = null }) {
            action.run { persist(client, key, value); action.refresh("保存しました。") }
        }
    }
    Load(client, action.revision, fetch = { client.get(SERVER_SETTINGS, mapOf("section" to "preferences")).obj() }) { data ->
        val settings = data.getJSONObject("settings")
        val schema = data.optJSONObject("schema")
        val enabled = !action.busy && client.role == "admin"
        Sheet {
            ActionStatus(action)
            if (client.role != "admin") Notice("閲覧のみ")
            var visible = 0
            for ((key, label) in providers) {
                val selected = setting(settings, key) as? String ?: continue
                val values = schema?.optJSONObject(key)?.optJSONArray("values")
                val options = if (values == null) emptyList() else List(values.length()) { values.getString(it) }
                if (enabled && options.isNotEmpty()) {
                    OptionPicker(label, selected, options.map { it to it }) { if (it != selected) proposed = key to it }
                } else ItemRow(label, selected)
                visible++
            }
            for ((key, label) in booleans) {
                val value = setting(settings, key) as? Boolean ?: continue
                Toggle(label, value, enabled) { proposed = key to it }
                visible++
            }
            if (visible == 0) Notice("この接続先で参照できる設定はありません。")
        }
    }
}

@Composable
internal fun WebSearch(client: MobileClient) = ServerOptions(client, linkedMapOf(
    "search.fetch_content_enabled" to "検索結果の本文を取得",
    "search.multi_query_enabled" to "複数の検索語を使用",
    "search.jev_rerank_enabled" to "Jev による並べ替え",
    "web_acquisition.scrapling_enabled" to "Scrapling を使用",
    "web_acquisition.firecrawl_local.enabled" to "Firecrawl Local を使用",
), linkedMapOf("search.provider" to "検索", "search.x_provider" to "X 検索",
    "web_acquisition.selection_profile" to "取得方法"))

@Composable
internal fun Mcp(client: MobileClient) = ServerOptions(client, linkedMapOf(
    "mcp_enabled" to "MCP", "agents.filesystem.enabled" to "ファイル操作",
    "agents.project_management.enabled" to "プロジェクト管理", "reasoning.enabled" to "推論",
    "agents.spotify.enabled" to "Spotify エージェント", "spotify.enabled" to "Spotify",
    "search.knowledge_enabled" to "ナレッジ検索",
), emptyMap())

@Composable
private fun DuetCreditForm(client: MobileClient, refresh: () -> Unit) {
    val action = rememberAction()
    val uriHandler = LocalUriHandler.current
    var expanded by remember { mutableStateOf(false) }
    var weeklyUsed by remember { mutableStateOf("") }
    var weeklyLimit by remember { mutableStateOf("") }
    var weeklyReset by remember { mutableStateOf("") }
    var dailyState by remember { mutableStateOf("unknown") }
    var dailyUsed by remember { mutableStateOf("") }
    var dailyLimit by remember { mutableStateOf("") }
    var dailyReset by remember { mutableStateOf("") }
    var confirmed by remember { mutableStateOf(false) }
    fun meter(used: String, limit: String, reset: String): JSONObject {
        val usedValue = used.toDoubleOrNull()?.takeIf { it.isFinite() && it >= 0 }
            ?: error("使用額を入力してください。")
        val limitValue = limit.toDoubleOrNull()?.takeIf { it.isFinite() && it > 0 }
            ?: error("上限を入力してください。")
        return JSONObject().put("used", usedValue).put("limit", limitValue)
            .put("resets_at", reset.trim().takeIf { it.isNotEmpty() } ?: JSONObject.NULL)
    }
    TextButton({ expanded = !expanded }) { Text(if (expanded) "確認値の入力を閉じる" else "Web画面で確認した残高を記録") }
    Reveal(expanded) {
        TextButton({ uriHandler.openUri("https://claude.ai/settings/usage") }) { Text("Claude公式の使用量を開く") }
        TextFieldLine("週次使用額（USD）", weeklyUsed, { weeklyUsed = it })
        TextFieldLine("週次上限（USD）", weeklyLimit, { weeklyLimit = it })
        TextFieldLine("週次リセット日時（任意、ISO 8601）", weeklyReset, { weeklyReset = it })
        Text("24時間上限", style = MaterialTheme.typography.labelLarge)
        listOf("unknown" to "未確認", "limited" to "あり", "not_limited" to "なしと確認済み").forEach { (value, label) ->
            Row(verticalAlignment = Alignment.CenterVertically) {
                RadioButton(dailyState == value, { dailyState = value })
                Text(label)
            }
        }
        if (dailyState == "limited") {
            TextFieldLine("24時間使用額（USD）", dailyUsed, { dailyUsed = it })
            TextFieldLine("24時間上限（USD）", dailyLimit, { dailyLimit = it })
            TextFieldLine("24時間リセット日時（任意、ISO 8601）", dailyReset, { dailyReset = it })
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Checkbox(confirmed, { confirmed = it })
            Text("同じDuetアカウントの現在の公式画面を確認した", Modifier.weight(1f))
        }
        Button({
            action.run {
                val body = JSONObject().put("weekly", meter(weeklyUsed, weeklyLimit, weeklyReset))
                    .put("daily_limit_state", dailyState)
                    .put("daily", if (dailyState == "limited") meter(dailyUsed, dailyLimit, dailyReset) else JSONObject.NULL)
                    .put("same_account_confirmed", true)
                client.send("PUT", "/api/provider-usage/claude-duet/credit", body)
                refresh()
            }
        }, enabled = confirmed && !action.busy) { Text("確認値を保存") }
        ActionStatus(action)
    }
}

@Composable
internal fun Usage(client: MobileClient) {
    val action = rememberAction()
    val path = "/api/provider-usage/limits"
    Column {
        if (client.role == "admin") TextButton({
            action.run { client.send("POST", "$path/refresh"); action.refresh() }
        }, enabled = !action.busy) { Text("最新の利用量を取得") }
        ActionStatus(action)
        Load(client, action.revision, fetch = { client.get(path).rows("providers") }) { providers ->
            LazyColumn {
                if (providers.isEmpty()) item { Notice("利用枠の記録はありません。") }
                items(providers) { provider ->
                    val name = if (provider.opt("id") == com.aoitalk.mobile.chat.LOCAL_LLM) "ローカルLLM"
                        else provider.label("label", "id")
                    ItemRow(name, provider.stringOrNull("detail_message"), provider.label("status"))
                    provider.stringOrNull("source")?.let { Notice("情報源 " + it) }
                    provider.stringOrNull("observed_at")?.let { Notice("観測日時 " + it) }
                    if (provider.optString("id") == "claude_duet" && provider.optString("status") != "not_configured" && client.role == "admin") {
                        DuetCreditForm(client) { action.refresh() }
                    }
                    provider.rows("windows").forEach { item ->
                        val raw = (item.opt("used_percent") as? Number)?.toFloat()?.takeIf { it.isFinite() }
                        val unit = item.label("unit")
                        fun value(key: String) = if (item.isNull(key)) "未確認" else item.get(key).toString() + unit
                        Text(item.label("label", "key"), style = MaterialTheme.typography.labelLarge)
                        if (raw != null) {
                            LinearProgressIndicator(progress = { raw.coerceIn(0f, 100f) / 100f }, Modifier.fillMaxWidth())
                        }
                        Notice("使用 " + value("used") + "　上限 " + value("limit") + "　残り " + value("remaining"))
                        item.stringOrNull("resets_at")?.let { Notice("リセット日時 " + it) }
                    }
                }
            }
        }
    }
}

@Composable
internal fun RemoteServers(client: MobileClient) {
    val operation = rememberAction()
    val path = "/api/remote-servers"
    var creating by remember { mutableStateOf(false) }
    var name by remember { mutableStateOf("") }
    var address by remember { mutableStateOf("") }
    var token by remember { mutableStateOf("") }
    var removing by remember { mutableStateOf<String?>(null) }
    removing?.let { id ->
        Confirm("この接続先を一覧から削除しますか？", "削除", { removing = null }) {
            operation.run {
                client.send("DELETE", path + "/" + segment(id))
                operation.refresh()
            }
        }
    }
    Sheet {
        ToolRow("接続先", if (creating) "閉じる" else "追加") { creating = !creating; token = "" }
        ActionStatus(operation)
        if (creating) {
            TextFieldLine("表示名", name, { name = it })
            TextFieldLine("HTTPS の接続先", address, { address = it; token = "" })
            OutlinedTextField(token, { token = it }, Modifier.fillMaxWidth(), singleLine = true,
                label = { Text("認証トークン（任意）") }, visualTransformation = PasswordVisualTransformation())
            Button({
                operation.run {
                    val body = JSONObject().put("name", name.trim()).put("base_url", address.trim())
                    if (token.isNotBlank()) body.put("auth_token", token)
                    val response = client.send("POST", path, body).obj()
                    check(response.has("profile"))
                    token = ""
                    name = ""
                    address = ""
                    creating = false
                    operation.refresh()
                }
            }, enabled = !operation.busy && name.isNotBlank() &&
                runCatching { serverUrl(address).isHttps }.getOrDefault(false)) { Text("登録") }
        }
        Load(client, operation.revision, fetch = { client.get(path).rows("profiles") }) { rows ->
            if (rows.isEmpty()) Notice("登録した接続先はありません。")
            rows.forEach { row ->
                val id = row.text("id")
                val route = path + "/" + segment(id)
                ItemRow(row.label("name"), row.label("base_url"), row.stringOrNull("last_status"))
                Row {
                    TextButton({
                        operation.run {
                            val result = client.send("POST", "$route/test").obj()
                            operation.refresh(if (result.optBoolean("success")) "接続できました。" else "接続できませんでした。")
                        }
                    }, enabled = !operation.busy) { Text("接続確認") }
                    TextButton({
                        operation.run {
                            client.send("PATCH", route, JSONObject().put("enabled", !row.optBoolean("enabled")))
                            operation.refresh()
                        }
                    }, enabled = !operation.busy) { Text(if (row.optBoolean("enabled")) "無効にする" else "有効にする") }
                    TextButton({ removing = id }, enabled = !operation.busy) { Text("削除") }
                }
            }
        }
    }
}

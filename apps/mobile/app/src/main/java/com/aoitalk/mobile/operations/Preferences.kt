package com.aoitalk.mobile.operations

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import org.json.JSONArray
import org.json.JSONObject
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay

internal suspend fun verifiedAccount(client: MobileClient): JSONObject {
    val status = client.get("/api/v2/session").obj()
    val user = status.getJSONObject("user")
    if (!status.flag("authenticated") || user.required("id") != client.userId ||
        user.opt("password_reset_required") == true) throw RequestError(401)
    return user
}

@Composable
internal fun ProfilePreferences(client: MobileClient, close: () -> Unit) {
    val online by client.online.collectAsStateWithLifecycle()
    var revision by remember { mutableIntStateOf(0) }
    Column(Modifier.fillMaxSize()) {
        PageTitle("アカウント", close) { revision++ }
        Load(client, online, revision, fetch = { verifiedAccount(client) }) { user ->
            Sheet {
                ItemRow(user.label("display_name", "username"), client.username, "ログイン中")
                ItemRow("確認済みの接続先", client.server)
                ItemRow("認証方式", if (user.label("auth_source") == "active_directory") "Active Directory" else "ローカル")
                ItemRow("権限", if (user.label("role") == "admin") "管理者" else "一般ユーザー")
            }
        }
    }
}

@Composable
internal fun NotificationPreferences(client: MobileClient, close: () -> Unit) {
    var calendar by remember(client) { mutableStateOf(false) }
    if (calendar) {
        com.aoitalk.mobile.notifications.CalendarAccount(client) { calendar = false }
        return
    }
    val path = "/api/users/me/notification-preferences"
    val online by client.online.collectAsStateWithLifecycle()
    val action = rememberAction(client)
    Column(Modifier.fillMaxSize()) {
        PageTitle("通知", close) { if (!action.busy) action.refresh() }
        Sheet {
            com.aoitalk.mobile.notifications.ChatSettings(client)
            com.aoitalk.mobile.notifications.DeviceReminderSettings(client)
            ActionStatus(action)
            Load(client, online, action.revision, fetch = {
                val data = client.get(path).obj()
                data.flag("task_notifications_default_enabled") to data.getInt("task_notification_minutes_before")
            }) { saved ->
                var enabled by remember(saved) { mutableStateOf(saved.first) }
                var minutes by remember(saved) { mutableStateOf(saved.second.toString()) }
                val value = minutes.toIntOrNull()?.takeIf { it >= 0 }
                ItemRow("Google カレンダー") { calendar = true }
                ToggleLine("新しいタスクで通知を有効にする", enabled, online && !action.busy) { enabled = it }
                TextFieldLine("通知する時刻（開始の何分前）", minutes, { minutes = it }, enabled = online && !action.busy)
                if (value == null) Notice("0 以上の整数を指定してください。")
                Button({
                    action.run {
                        val body = JSONObject().put("task_notification_minutes_before", requireNotNull(value))
                            .put("task_notifications_default_enabled", enabled)
                        val result = client.send("PATCH", path, body).obj()
                        if (result.flag("task_notifications_default_enabled") != enabled ||
                            result.getInt("task_notification_minutes_before") != value) throw ProtocolError()
                        com.aoitalk.mobile.notifications.DeviceReminders.changed()
                        action.refresh("通知設定を保存しました。")
                    }
                }, enabled = online && !action.busy && value != null &&
                    (value != saved.second || enabled != saved.first)) { Text("保存") }
            }
        }
    }
}

internal const val EMBEDDING_KEY = "search.embedding_enabled"

internal fun readEmbedding(value: JSONObject): Boolean =
    value.getJSONObject("settings").getJSONObject("search").flag("embedding_enabled")

internal fun savedEmbedding(value: JSONObject, requested: Boolean) =
    value.opt("persisted") == true && value.opt("success") == true &&
        value.opt("key") == EMBEDDING_KEY && value.opt("value") == requested

internal enum class Phase(val title: String) {
    ABSENT("解放済み"), DRAIN("処理の完了待ち"), UNLOAD("解放待ち"),
    RESIDENT("読み込み済み"), IDLE("未読込"), UNKNOWN("確認できません"),
}

internal fun runtimePhase(enabled: Boolean, reply: JSONObject): Phase {
    if (!reply.has("status")) return Phase.UNKNOWN
    if (reply.isNull("status")) return if (enabled) Phase.IDLE else Phase.ABSENT
    val data = reply.optJSONObject("status") ?: return Phase.UNKNOWN
    val state = data.label("state")
    if (state !in setOf("unloaded", "loading", "loaded", "busy", "releasing", "closed")) return Phase.UNKNOWN
    val requests = listOf("pending_requests", "active_requests", "queued_requests").map {
        (data.opt(it) as? Int)?.takeIf { n -> n >= 0 } ?: return Phase.UNKNOWN
    }
    val running = data.opt("process_running") as? Boolean ?: return Phase.UNKNOWN
    val loaded = data.opt("loaded") as? Boolean ?: return Phase.UNKNOWN
    if (requests.any { it > 0 } || state in setOf("busy", "loading")) return Phase.DRAIN
    if (running || loaded || state in setOf("loaded", "releasing"))
        return if (enabled && state != "releasing") Phase.RESIDENT else Phase.UNLOAD
    return if (enabled) Phase.IDLE else Phase.ABSENT
}

private suspend fun isAdmin(client: MobileClient) =
    client.role == "admin" && verifiedAccount(client).required("role") == "admin"

@Composable
internal fun EmbeddingSettings(client: MobileClient, close: () -> Unit) {
    val online by client.online.collectAsStateWithLifecycle()
    val action = rememberAction(client, client.role)
    var notice by remember(client, client.role) { mutableStateOf<String?>(null) }
    Column(Modifier.fillMaxSize()) {
        PageTitle("意味検索", close) { if (!action.busy) { notice = null; action.refresh() } }
        ActionStatus(action)
        Notice(notice)
        Load(client, client.role, online, action.revision, fetch = {
            val admin = isAdmin(client)
            readEmbedding(client.get("/api/settings", mapOf("section" to "preferences")).obj()) to admin
        }) { (enabled, admin) ->
            Sheet {
                ToggleLine("埋め込みモデルを使用", enabled, admin && online && !action.busy) { requested ->
                    action.run {
                        try {
                            if (!isAdmin(client)) throw RequestError(403)
                            val body = JSONObject().put("key", EMBEDDING_KEY).put("value", requested).put("persist", true)
                            val reply = client.send("PATCH", "/api/settings", body).obj()
                            if (!savedEmbedding(reply, requested) || !isAdmin(client)) throw ProtocolError()
                            notice = "保存しました。"
                        } catch (cancel: CancellationException) {
                            throw cancel
                        } catch (e: Exception) {
                            notice = failureMessage(e)
                        }
                        // A persisted value and runtime state are always freshly observed.
                        action.refresh()
                    }
                }
                if (!admin) Notice("変更と実行状態の確認には管理者権限が必要です。")
                if (admin && online && !action.busy) RuntimeStatus(client, enabled, action)
            }
        }
    }
}

@Composable
private fun RuntimeStatus(client: MobileClient, enabled: Boolean, action: Action) {
    val path = "/api/runtime/embedding"
    var state by remember(client, enabled, action.revision) { mutableStateOf<Pair<Phase, JSONObject?>?>(null) }
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LaunchedEffect(client, enabled, action.revision, lifecycle) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            try {
                while (true) {
                    if (!isAdmin(client)) { action.refresh("権限が変更されました。"); break }
                    val result = client.get(path).obj()
                    val phase = runtimePhase(enabled, result)
                    state = phase to result.optJSONObject("status")
                    if (enabled || phase !in setOf(Phase.DRAIN, Phase.UNLOAD)) break
                    delay(2500)
                }
            } catch (cancel: CancellationException) {
                throw cancel
            } catch (_: Exception) {
                state = Phase.UNKNOWN to null
            }
        }
    }
    Section("実行状態")
    val current = state
    if (current == null) LinearProgressIndicator(Modifier.fillMaxWidth())
    else {
        Text(current.first.title)
        current.second?.let { data ->
            Text("処理中 " + data.opt("active_requests") + "  ·  待機 " + data.opt("queued_requests") +
                "  ·  " + data.label("effective_device", "configured_device"))
        }
        OutlinedButton({
            action.run {
                if (!isAdmin(client)) { action.refresh("管理者権限が必要です。"); return@run }
                val result = client.send("POST", path + "/release").obj()
                action.refresh(if (result.opt("accepted") == true) "解放を要求しました。" else "解放要求は受け付けられませんでした。")
            }
        }, enabled = !action.busy && current.first == Phase.RESIDENT) { Text("モデルを解放") }
    }
}

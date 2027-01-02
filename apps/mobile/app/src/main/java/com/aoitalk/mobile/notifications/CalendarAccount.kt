package com.aoitalk.mobile.notifications

import android.content.Intent
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.core.net.toUri
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import com.aoitalk.mobile.operations.PageTitle
import com.aoitalk.mobile.operations.verifiedAccount
import okhttp3.HttpUrl.Companion.toHttpUrl
import org.json.JSONObject
import java.net.URI

private const val BASE = "/api/google-calendar"
private const val RETURN_TO = "aoitalk://settings/connection"

internal data class CalendarState(
    val configured: Boolean, val connected: Boolean, val address: String?, val action: String, val minutes: Int,
) {
    companion object {
        fun read(raw: JSONObject): CalendarState {
            val configured = raw.opt("configured") as? Boolean ?: throw ProtocolError()
            val connected = raw.opt("connected") as? Boolean ?: throw ProtocolError()
            val mode = raw.text("default_action")
            val minutes = raw.opt("default_event_reminder_minutes") as? Int ?: throw ProtocolError()
            require(mode in setOf("create_event", "open_template") && minutes >= 0)
            return CalendarState(configured, connected, raw.stringOrNull("email"), mode, minutes)
        }
    }
}

internal fun authorizedCalendarUrl(raw: String, server: String): String {
    val uri = URI(raw)
    require(uri.scheme == "https" && uri.rawAuthority == "accounts.google.com" &&
        uri.rawPath == "/o/oauth2/v2/auth" && uri.rawFragment == null)
    val url = raw.toHttpUrl()
    val keys = setOf("client_id", "redirect_uri", "response_type", "scope", "state",
        "access_type", "prompt", "include_granted_scopes")
    require(url.queryParameterNames == keys && keys.all { url.queryParameterValues(it).single()?.isNotBlank() == true })
    require(url.queryParameter("response_type") == "code" && url.queryParameter("access_type") == "offline" &&
        url.queryParameter("prompt") == "consent" && url.queryParameter("include_granted_scopes") == "true")
    require(url.queryParameter("scope")?.split(" ")?.toSet() ==
        setOf("https://www.googleapis.com/auth/calendar.events", "openid", "email"))
    val callback = requireNotNull(url.queryParameter("redirect_uri"))
    val allowed = setOf(server.trimEnd('/'), SERVICE).map { it + BASE + "/oauth/callback" }
    require(callback in allowed && (callback.startsWith("https://") || callback.startsWith("http://127.0.0.1:")))
    return url.toString()
}

private suspend fun verifyCalendarAccount(client: MobileClient) {
    verifiedAccount(client)
    val caps = client.get("/api/capabilities").obj()
    val features = caps.optJSONObject("features") ?: throw ProtocolError()
    require(caps.opt("profile") == "personal" && features.opt("google_calendar") != false)
    val actor = caps.optJSONObject("user")
    if (actor != null && actor.opt("id") != client.userId) throw RequestError(401)
}

@Composable
internal fun CalendarAccount(client: MobileClient, close: () -> Unit) {
    val context = LocalContext.current
    val online by client.online.collectAsStateWithLifecycle()
    val access by client.permissionRevision.collectAsStateWithLifecycle()
    val action = rememberAction(client, access)
    var confirmedAccess by remember(client) { mutableLongStateOf(access) }
    var resume by remember(client) { mutableIntStateOf(0) }
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { resume++ }
    BackHandler { if (!action.busy) close() }
    Column(Modifier.fillMaxSize()) {
        PageTitle("Google カレンダー", { if (!action.busy) close() }) {
            confirmedAccess = access
            action.refresh()
        }
        ActionStatus(action)
        if (confirmedAccess != access) {
            Notice("権限が変わりました。")
            return@Column
        }
        if (!online) {
            Notice("オフライン")
            return@Column
        }
        Load(client, access, resume, action.revision, fetch = {
            verifyCalendarAccount(client)
            CalendarState.read(client.get("$BASE/settings").obj())
        }) { state ->
            var disconnect by remember(state) { mutableStateOf(false) }
            var mode by remember(state) { mutableStateOf(state.action) }
            var minutes by remember(state) { mutableStateOf(state.minutes.toString()) }
            val value = minutes.toIntOrNull()?.takeIf { it >= 0 }
            if (disconnect) Confirm("Google カレンダーの連携を解除しますか？", "解除", { disconnect = false }) {
                disconnect = false
                action.run {
                    verifyCalendarAccount(client)
                    val receipt = CalendarState.read(client.send("POST", "$BASE/disconnect").obj())
                    if (receipt.connected) throw ProtocolError()
                    action.refresh("連携を解除しました。")
                }
            }
            Sheet {
                ItemRow(client.username, client.server, if (state.connected) "連携中" else "未連携")
                if (state.connected) {
                    state.address?.let { Text(it) }
                    OutlinedButton({ disconnect = true }, enabled = !action.busy) { Text("連携を解除") }
                }
                if (!state.configured) {
                    Text("接続先で Google カレンダーが設定されていません。")
                } else {
                    if (!state.connected) Button({
                        action.run {
                            verifyCalendarAccount(client)
                            val data = client.send("POST", "$BASE/connect",
                                JSONObject().put("platform", "mobile").put("mobile_redirect_uri", RETURN_TO)).obj()
                            val url = authorizedCalendarUrl(data.text("authorization_url"), client.server)
                            verifiedAccount(client)
                            context.startActivity(Intent(Intent.ACTION_VIEW, url.toUri()).addCategory(Intent.CATEGORY_BROWSABLE))
                        }
                    }, enabled = !action.busy) { Text("Google で連携する") }
                    OptionPicker("予定の登録方法", mode, listOf("open_template" to "登録画面で確認",
                        "create_event" to "予定を作成")) { mode = it }
                    TextFieldLine("予定の何分前に通知するか", minutes, { minutes = it }, enabled = !action.busy)
                    if (value == null) Notice("0 以上の整数を指定してください。")
                    Button({
                        val requested = mode
                        action.run {
                            verifyCalendarAccount(client)
                            val payload = JSONObject().put("default_action", requested)
                                .put("default_event_reminder_minutes", requireNotNull(value))
                            val result = CalendarState.read(client.send("PATCH", "$BASE/settings", payload).obj())
                            if (result.action != requested || result.minutes != value) throw ProtocolError()
                            action.refresh("登録方法を保存しました。")
                        }
                    }, enabled = !action.busy && value != null && (mode != state.action || value != state.minutes)) {
                        Text("保存")
                    }
                }
            }
        }
    }
}

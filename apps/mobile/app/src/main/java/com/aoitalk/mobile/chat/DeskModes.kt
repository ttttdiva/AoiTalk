package com.aoitalk.mobile.chat

import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.scale
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.modelDisabled
import com.aoitalk.mobile.modelLabel
import com.aoitalk.mobile.stringOrNull
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject

internal fun JSONObject.controlRuntimeLabel() = optJSONObject("runtime")?.let {
    it.stringOrNull("error") ?: it.stringOrNull("state")
}

internal fun confirmedDeskControls(response: JSONObject, request: JSONObject? = null): JSONObject {
    val runtime = response.optJSONObject("runtime")?.stringOrNull("state")
    if (response.opt("can_update") !is Boolean || response.opt("mode") !in setOf("cloud", "local") ||
        runtime !in setOf("idle", "starting", "ready", "busy", "unavailable")) throw ProtocolError()
    if (request != null) for (name in request.keys()) {
        if (name == "paused_harnesses") {
            if (response.optJSONArray(name) == null || response.strings(name).toSet() != request.strings(name).toSet()) throw ProtocolError()
        } else if (response.opt(name) != request.get(name)) throw ProtocolError()
    }
    return response
}

internal class DeskModes(private val client: MobileClient, private val scope: CoroutineScope) {
    var snapshot by mutableStateOf<JSONObject?>(null)
        private set
    var error by mutableStateOf<String?>(null)
        private set
    var saving by mutableStateOf(false)
        private set
    var reload by mutableIntStateOf(0)
    private var version = 0L

    fun invalidate() {
        version++
        snapshot = null
        error = null
    }

    suspend fun read() {
        if (saving) return
        val current = ++version
        try {
            val saved = confirmedDeskControls(client.get("/api/aoidots/control-plane").obj().checked())
            if (current == version) {
                snapshot = saved
                error = null
            }
        } catch (cancel: CancellationException) {
            throw cancel
        } catch (e: Exception) {
            if (current == version) {
                snapshot = null
                error = description(e)
            }
        }
    }

    fun update(original: JSONObject, field: String, value: Any, saved: () -> Unit = {}) {
        if (saving || snapshot !== original || !client.online.value || original.opt("can_update") != true) return
        val patch = JSONObject().put(field,value)
        val current = ++version
        saving = true
        error = null
        scope.launch {
            try {
                val result = confirmedDeskControls(client.send("PATCH", "/api/aoidots/control-plane", patch).obj().checked(), patch)
                if (version == current) snapshot = result
                saved()
            } catch (cancel: CancellationException) {
                throw cancel
            } catch (e: Exception) {
                if (current == version) {
                    snapshot = null
                    error = description(e)
                }
            } finally {
                saving = false
                if (current != version) reload++
            }
        }
    }
}

@Composable
internal fun rememberDeskModes(client: MobileClient, online: Boolean, active: Boolean): DeskModes {
    val scope = rememberCoroutineScope()
    val state = remember(client) { DeskModes(client, scope) }
    var foreground by remember { mutableStateOf(false) }
    LifecycleResumeEffect(client) {
        foreground = true
        onPauseOrDispose {
            foreground = false
            state.invalidate()
        }
    }
    LaunchedEffect(state, online, active, foreground, state.reload) {
        if (!online || !foreground) state.invalidate()
        if (!online || !foreground || !active) return@LaunchedEffect
        while (true) {
            state.read()
            delay(10_000)
        }
    }
    return state
}

@Composable
private fun ModeToggle(title: String, checked: Boolean, available: Boolean, change: (Boolean) -> Unit) {
    Row(Modifier.toggleable(checked, enabled = available, role = Role.Switch, onValueChange = change)
        .heightIn(min = 40.dp).padding(start = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(title, style = MaterialTheme.typography.bodyMedium,
            color = if (available) MaterialTheme.colorScheme.onSurface else MaterialTheme.colorScheme.onSurfaceVariant)
        Switch(checked, null, enabled = available, modifier = Modifier.scale(.68f), colors = deskSwitchColors())
    }
}

@Composable
internal fun ModeBar(state: DeskModes, online: Boolean) {
    val data = state.snapshot
    val colors = MaterialTheme.colorScheme
    Column(Modifier.fillMaxWidth().background(colors.surfaceVariant.copy(alpha=.6f)).padding(horizontal = 12.dp, vertical = 6.dp)) {
        if (!online) Note("オフライン")
        else if (state.error != null) Notice(state.error, { state.reload++ }, action = "再取得")
        else if (data == null) Note("モードを確認中…")
        else {
            val writable = data.opt("can_update") == true
            val available = writable && !state.saving
            Row(Modifier.horizontalScroll(rememberScrollState()), verticalAlignment = Alignment.CenterVertically) {
                ModeToggle("ローカル", data.opt("mode") == "local", available) {
                    state.update(data, "mode", if (it) "local" else "cloud")
                }
                if (data.opt("adult_routing_enabled") is Boolean) {
                    ModeToggle("NSFW", data.optBoolean("adult_routing_enabled"), available) {
                        state.update(data, "adult_routing_enabled", it)
                    }
                }
            }
            if (data.opt("mode") == "local") {
                val model = data.stringOrNull("configured_model_id")
                val title = data.children("models").find { it.opt("id") == model }?.let {
                    it.stringOrNull("label")?.modelLabel(it.modelDisabled)
                }
                Note(listOfNotNull(title ?: model, data.controlRuntimeLabel()).joinToString(" · "))
            }
            if (!writable) Note("管理者のみ変更可")
            if (state.saving) Note("切り替え中…")
        }
    }
}


@Composable
internal fun deskSwitchColors() = SwitchDefaults.colors(
    disabledCheckedTrackColor = deskBlue().copy(alpha = .55f),
    disabledCheckedThumbColor = MaterialTheme.colorScheme.onSurface.copy(alpha = .8f),
    disabledUncheckedTrackColor = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = .2f),
    disabledUncheckedThumbColor = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = .7f),
    disabledUncheckedBorderColor = androidx.compose.ui.graphics.Color.Transparent,
)

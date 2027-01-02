package com.aoitalk.mobile.notifications

import android.Manifest
import android.content.Context
import android.content.Intent
import android.os.Build
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.AuthenticatedClient
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.RequestError
import com.aoitalk.mobile.segment
import com.aoitalk.mobile.taskSummaries
import com.aoitalk.mobile.objects
import com.aoitalk.mobile.stringOrNull
import com.aoitalk.mobile.text
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.isActive
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.time.LocalDate
import java.time.ZoneId

private fun AuthenticatedClient.enabled() = store.load(optIn(scope))?.opt("active") == true

// This cursor is consumed inside the same SQLite transaction as the completed sync marker.
// Keep only timing metadata. Unlike the UI list, reminders must also see items past row 1000.
private fun AuthenticatedClient.timingRows(kind: String): List<JSONObject> {
    val result = mutableListOf<JSONObject>()
    val keys = listOf("id", "task_id", "status", "source_kind", "notifications_enabled", "reminder_offsets",
        "start_at", "end_at", "all_day", "deleted_at", "archived_at", "recurrence_rule")
    store.readableDatabase.rawQuery(
        "SELECT entity,membership,payload FROM snapshots WHERE scope=? AND kind=? ORDER BY entity, membership",
        arrayOf(scope, kind),
    ).use { rows ->
        var previous: String? = null
        while (rows.moveToNext()) {
            val id = rows.getString(0)
            if (id == previous) continue
            val slot = "row:$scope:$kind:$id:" + rows.getString(1)
            val bytes = rows.getBlob(2)
            val row = if (bytes.isEmpty()) requireNotNull(store.load(slot)) else store.open(slot, bytes)
            result.add(JSONObject().apply { for (key in keys) put(key, row.opt(key)) })
            previous = id
        }
    }
    return result
}

// Summary pages deliberately omit the per-task notification switches. Verify
// each timed candidate against the authorized detail before replacing alarms.
internal suspend fun unsyncedReminderTasks(
    summaries: List<JSONObject>,
    occurrences: List<JSONObject>,
    pending: Set<String>,
    detail: suspend (String) -> JSONObject,
): List<JSONObject> {
    val owners = occurrences.mapNotNullTo(mutableSetOf()) { it.stringOrNull("task_id") }
    val rows = mutableListOf<JSONObject>()
    for (row in summaries) {
        val id = row.stringOrNull("id") ?: throw ProtocolError()
        if (id in pending || row.stringOrNull("status") in setOf("closed", "cancelled", "done", "completed")) continue
        if (id !in owners && (row.optBoolean("all_day") ||
                row.stringOrNull("start_at") == null && row.stringOrNull("end_at") == null)) continue
        val source = detail(id)
        if (source.stringOrNull("id") != id || source.stringOrNull("project_id") != row.stringOrNull("project_id") ||
            !source.has("notifications_enabled") || !source.has("reminder_offsets")) throw ProtocolError()
        if (source.stringOrNull("updated_at") != row.stringOrNull("updated_at")) throw RequestError(409)
        val timing = JSONObject()
        for (key in listOf("id", "status", "notifications_enabled", "reminder_offsets", "start_at", "end_at",
            "all_day", "deleted_at", "archived_at", "recurrence_rule")) timing.put(key, source.opt(key))
        rows.add(timing)
    }
    return rows
}

private suspend fun refreshPlan(
    context: Context, client: AuthenticatedClient, refresh: Long, synced: Boolean, pending: Set<String>,
) = withContext(Dispatchers.IO) {
    val store = client.store
    val scope = client.scope
    val actor = owner(store)?.takeIf { it.scope == scope && it.version == client.account.sessionVersion } ?: return@withContext
    if (!client.enabled()) return@withContext
    if (!context.remindersAllowed()) {
        DeviceReminders.cancel(context, store, scope)
        return@withContext
    }
    val prefs = "reminders:minutes:$scope"
    val online = client.online.value
    val minutes = if (online) {
        val saved = client.get("/api/users/me/notification-preferences").obj()
            .getInt("task_notification_minutes_before")
        require(saved >= 0)
        store.store(prefs, JSONObject().put("default", saved))
        saved
    } else store.load(prefs)?.optInt("default", 5) ?: 5
    val (tasks, occurrences) = if (synced || !online) {
        store.transaction {
            if (store.load("sync:$scope") == null || client.sync.state.value.running) null
            else client.timingRows("tasks") to client.timingRows("task_occurrences")
        } ?: return@withContext
    } else {
        // Never start an outbox flush merely because a notification was enabled.
        val today = LocalDate.now()
        val generation = client.permissionRevision.value
        val summaries = client.taskSummaries(mapOf("unfinished" to "true"), cache = false).array().objects()
        val repeats = client.get("/api/task-occurrences", mapOf(
            "start_from" to today.minusDays(1).toString(), "end_to" to today.plusDays(62).toString(),
        )).array().objects()
        val items = unsyncedReminderTasks(summaries, repeats, pending) { id ->
            client.get("/api/tasks/" + segment(id), mapOf("projection" to "panel")).obj()
        }
        if (client.permissionRevision.value != generation) return@withContext
        items to repeats
    }
    val rows = reminderPlan(tasks.asSequence(), occurrences.asSequence(), pending, minutes,
        System.currentTimeMillis(), ZoneId.systemDefault(), DeviceReminders.pendingKeys(store, actor))
    currentCoroutineContext().ensureActive()
    DeviceReminders.replace(context, store, actor, rows, refresh)
}

@Composable
internal fun ReminderBinding(
    client: AuthenticatedClient, token: String?, verified: Boolean, consume: () -> Unit, open: (String) -> Unit,
) {
    val context = LocalContext.current.applicationContext
    val online by client.online.collectAsStateWithLifecycle()
    val access by client.permissionRevision.collectAsStateWithLifecycle()
    val sync by client.sync.state.collectAsStateWithLifecycle()
    val revision by DeviceReminders.refresh.collectAsStateWithLifecycle()
    var foreground by remember { mutableIntStateOf(0) }
    var last by remember { mutableStateOf(sync.lastSuccess) }
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { foreground++ }
    // A permission error invalidates the ledger synchronously. Do not use the
    // resulting ACL revision as an immediate trigger for the same failed GET.
    LaunchedEffect(client, revision, online, sync.lastSuccess, sync.running, foreground, verified) {
        if (!verified || sync.running) return@LaunchedEffect
        val synced = sync.lastSuccess != null && last != sync.lastSuccess
        delay(450)
        try {
            val pending = sync.pending.filter { it.table == "tasks" }.map { it.entity }.toSet()
            refreshPlan(context, client, revision, synced, pending)
            last = sync.lastSuccess
        } catch (cancel: CancellationException) {
            throw cancel
        } catch (_: Exception) {
            // A partial response must not replace the last complete scope.
        }
    }
    LaunchedEffect(client, token, verified) {
        if (!verified || token == null) return@LaunchedEffect
        try {
            if (MessageAlerts.open(client, token, open) || openQuestion(client, token, open)) return@LaunchedEffect
            val task = withContext(Dispatchers.IO) {
                val actor = owner(client.store)?.takeIf {
                    it.scope == client.scope && it.version == client.account.sessionVersion
                } ?: return@withContext null
                DeviceReminders.resolve(client.store, actor, token)
            } ?: return@LaunchedEffect
            val response = client.get("/api/tasks/$task", cache = true)
            if (response.obj().text("id") == task && access == client.permissionRevision.value) {
                open("tasks/$task")
            }
        } catch (cancel: CancellationException) {
            throw cancel
        } catch (_: Exception) {
            // Show only the current authorized list on a missing task or unavailable connection.
            open("tasks")
        } finally {
            if (currentCoroutineContext().isActive) consume()
        }
    }
}

@Composable
internal fun DeviceReminderSettings(client: MobileClient) {
    if (client !is AuthenticatedClient) return
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var enabled by remember(client) { mutableStateOf(false) }
    var allowed by remember { mutableStateOf(context.remindersAllowed()) }
    var ready by remember(client) { mutableStateOf(false) }
    var count by remember { mutableIntStateOf(0) }
    var notice by remember { mutableStateOf("") }
    val revision by DeviceReminders.revision.collectAsStateWithLifecycle()
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { allowed = context.remindersAllowed() }
    LaunchedEffect(client, revision, allowed) {
        runCatching { withContext(Dispatchers.IO) { client.enabled() to DeviceReminders.count(client.store, client.scope) } }
            .onSuccess { enabled = it.first; count = it.second; ready = true }
            .onFailure { if (it !is CancellationException) notice = "端末の通知設定を読み取れません。" }
    }
    fun change(value: Boolean) {
        ready = false
        notice = ""
        scope.launch {
            try {
                withContext(Dispatchers.IO) {
                    if (owner(client.store)?.scope != client.scope) error("session changed")
                    client.store.store(optIn(client.scope), JSONObject().put("active", value))
                    if (!value) DeviceReminders.cancel(context, client.store, client.scope)
                    DeviceReminders.changed()
                }
                enabled = value
            } catch (cancel: CancellationException) {
                throw cancel
            } catch (_: Exception) {
                notice = "通知設定を変更できません。"
            } finally {
                ready = true
            }
        }
    }
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        allowed = granted && context.remindersAllowed()
        if (allowed) change(true) else notice = "Android の通知が許可されていません。"
    }
    Column(Modifier.padding(horizontal = 16.dp, vertical = 8.dp)) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween) {
            Text("この端末で通知する", Modifier.weight(1f))
            Switch(enabled, { on ->
                context.createReminderChannel()
                allowed = context.remindersAllowed()
                when {
                    !on -> change(false)
                    allowed -> change(true)
                    Build.VERSION.SDK_INT >= 33 -> permission.launch(Manifest.permission.POST_NOTIFICATIONS)
                    else -> notice = "Android の通知が許可されていません。"
                }
            }, enabled = ready, modifier = Modifier.semantics { contentDescription = "この端末で通知する" })
        }
        val status = when {
            !ready -> "設定を確認中…"
            !allowed -> "Android の通知が許可されていません。"
            !enabled -> "端末通知　オフ"
            else -> "予約 $count 件"
        }
        Text(status, style = MaterialTheme.typography.bodySmall)
        if (notice.isNotBlank()) Text(notice, color = MaterialTheme.colorScheme.error)
        if (!allowed || enabled) TextButton({
            runCatching {
                context.startActivity(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                    .putExtra(Settings.EXTRA_APP_PACKAGE, context.packageName))
            }.onFailure { notice = "Android の通知設定を開けません。" }
        }) { Text("Android の通知設定を開く") }
    }
}

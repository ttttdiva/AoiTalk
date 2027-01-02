package com.aoitalk.mobile.notifications

import android.Manifest
import android.app.AlarmManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import com.aoitalk.mobile.Account
import com.aoitalk.mobile.MainActivity
import com.aoitalk.mobile.GUEST_ALARM
import com.aoitalk.mobile.GuestReminders
import com.aoitalk.mobile.MemoryStore
import com.aoitalk.mobile.R
import com.aoitalk.mobile.SERVER_TITLE
import com.aoitalk.mobile.objects
import com.aoitalk.mobile.stringOrNull
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID

private const val CHANNEL = "aoitalk-task-reminders"
private const val ALARM = "com.aoitalk.mobile.TASK_REMINDER"
private const val TAG = "aoitalk.task."
private const val LEDGER = "app:reminders:v1"
internal const val OPEN_REMINDER = "com.aoitalk.mobile.OPEN_REMINDER."

internal fun Context.notificationManager() = requireNotNull(getSystemService(NotificationManager::class.java))

internal fun Context.createReminderChannel() {
    notificationManager().createNotificationChannel(NotificationChannel(
        CHANNEL, "タスクのリマインダー", NotificationManager.IMPORTANCE_HIGH,
    ).apply {
        lockscreenVisibility = Notification.VISIBILITY_PRIVATE
    })
}

internal fun Context.remindersAllowed(): Boolean {
    val manager = notificationManager()
    return (Build.VERSION.SDK_INT < 33 ||
        checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED) &&
        manager.areNotificationsEnabled() &&
        manager.getNotificationChannel(CHANNEL)?.importance != NotificationManager.IMPORTANCE_NONE
}

private fun Context.alarmIntent(request: Int): PendingIntent = PendingIntent.getBroadcast(
    this, request, Intent(this, TaskReminderReceiver::class.java).setAction(ALARM), PendingIntent.FLAG_IMMUTABLE,
)

private fun Context.armNext(rows: List<Reminder>) {
    val alarms = requireNotNull(getSystemService(AlarmManager::class.java))
    // Both signals drain the same durable receipts. Only one is a wake-up
    // alarm. The normal, non-waking window bounds long delays while active.
    val idle = alarmIntent(0)
    val active = alarmIntent(1)
    alarms.cancel(active)
    if (rows.isEmpty()) {
        alarms.cancel(idle)
        return
    }
    val due = rows.first().due
    alarms.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, due, idle)
    if (due > System.currentTimeMillis() + ALARM_WINDOW) {
        alarms.setWindow(AlarmManager.RTC, due, ALARM_WINDOW, active)
    }
}

private fun Context.clearVisible() {
    val manager = notificationManager()
    manager.activeNotifications.filter { it.tag?.startsWith(TAG) == true }.forEach {
        manager.cancel(it.tag, it.id)
    }
}

private fun Context.showReminder(token: String) {
    if (!remindersAllowed()) return
    val open = Intent(this, MainActivity::class.java).setAction(OPEN_REMINDER + token)
        .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)
    val tap = PendingIntent.getActivity(this, 0, open, PendingIntent.FLAG_IMMUTABLE)
    // The system and notification listeners never receive titles, task IDs or account information.
    val notification = Notification.Builder(this, CHANNEL)
        .setSmallIcon(R.drawable.ic_task_reminder)
        .setContentTitle(getString(R.string.app_name))
        .setContentText("予定しているタスクがあります。")
        .setVisibility(Notification.VISIBILITY_PRIVATE)
        .setCategory(Notification.CATEGORY_REMINDER)
        .setAutoCancel(true)
        .setContentIntent(tap)
        .setOnlyAlertOnce(true)
        .build()
    try {
        notificationManager().notify(TAG + token, 1, notification)
    } catch (_: SecurityException) {
        // Permission may have been removed after the last check.
    }
}

internal data class Owner(val scope: String, val generation: String, val version: Long) {
    fun matches(row: JSONObject): Boolean =
        row.opt("scope") == scope && row.opt("generation") == generation && row.optLong("version", -1) == version
}

internal fun owner(store: MemoryStore, restoring: Boolean = false): Owner? {
    val saved = store.load(SERVER_TITLE) ?: return null
    val account = Account.from(saved)
    val pins = store.reminderContext.getSharedPreferences("workspace.servers", Context.MODE_PRIVATE)
    if (pins.getString(account.origin.toString(), null) != account.fingerprint ||
        store.load("hold:" + account.scope)?.opt("held") == true ||
        (saved.getJSONObject("credential").getLong("expires") <= System.currentTimeMillis() / 1000 &&
            !(restoring && saved.getJSONObject("credential").optBoolean("bearer")))) {
        return null
    }
    return Owner(account.scope, store.accessGeneration(account.scope), account.sessionVersion)
}

internal fun optIn(scope: String) = "reminders:enabled:$scope"

internal object DeviceReminders {
    val revision = MutableStateFlow(0L)
    val refresh = MutableStateFlow(0L)

    fun changed() = refresh.update { it + 1 }

    /** Called outside database transactions. Only the active account owns a system alarm. */
    @Synchronized
    fun cancel(context: Context, store: MemoryStore, scope: String? = null) {
        ChatJobs.checkOwner(context, store, scope)
        runCatching {
            if (scope != null && store.load(LEDGER)?.optString("scope") != scope) return
            store.store(LEDGER, null)
        }
        runCatching { context.armNext(emptyList()) }
        runCatching { context.clearVisible() }
        revision.update { it + 1 }
    }

    fun invalidateTask(context: Context, store: MemoryStore, scope: String, id: String) =
        invalidate(context, store, scope, id, setOf(id))

    fun invalidateOccurrences(context: Context, store: MemoryStore, scope: String, ids: Set<String>) =
        invalidate(context, store, scope, null, ids)

    @Synchronized
    private fun invalidate(context: Context, store: MemoryStore, scope: String, task: String?, ids: Set<String>) {
        fun matches(row: JSONObject): Boolean =
            (task != null && row.opt("task") == task) || (row.opt("occurrence") as? String) in ids
        changed()
        try {
            val ledger = store.load(LEDGER)?.takeIf { it.opt("scope") == scope } ?: return
            val rows = ledger.getJSONArray("pending").objects().map(Reminder::from)
            val retained = rows.filterNot { it.task == task || it.occurrence in ids }
            val delivered = ledger.getJSONArray("delivered").objects()
            val kept = delivered.filterNot { matches(it) }
            if (retained.size == rows.size && kept.size == delivered.size) return
            store.store(LEDGER, ledger.put("pending", JSONArray(retained.map(Reminder::json)))
                .put("delivered", JSONArray(kept)))
            context.armNext(retained)
            delivered.filter { matches(it) }.forEach {
                context.notificationManager().cancel(TAG + it.getString("token"), 1)
            }
            revision.update { it + 1 }
        } catch (_: Exception) {
            cancel(context, store, scope)
        }
    }

    @Synchronized
    fun pendingKeys(store: MemoryStore, actor: Owner): Set<String> =
        store.load(LEDGER)?.takeIf(actor::matches)?.optJSONArray("pending")?.objects()
            ?.map { Reminder.from(it).key }?.toSet().orEmpty()

    @Synchronized
    fun replace(context: Context, store: MemoryStore, actor: Owner, rows: List<Reminder>, revisionAtStart: Long) {
        if (refresh.value != revisionAtStart || owner(store) != actor ||
            store.load(optIn(actor.scope))?.opt("active") != true || !context.remindersAllowed()) {
            return
        }
        val previous = store.load(LEDGER)?.takeIf(actor::matches)
        if (previous == null) context.clearVisible()
        val delivered = previous?.optJSONArray("delivered") ?: JSONArray()
        val seen = delivered.objects().map { it.getString("key") }.toSet()
        val pending = rows.filterNot { it.coveredBy(seen) }
        val ledger = JSONObject().put("scope", actor.scope).put("generation", actor.generation)
            .put("version", actor.version).put("delivered", delivered)
            .put("pending", JSONArray(pending.map(Reminder::json)))
        store.store(LEDGER, ledger)
        context.createReminderChannel()
        if (pending.isNotEmpty() && pending.first().due <= System.currentTimeMillis()) {
            receive(context, store)
        } else {
            context.armNext(pending)
            revision.update { it + 1 }
        }
    }

    @Synchronized
    fun receive(context: Context, store: MemoryStore) {
        val actor = owner(store)
        val ledger = store.load(LEDGER) ?: return
        if (actor == null || !actor.matches(ledger) || !context.remindersAllowed() ||
            store.load(optIn(actor.scope))?.opt("active") != true) {
            cancel(context, store)
            return
        }
        val now = System.currentTimeMillis()
        val rows = ledger.getJSONArray("pending").objects().map(Reminder::from)
        val (due, later) = rows.partition { it.due <= now }
        val prior = ledger.getJSONArray("delivered").objects()
        val seen = prior.map { it.getString("key") }.toSet()
        val new = dueReminders(due, seen, now).map { item ->
            JSONObject().put("token", UUID.randomUUID().toString()).put("key", item.key)
                .put("task", item.task).put("occurrence", item.occurrence)
        }
        // Commit the receipt before the side effect. Boot/time-change replays cannot re-notify.
        ledger.put("pending", JSONArray(later.map(Reminder::json)))
            .put("delivered", JSONArray((prior + new).takeLast(MAX_REMINDERS)))
        store.store(LEDGER, ledger)
        context.armNext(later)
        new.forEach { context.showReminder(it.getString("token")) }
        revision.update { it + 1 }
    }

    @Synchronized
    fun resolve(store: MemoryStore, expected: Owner, token: String): String? {
        val ledger = store.load(LEDGER) ?: return null
        if (owner(store) != expected || !expected.matches(ledger) ||
            store.load(optIn(expected.scope))?.opt("active") != true) {
            return null
        }
        return ledger.getJSONArray("delivered").objects().singleOrNull { it.opt("token") == token }
            ?.stringOrNull("task")?.takeIf { UUID.fromString(it).toString() == it }
    }

    fun count(store: MemoryStore, scope: String): Int {
        val actor = owner(store)?.takeIf { it.scope == scope } ?: return 0
        return store.load(LEDGER)?.takeIf(actor::matches)?.optJSONArray("pending")?.length() ?: 0
    }
}

class TaskReminderReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action !in setOf(ALARM, GUEST_ALARM, Intent.ACTION_BOOT_COMPLETED, Intent.ACTION_MY_PACKAGE_REPLACED,
                Intent.ACTION_TIME_CHANGED, Intent.ACTION_TIMEZONE_CHANGED)) {
            return
        }
        val result = goAsync()
        CoroutineScope(SupervisorJob() + Dispatchers.IO).launch {
            try {
                MemoryStore(context.applicationContext).use { store ->
                    if (intent.action == Intent.ACTION_BOOT_COMPLETED || intent.action == Intent.ACTION_MY_PACKAGE_REPLACED) {
                        ChatJobs.resume(context.applicationContext, store)
                    }
                    if (intent.action != GUEST_ALARM) DeviceReminders.receive(context, store)
                    if (intent.action != ALARM) GuestReminders.refresh(store)
                }
            } catch (_: Exception) {
                // An unavailable key or unreadable ledger is never sufficient to show a reminder.
            } finally {
                result.finish()
            }
        }
    }
}

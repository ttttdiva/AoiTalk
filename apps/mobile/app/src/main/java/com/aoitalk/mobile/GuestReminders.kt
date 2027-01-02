package com.aoitalk.mobile

import android.app.AlarmManager
import android.app.Notification
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import com.aoitalk.mobile.notifications.MAX_REMINDERS
import com.aoitalk.mobile.notifications.Reminder
import com.aoitalk.mobile.notifications.TaskReminderReceiver
import com.aoitalk.mobile.notifications.coveredBy
import com.aoitalk.mobile.notifications.createReminderChannel
import com.aoitalk.mobile.notifications.dueReminders
import com.aoitalk.mobile.notifications.notificationManager
import com.aoitalk.mobile.notifications.reminderPlan
import com.aoitalk.mobile.notifications.remindersAllowed
import org.json.JSONArray
import org.json.JSONObject
import java.time.LocalTime
import java.time.ZoneId
import java.util.UUID

internal const val GUEST_ALARM = "com.aoitalk.mobile.GUEST_TASK_REMINDER"
private const val LEDGER = "guest:reminders:v1"
private const val TAG = "aoitalk.guest.reminder"

internal data class GuestAlerts(val enabled: Boolean = true, val offsets: List<Int> = emptyList()) {
    fun put(row: JSONObject): JSONObject = row.put("notifications", enabled).put("offsets", JSONArray(offsets))

    companion object {
        fun read(row: JSONObject, expo: Boolean = false): GuestAlerts {
            val active = if (expo) row.optInt("notifications_enabled", 0) == 1 || row.opt("notifications_enabled") == true
                else row.optBoolean("notifications", false)
            val raw = row.opt(if (expo) "reminder_offsets" else "offsets")
            val values = when (raw) {
                is JSONArray -> raw
                is String -> runCatching { JSONArray(raw) }.getOrNull()
                else -> null
            }
            val offsets = if (values == null) emptyList() else (0 until values.length())
                .mapNotNull { values.opt(it)?.toString()?.toIntOrNull() }.filter { it >= 0 }.distinct().sorted()
            return GuestAlerts(active, offsets)
        }
    }
}

/** Reuse the mobile planner with anonymous-only stable IDs, including imported Expo rows.
 * No task titles, foreign IDs or authenticated records enter the alarm payload. */
internal fun guestReminderPlan(
    rows: JSONArray, now: Long, zone: ZoneId, armed: Set<String> = emptySet(),
): List<Reminder> {
    val tasks = rows.objects().asSequence().mapNotNull { row ->
        val alerts = GuestAlerts.read(row)
        if (!alerts.enabled || row.opt("done") != false) return@mapNotNull null
        val period = GuestSchedule.read(row)
        if (!period.valid() || period.allDay) return@mapNotNull null
        val id = UUID.nameUUIDFromBytes(("guest:" + row.getString("id")).toByteArray()).toString()
        JSONObject().put("id", id).put("reminder_offsets", JSONArray(alerts.offsets))
            .put("start_at", period.start?.atTime(period.startTime ?: LocalTime.MIDNIGHT)?.toString())
            .put("end_at", period.due?.atTime(period.dueTime ?: LocalTime.MIDNIGHT)?.toString())
    }
    return reminderPlan(tasks, emptySequence(), emptySet(), 5, now, zone, armed)
}

private fun JSONObject.keysFor(name: String): Set<String> {
    val list = optJSONArray(name) ?: return emptySet()
    return (0 until list.length()).map { list.getString(it) }.toSet()
}

internal object GuestReminders {
    private fun signal(context: Context): PendingIntent = PendingIntent.getBroadcast(
        context, 2, Intent(context, TaskReminderReceiver::class.java).setAction(GUEST_ALARM), PendingIntent.FLAG_IMMUTABLE,
    )
    private fun alarms(context: Context) = requireNotNull(context.getSystemService(AlarmManager::class.java))
    private fun clear(context: Context) {
        alarms(context).cancel(signal(context))
        context.notificationManager().cancel(TAG, 1)
    }

    private fun hasPrincipal(store: MemoryStore) = store.readableDatabase.rawQuery(
        "SELECT 1 FROM objects WHERE slot IN (?,?) LIMIT 1", arrayOf(SERVER_TITLE, REAUTH_PRINCIPAL),
    ).use { it.moveToFirst() }

    // A failed guest login may resume only a previously guest-owned schedule.
    @Synchronized
    fun suspendForLogin(store: MemoryStore): Boolean {
        val context = store.reminderContext
        clear(context)
        val ledger = store.load(LEDGER) ?: JSONObject()
        val active = !ledger.optBoolean("blocked") && !hasPrincipal(store)
        store.store(LEDGER, ledger.put("blocked", true))
        return active
    }

    @Synchronized
    fun resumeGuest(store: MemoryStore) {
        if (hasPrincipal(store)) return
        val ledger = store.load(LEDGER) ?: JSONObject()
        store.store(LEDGER, ledger.put("blocked", false))
        refresh(store)
    }

    @Synchronized
    fun refresh(store: MemoryStore) {
        val context = store.reminderContext
        val ledger = store.load(LEDGER) ?: JSONObject()
        if (ledger.optBoolean("blocked") || hasPrincipal(store) || !context.remindersAllowed()) {
            clear(context)
            return
        }
        val now = System.currentTimeMillis()
        val seen = ledger.keysFor("delivered")
        val rows = store.load(GUEST_TASK_SLOT)?.getJSONArray("tasks") ?: JSONArray()
        val plan = guestReminderPlan(rows, now, ZoneId.systemDefault(), ledger.keysFor("armed"))
            .filterNot { it.coveredBy(seen) }
        val deliver = dueReminders(plan, seen, now)
        val future = plan.filter { it.due > now }
        val delivered = (seen + deliver.map { it.key }).toList().takeLast(MAX_REMINDERS)
        store.store(LEDGER, ledger.put("delivered", JSONArray(delivered))
            .put("armed", JSONArray(future.map { it.key })))
        val manager = alarms(context)
        val alarm = signal(context)
        if (future.isEmpty()) manager.cancel(alarm)
        else manager.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, future.first().due, alarm)
        if (deliver.isEmpty()) return
        context.createReminderChannel()
        if (!context.remindersAllowed() || hasPrincipal(store)) return
        val open = PendingIntent.getActivity(context, 2, Intent(context, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP), PendingIntent.FLAG_IMMUTABLE)
        val alert = Notification.Builder(context, "aoitalk-task-reminders")
            .setSmallIcon(R.drawable.ic_task_reminder)
            .setContentTitle(context.getString(R.string.app_name))
            .setContentText("予定しているタスクがあります。")
            .setVisibility(Notification.VISIBILITY_PRIVATE)
            .setCategory(Notification.CATEGORY_REMINDER)
            .setContentIntent(open).setAutoCancel(true).build()
        context.notificationManager().notify(TAG, 1, alert)
    }
}

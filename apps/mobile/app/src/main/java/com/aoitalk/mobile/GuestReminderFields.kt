package com.aoitalk.mobile

import android.Manifest
import android.content.Intent
import android.os.Build
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import com.aoitalk.mobile.notifications.createReminderChannel
import com.aoitalk.mobile.notifications.remindersAllowed

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun GuestReminderFields(
    alerts: GuestAlerts, schedule: GuestSchedule?, enabled: Boolean, done: Boolean, update: (GuestAlerts) -> Unit,
) {
    val context = LocalContext.current
    var allowed by remember { mutableStateOf(false) }
    var prompted by remember { mutableStateOf(false) }
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
        allowed = it && context.remindersAllowed()
        prompted = true
    }
    LifecycleResumeEffect(context) {
        allowed = context.remindersAllowed()
        onPauseOrDispose { }
    }
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text(if (alerts.enabled && alerts.offsets.isEmpty()) "通知・5分前" else "通知", modifier = Modifier.weight(1f), style = MaterialTheme.typography.titleSmall)
            Switch(alerts.enabled, { update(alerts.copy(enabled = it)) }, enabled = enabled,
                modifier = Modifier.semantics { contentDescription = "通知" })
        }
        if (alerts.enabled) {
            val presets = linkedMapOf(5 to "5分前", 15 to "15分前", 30 to "30分前", 60 to "1時間前", 1440 to "1日前")
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                for (offset in (presets.keys + alerts.offsets).sorted()) {
                    val current = offset in alerts.offsets
                    FilterChip(current, {
                        update(alerts.copy(offsets = if (current) alerts.offsets - offset else (alerts.offsets + offset).sorted()))
                    }, label = { Text(presets[offset] ?: if (offset == 0) "時刻どおり" else offset.toString() + "分前") }, enabled = enabled)
                }
            }
            val unavailable = when {
                done -> "通知対象外・完了済み"
                schedule == null || !schedule.valid() -> "日時が正しくありません"
                schedule.allDay -> "通知対象外・終日"
                schedule.startTime == null && schedule.dueTime == null -> "通知時刻未設定"
                else -> null
            }
            if (unavailable != null) Text(unavailable, style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
            if (!allowed) {
                val request = Build.VERSION.SDK_INT >= 33 && !prompted
                TextButton(onClick = {
                    context.createReminderChannel()
                    if (request) permission.launch(Manifest.permission.POST_NOTIFICATIONS)
                    else context.startActivity(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                        .putExtra(Settings.EXTRA_APP_PACKAGE, context.packageName))
                }, enabled = enabled) { Text(if (request) "Android の通知を許可" else "Android の通知設定を開く") }
            }
        }
    }
}

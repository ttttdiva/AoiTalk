package com.aoitalk.mobile

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.IBinder
import android.os.PowerManager
import android.util.Log
import androidx.core.app.ServiceCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

private const val CHANNEL = "workspace.sync"
private const val NOTIFICATION = 7301
private const val WAKE_LIMIT_MILLIS = 10 * 60_000L

/**
 * Android 15 and later cut every connection of an app about five seconds after
 * it leaves the screen. A pull takes longer than that, so a foreground service
 * covers it from start to end. The engine only sets the text; the service
 * watches it and stops itself, which avoids stopping a service that has not
 * reached startForeground yet.
 */
internal object SyncKeepAlive {
    internal val progress = MutableStateFlow<String?>(null)

    fun begin(context: Context, text: String) {
        progress.value = text
        try {
            context.startForegroundService(Intent(context, SyncService::class.java))
        } catch (error: IllegalStateException) {
            // Not startable from the background. The pull still runs and continues later if it is cut.
            Log.w("AoiTalkSync", "keep_alive_unavailable error=" + error.javaClass.simpleName)
        }
    }

    fun update(text: String) { progress.update { if (it == null) null else text } }

    fun end() { progress.value = null }
}

class SyncService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var watcher: Job? = null
    private var latestStart = 0
    private var wake: PowerManager.WakeLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        latestStart = startId
        try {
            ServiceCompat.startForeground(this, NOTIFICATION, notice(SyncKeepAlive.progress.value ?: "同期を終了しています"),
                ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
        } catch (error: IllegalStateException) {
            Log.w("AoiTalkSync", "keep_alive_refused error=" + error.javaClass.simpleName)
            stopSelf(startId)
            return START_NOT_STICKY
        }
        if (wake == null) {
            wake = getSystemService(PowerManager::class.java)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "aoitalk:sync").apply { setReferenceCounted(false) }
        }
        wake?.acquire(WAKE_LIMIT_MILLIS)
        if (SyncKeepAlive.progress.value == null) finish()
        if (watcher == null) watcher = scope.launch {
            SyncKeepAlive.progress.collect { text ->
                if (text == null) finish()
                else getSystemService(NotificationManager::class.java).notify(NOTIFICATION, notice(text))
            }
        }
        return START_NOT_STICKY
    }

    private fun finish() {
        wake?.takeIf { it.isHeld }?.release()
        ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        // A newer start keeps the service alive and calls onStartCommand again.
        stopSelf(latestStart)
    }

    override fun onTimeout(startId: Int, fgsType: Int) = finish()

    override fun onDestroy() {
        scope.cancel()
        wake?.takeIf { it.isHeld }?.release()
        super.onDestroy()
    }

    private fun notice(text: String): Notification {
        val manager = getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel(CHANNEL, "同期", NotificationManager.IMPORTANCE_LOW).apply {
            description = "同期している間だけ表示します。"
            setShowBadge(false)
        })
        val tap = PendingIntent.getActivity(this, NOTIFICATION, Intent(this, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP), PendingIntent.FLAG_IMMUTABLE)
        return Notification.Builder(this, CHANNEL)
            .setSmallIcon(R.drawable.ic_task_reminder)
            .setContentTitle("AoiTalk")
            .setContentText(text)
            .setContentIntent(tap)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .build()
    }
}

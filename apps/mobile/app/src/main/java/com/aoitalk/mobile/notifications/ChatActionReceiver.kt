package com.aoitalk.mobile.notifications

import android.Manifest
import android.annotation.SuppressLint
import android.app.*
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import com.aoitalk.mobile.MainActivity
import com.aoitalk.mobile.MemoryStore
import com.aoitalk.mobile.R
import com.aoitalk.mobile.work.Ask
import com.aoitalk.mobile.work.AskAnswer
import kotlinx.coroutines.*

internal const val MESSAGES = "chat.messages"
internal const val QUESTIONS = "aoidots.questions"
internal const val RECEIVING = "aoidots.receiving"
private const val TAG = "aoidots.ask."
internal val Envelope.tag get() = TAG + token
private const val REPLY = "reply"
internal const val STOP = "aoidots.receive.stop"
internal const val HIDDEN_MESSAGE_TEXT = "新しいメッセージ"

/**
 * Keep notifications visible on the lock screen while hiding the body when requested.
 * Used by both chat message notifications and AoiDots question notifications.
 */
internal fun Notification.Builder.applyLockScreenPrivacy(
    context: Context,
    channel: String,
    hide: Boolean,
    publicTitle: String,
    publicText: String = HIDDEN_MESSAGE_TEXT,
): Notification.Builder {
    if (!hide) return setVisibility(Notification.VISIBILITY_PUBLIC).setPublicVersion(null)
    val publicVersion = Notification.Builder(context, channel)
        .setSmallIcon(R.drawable.ic_task_reminder)
        .setCategory(Notification.CATEGORY_MESSAGE)
        .setContentTitle(publicTitle)
        .setContentText(publicText)
        .setVisibility(Notification.VISIBILITY_PUBLIC)
        .setOnlyAlertOnce(true)
        .build()
    return setVisibility(Notification.VISIBILITY_PRIVATE).setPublicVersion(publicVersion)
}

internal fun Context.chatChannels() {
    notificationManager().createNotificationChannels(listOf(
        NotificationChannel(MESSAGES, "メッセージ", NotificationManager.IMPORTANCE_HIGH),
        NotificationChannel(QUESTIONS, "返事がいる質問", NotificationManager.IMPORTANCE_HIGH),
        NotificationChannel(RECEIVING, "チャットの受け取り", NotificationManager.IMPORTANCE_LOW).apply {
            setSound(null, null)
            setShowBadge(false)
        },
    ))
}

internal fun Context.chatAllowed(channel: String? = null) = (Build.VERSION.SDK_INT < 33 ||
    checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED) &&
    notificationManager().areNotificationsEnabled() &&
    (channel == null || notificationManager().getNotificationChannel(channel)?.importance != NotificationManager.IMPORTANCE_NONE)

internal fun Context.dismissChat(token: String) = notificationManager().cancel(TAG + token, 1)
internal fun Context.clearQuestions() {
    val manager = notificationManager()
    manager.activeNotifications.filter { it.tag?.startsWith(TAG) == true }.forEach { manager.cancel(it.tag, it.id) }
}

private fun Context.builder(channel: String) = Notification.Builder(this, channel)
    .setSmallIcon(R.drawable.ic_task_reminder)
    .setOnlyAlertOnce(true)

@SuppressLint("MissingPermission")
internal fun Context.failedReply(error: String) {
    if (chatAllowed()) notificationManager().notify(TAG + "failure", 2,
        builder(RECEIVING).setContentTitle("AoiDots").setContentText(error).setAutoCancel(true)
            .setContentIntent(PendingIntent.getActivity(this, 2, Intent(this, MainActivity::class.java),
                PendingIntent.FLAG_IMMUTABLE)).build())
}

@SuppressLint("MissingPermission")
internal fun Context.question(
    row: Envelope, options: ChatOptions, status: String? = null,
    open: Intent = Intent(this, MainActivity::class.java).setAction(OPEN_REMINDER + row.token),
    receiver: Intent = Intent(this, ChatActionReceiver::class.java),
) {
    if (!chatAllowed(QUESTIONS)) return
    chatChannels()
    val ask = row.ask
    val notice = builder(QUESTIONS).setContentTitle(ask.question)
        .setContentText(status ?: ask.chatTitle)
        .setStyle(Notification.BigTextStyle().bigText(status ?: ask.chatTitle).setBigContentTitle(ask.question))
        .setContentIntent(PendingIntent.getActivity(this, 0, open, PendingIntent.FLAG_IMMUTABLE))
        .applyLockScreenPrivacy(this, QUESTIONS, options.hide, "AoiDots", HIDDEN_MESSAGE_TEXT)

    fun action(index: Int, title: String) {
        val free = index == -1
        val flags = when {
            !free -> PendingIntent.FLAG_IMMUTABLE
            Build.VERSION.SDK_INT >= 31 -> PendingIntent.FLAG_MUTABLE
            else -> 0
        }
        val intent = Intent(receiver).setAction("${row.token}/$index")
        val pending = PendingIntent.getBroadcast(this, 0, intent, flags)
        val button = Notification.Action.Builder(null, title, pending)
        if (Build.VERSION.SDK_INT >= 31) button.setAuthenticationRequired(true)
        if (free) button.addRemoteInput(RemoteInput.Builder(REPLY).setLabel("返事を書く").build())
        notice.addAction(button.build())
    }
    if (status == null && ask.inline()) {
        ask.choices.take(2).forEachIndexed { index, choice -> action(index, choice.label) }
        if (ask.canWrite()) action(-1, "返信")
    }
    notificationManager().notify(row.tag, 1, notice.build())
}

internal fun Intent.notificationAnswer(ask: Ask): AskAnswer? {
    if (ask.state != "open" || !ask.inline()) return null
    return when (val index = action?.substringAfter('/')?.toIntOrNull() ?: return null) {
        -1 -> RemoteInput.getResultsFromIntent(this)?.getCharSequence(REPLY)?.toString()
            ?.takeIf { ask.canWrite() && it.isNotBlank() && it.length <= 20_000 }
            ?.let { AskAnswer(ask.version, text = it) }
        0, 1 -> ask.choices.getOrNull(index)?.let { AskAnswer(ask.version, it.id) }
        else -> null
    }
}

class ChatActionReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val action = intent.action ?: return
        val pending = goAsync()
        val app = context.applicationContext
        CoroutineScope(Dispatchers.IO).launch {
            try {
                MemoryStore(app).use { store ->
                    val actor = owner(store) ?: return@use
                    val options = ChatOptions.read(store.load(actor.settingsKey))
                    if (options.mode == ReceiveMode.Off) return@use
                    if (action == STOP) {
                        ChatJobs.configure(app, store, actor, options.copy(mode = ReceiveMode.Periodic, chosen = true))
                        return@use
                    }
                    val token = action.substringBefore('/')
                    val row = ChatReplies.edit(store, actor) { mail -> mail.rows.find { it.token == token } }
                        ?: return@use
                    if (!row.posted || row.reply != null || !app.chatAllowed(QUESTIONS)) return@use
                    if (app.getSystemService(KeyguardManager::class.java).isDeviceLocked) {
                        app.question(row, options, "ロックを解除して開いてください")
                        return@use
                    }
                    val answer = intent.notificationAnswer(row.ask) ?: run {
                        app.question(row, options, "アプリを開いて返事を確認してください")
                        return@use
                    }
                    val staged = ChatReplies.edit(store, actor) { mail ->
                        val current = mail.find(row.ask.id)
                        if (current?.token != token || !current.posted || !current.stage(answer)) false
                        else {
                            val online = app.getSystemService(android.net.ConnectivityManager::class.java).activeNetwork != null
                            app.question(current, options, if (online) "送っています" else "つながったら送ります")
                            true
                        }
                    }
                    if (staged) ChatJobs.request(app)
                }
            } catch (_: Exception) {
                app.failedReply("送信状況を「今日」で確認してください")
            } finally {
                pending.finish()
            }
        }
    }
}

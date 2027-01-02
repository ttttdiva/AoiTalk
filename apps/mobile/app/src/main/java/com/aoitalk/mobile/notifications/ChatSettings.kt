package com.aoitalk.mobile.notifications

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import com.aoitalk.mobile.chat.Conversations
import com.aoitalk.mobile.chat.Thread
import com.aoitalk.mobile.operations.ToggleLine
import com.aoitalk.mobile.work.*
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.*

internal fun Ask.destination(page: ChatMessages?): String = when {
    !inline() -> "operations"
    place == "desk" -> "dots"
    else -> {
        // The room shows open questions outside its current page below the messages.
        val anchor = page?.messages?.lastOrNull { it.askId == id && it.kind == "ask" }?.id
        "work/$chatId" + (anchor?.let { "/$it" } ?: "")
    }
}

internal suspend fun openQuestion(client: AuthenticatedClient, token: String, open: (String) -> Unit): Boolean {
    val revision = client.permissionRevision.value
    val route = withContext(Dispatchers.IO) {
        val actor = owner(client.store)?.takeIf { it.scope == client.scope && it.version == client.account.sessionVersion }
            ?: return@withContext null
        val mail = ChatMail(client.store.load(actor.mailKey) ?: return@withContext null)
        val ask = mail.rows.find { it.token == token && it.posted }?.ask ?: return@withContext null
        if (ask.place == "desk") return@withContext ask.destination(null)
        val page = try {
            if (client.online.value) WorkApi(client).messages(ask.chatId)
            else client.readLocal("work.chat.${ask.chatId}")?.takeIf { it.optString("grant") == actor.generation }
                ?.optJSONObject("page")?.let(::ChatMessages)
        } catch (e: Exception) {
            ensureActive()
            if (e is RequestError && deniesAccess(e)) return@withContext null
            null
        }
        ask.destination(page)
    } ?: return false
    if (revision == client.permissionRevision.value) open(route)
    return true
}

@Composable
internal fun ChatBinding(client: AuthenticatedClient, work: WorkStore?, verified: Boolean, chat: Conversations) {
    val context = LocalContext.current.applicationContext
    var visible by remember { mutableStateOf(false) }
    LifecycleResumeEffect(client) {
        visible = true
        onPauseOrDispose { visible = false }
    }
    if (!verified) return
    val screenScope = rememberCoroutineScope()
    val revision by client.permissionRevision.collectAsStateWithLifecycle()
    var account by remember(client, work, revision) { mutableStateOf<ChatAccount?>(null) }
    DisposableEffect(client, work, revision) {
        onDispose { ChatJobs.active.compareAndSet(account, null) }
    }
    LaunchedEffect(client, work, revision) {
        while (isActive) {
            try {
                val (actor, settings) = withContext(Dispatchers.IO) {
                    val actor = requireNotNull(owner(client.store))
                    check(actor.scope == client.scope && actor.version == client.account.sessionVersion)
                    val settings = ChatOptions.read(client.store.load(actor.settingsKey))
                    ChatReplies.edit(client.store, actor) { }
                    MessageAlerts.initialize(client.store, actor)
                    ChatJobs.schedule(context, settings.mode)
                    actor to settings
                }
                ChatJobs.options.value = settings
                account = ChatAccount(client, actor, work, screenScope)
                ChatJobs.active.value = account
                break
            } catch (e: Exception) {
                ensureActive()
                delay(5_000)
            }
        }
    }
    val current = account ?: return
    val options by ChatJobs.options.collectAsStateWithLifecycle()
    val online by client.online.collectAsStateWithLifecycle()
    LaunchedEffect(current, online, visible, options.chosen, options.mode) {
        if (options.chosen || options.mode == ReceiveMode.Live) return@LaunchedEffect
        val index = chat.archive.index.first { it.ready }
        if (online && visible && !index.busy && index.query.isBlank() && index.threads.none { it.withPeople(client.userId) }) {
            chat.archive.refresh(allModes = true)
        }
        combine(chat.room.map { it?.thread }.distinctUntilChanged(), chat.archive.index) { room, list ->
            room?.withPeople(client.userId) == true || list.threads.any { it.withPeople(client.userId) }
        }.first { it }
        while (isActive) {
            try {
                withContext(Dispatchers.IO) { ChatJobs.enableGroup(context, current) }
                break
            } catch (_: Exception) {
                ensureActive()
                delay(5_000)
            }
        }
    }
    LaunchedEffect(current, options.mode, visible) {
        if (visible && options.mode == ReceiveMode.Live) ChatJobs.startLive(context)
    }
    LaunchedEffect(current, online, visible) {
        if (!online || !visible) return@LaunchedEffect
        merge(ChatJobs.refresh.map { Unit }, work?.changes?.filter { it.type == "chat.ask" }?.map { Unit } ?: emptyFlow(),
            work?.state?.map { it.connected }?.distinctUntilChanged()?.filter { it }?.map { Unit } ?: emptyFlow())
            .conflate().collect {
                if (ChatJobs.options.value.mode != ReceiveMode.Off || ChatReplies.state.value.waiting.isNotEmpty()) {
                    try {
                        ChatJobs.sync(context, current)
                    } catch (e: Exception) {
                        ensureActive()
                        if (isTransient(e)) ChatJobs.schedule(context, ChatJobs.options.value.mode)
                    }
                }
            }
    }
}

internal fun Thread.withPeople(userId: String) =
    group && !local && !unavailable && (sharedWithPeople || ownerId.isNotBlank() && ownerId != userId)

@Composable
internal fun RoomNotifications(client: MobileClient, thread: Thread) {
    val bound by ChatJobs.active.collectAsStateWithLifecycle()
    val account = bound?.takeIf { it.client.scope == client.scope } ?: return
    val context = LocalContext.current.applicationContext
    var visible by remember { mutableStateOf(false) }
    LifecycleResumeEffect(account, thread.id) {
        visible = true
        MessageAlerts.enter(context, account, thread.id)
        onPauseOrDispose {
            visible = false
            MessageAlerts.leave(account, thread.id)
        }
    }
    LaunchedEffect(account, visible, thread.id) {
        if (!visible) return@LaunchedEffect
        client.events.collect { event ->
            if (ChatJobs.running.value) return@collect
            val row = MessageAlert.event(event)?.takeIf { it.room == thread.id } ?: return@collect
            withContext(Dispatchers.IO) {
                runCatching { MessageAlerts.receive(context, account, row) }
            }
        }
    }
    val options by ChatJobs.options.collectAsStateWithLifecycle()
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted && ChatJobs.options.value.mode == ReceiveMode.Live) ChatJobs.startLive(context)
    }
    LaunchedEffect(account, visible, options.mode, thread.withPeople(client.userId)) {
        if (!visible || !thread.withPeople(client.userId) || options.mode == ReceiveMode.Off || Build.VERSION.SDK_INT < 33 ||
            context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED) {
            return@LaunchedEffect
        }
        val prefs = context.getSharedPreferences("chat.notifications", android.content.Context.MODE_PRIVATE)
        if (!prefs.getBoolean("asked", false)) {
            prefs.edit().putBoolean("asked", true).apply()
            permission.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
    }
}

@Composable
internal fun ChatSettings(client: MobileClient) {
    val account by ChatJobs.active.collectAsStateWithLifecycle()
    val active = account?.takeIf { it.client === client } ?: return
    val context = LocalContext.current
    val options by ChatJobs.options.collectAsStateWithLifecycle()
    val running by ChatJobs.running.collectAsStateWithLifecycle()
    var dialog by remember(active) { mutableStateOf(false) }
    var allowed by remember { mutableStateOf(context.chatAllowed()) }
    LifecycleResumeEffect(active) {
        allowed = context.chatAllowed()
        onPauseOrDispose { }
    }
    val label = when {
        options.mode == ReceiveMode.Off -> "受け取らない"
        !allowed -> "通知が許可されていません"
        options.mode == ReceiveMode.Periodic -> "定期的に確認"
        running -> "画面を閉じている間も受け取る"
        else -> "定期的に確認中"
    }
    ItemRow("メッセージと質問", label) { dialog = true }
    if (!dialog) return
    val action = rememberAction(active)
    fun change(next: ChatOptions) {
        action.run {
            withContext(Dispatchers.IO) { ChatJobs.configure(context, active.client.store, active.actor, next) }
        }
    }
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        allowed = context.chatAllowed()
        if (granted && options.mode == ReceiveMode.Live) ChatJobs.startLive(context)
    }
    AlertDialog(onDismissRequest = { dialog = false }, title = { Text("メッセージと質問") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                for ((mode, name) in listOf(ReceiveMode.Off to "受け取らない",
                    ReceiveMode.Periodic to "定期的に確認", ReceiveMode.Live to "バックグラウンドで即時受信")) {
                    TextButton({
                        context.chatChannels()
                        change(options.copy(mode = mode, chosen = true))
                        val prefs = context.getSharedPreferences("chat.notifications", android.content.Context.MODE_PRIVATE)
                        if (mode != ReceiveMode.Off && Build.VERSION.SDK_INT >= 33 && !prefs.getBoolean("asked", false) &&
                            context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                            prefs.edit().putBoolean("asked", true).apply()
                            permission.launch(Manifest.permission.POST_NOTIFICATIONS)
                        }
                    }, enabled = !action.busy, modifier = Modifier.fillMaxWidth()) {
                        RadioButton(mode == options.mode, null)
                        Text(name, Modifier.weight(1f).padding(start = 10.dp))
                    }
                }
                if (!allowed) TextButton({
                    context.startActivity(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                        .putExtra(Settings.EXTRA_APP_PACKAGE, context.packageName))
                }) { Text("端末の通知設定を開く") }
                if (options.mode == ReceiveMode.Live) {
                    if (allowed && !running) TextButton({
                        action.run { context.startForegroundService(Intent(context, ChatReceiveService::class.java)) }
                    }) { Text("受け取りを再開") }
                }
                ToggleLine("ロック画面で本文を隠す", options.hide, !action.busy) { change(options.copy(hide = it)) }
                ActionStatus(action)
            }
        }, confirmButton = { TextButton({ dialog = false }) { Text("閉じる") } })
}

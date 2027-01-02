package com.aoitalk.mobile.notifications

import android.app.*
import android.app.job.*
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.os.Build
import android.os.IBinder
import androidx.core.app.ServiceCompat
import com.aoitalk.mobile.*
import com.aoitalk.mobile.work.WorkStore
import com.aoitalk.mobile.work.allowsWork
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.*
import java.lang.ref.WeakReference
import kotlin.random.Random

private const val LIVE = 7312
private const val PERIODIC = 7313
private const val SEND = 7314

internal data class ChatAccount(
    val client: AuthenticatedClient, val actor: Owner, val work: WorkStore? = null,
    val screenScope: CoroutineScope? = null,
)

internal object ChatJobs {
    val active = MutableStateFlow<ChatAccount?>(null)
    val options = MutableStateFlow(ChatOptions())
    val running = MutableStateFlow(false)
    val refresh = MutableStateFlow(0L)
    private var restoring: WeakReference<Session>? = null
    val screen = MutableStateFlow(false)
    private val restoration = Mutex()
    @Volatile private var background: ChatAccount? = null

    @Synchronized
    fun screenStarted() {
        screen.value = true
        restoring?.get()?.retire()
    }

    @Synchronized
    fun screenClosed() {
        active.value = null
        screen.value = false
    }

    private fun job(context: Context, id: Int) =
        JobInfo.Builder(id, ComponentName(context, ChatCheckService::class.java))
            .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)

    fun request(context: Context) {
        context.getSystemService(JobScheduler::class.java).schedule(job(context, SEND).setPersisted(true).build())
        refresh.update { it + 1 }
    }

    fun schedule(context: Context, mode: ReceiveMode) {
        val scheduler = context.getSystemService(JobScheduler::class.java)
        if (mode == ReceiveMode.Off) scheduler.cancel(PERIODIC)
        else if (scheduler.getPendingJob(PERIODIC) == null) {
            scheduler.schedule(job(context, PERIODIC).setPeriodic(15 * 60_000L).setPersisted(true).build())
        }
        if (mode != ReceiveMode.Live) context.stopService(Intent(context, ChatReceiveService::class.java))
    }

    @Synchronized
    fun enableGroup(context: Context, account: ChatAccount) {
        val store = account.client.store
        val settings = ChatOptions.read(store.load(account.actor.settingsKey))
        if (settings != settings.forGroup()) configure(context, store, account.actor, settings.forGroup())
    }

    @Synchronized
    fun configure(context: Context, store: MemoryStore, actor: Owner, value: ChatOptions) {
        ChatReplies.edit(store, actor) { mail ->
            store.store(actor.settingsKey, value.json())
            if (value.mode == ReceiveMode.Off) context.clearChats()
            else MessageAlerts.visibility(context, value.hide)
            val visible = context.notificationManager().activeNotifications.mapNotNull { it.tag }.toSet()
            for (row in mail.rows) {
                if (value.mode == ReceiveMode.Off) row.json.put("posted", false)
                else if (row.posted && row.tag in visible) {
                    context.question(row, value, if (row.reply != null) "つながったら送ります" else null)
                }
            }
        }
        options.value = value
        schedule(context, value.mode)
        refresh.update { it + 1 }
    }

    fun startLive(context: Context) {
        if (context.chatAllowed()) {
            runCatching { context.startForegroundService(Intent(context, ChatReceiveService::class.java)) }
        }
    }

    fun resume(context: Context, store: MemoryStore) {
        val actor = owner(store, restoring = true) ?: return
        val settings = ChatOptions.read(store.load(actor.settingsKey))
        schedule(context, settings.mode)
        if (settings.mode == ReceiveMode.Live) startLive(context)
    }

    fun checkOwner(context: Context, store: MemoryStore, scope: String?) {
        val actor = runCatching { owner(store, restoring = true) }.getOrNull()
        val bound = active.value?.actor ?: background?.actor ?: ChatReplies.state.value.owner
        if (actor == null || (bound != null && bound.scope == scope && bound != actor)) clear(context)
    }

    fun forget(client: AuthenticatedClient) {
        client.store.transaction { db ->
            db.delete("objects", "slot GLOB ?", arrayOf("chat:mail:${client.scope}:*"))
            db.delete("objects", "slot GLOB ?", arrayOf("chat:messages:${client.scope}:*"))
        }
    }

    fun clear(context: Context) {
        active.value = null
        options.value = ChatOptions()
        ChatReplies.state.value = ReplyState()
        context.clearChats()
        schedule(context, ReceiveMode.Off)
        context.getSystemService(JobScheduler::class.java).cancel(SEND)
    }

    suspend fun sync(context: Context, account: ChatAccount) = withContext(Dispatchers.IO) {
        // Failure of either API must not block the other or strand a queued reply.
        val messages = runCatching {
            if (ChatOptions.read(account.client.store.load(account.actor.settingsKey)).mode != ReceiveMode.Off) {
                MessageAlerts.sync(context, account)
            }
        }
        ensureActive()
        ChatReplies.sync(context, account.client, account.actor)
        messages.getOrThrow()
    }

    suspend fun check(context: Context): Boolean {
        val current = active.value ?: background
        if (current != null) {
            sync(context, current)
            return true
        }
        return restored(context) { sync(context, it) }
    }

    // A cold job and the live service share one restored transport. The UI
    // retires it synchronously before restoring its own copy of the account.
    suspend fun restored(context: Context, use: suspend (ChatAccount) -> Unit): Boolean {
        if (!restoration.tryLock()) return false
        return try {
            restoreAccount(context, use)
        } finally {
            restoration.unlock()
        }
    }

    private suspend fun restoreAccount(context: Context, use: suspend (ChatAccount) -> Unit): Boolean {
        MemoryStore(context).use { store ->
            val actor = owner(store, restoring = true) ?: run {
                context.clearChats()
                return true
            }
            val saved = store.load(SERVER_TITLE) ?: return false
            val account = Account.from(saved)
            val session = synchronized(this) {
                if (screen.value) return false
                Session(context, store, Portal(store), account.origin, previousPrincipal = saved,
                    expectedPrincipal = account).also { restoring = WeakReference(it) }
            }
            try {
                val confirmed = runInterruptible { session.restore(saved) }
                if (!session.verifiedOnline() || owner(store) != actor) return false
                val current = ChatAccount(AuthenticatedClient(context, session, confirmed, {}, {}), actor)
                background = current
                use(current)
                return true
            } finally {
                background = null
                session.retire()
                synchronized(this) { restoring = null }
            }
        }
    }
}

class ChatCheckService : JobService() {
    private val jobs = mutableMapOf<Int, Job>()
    override fun onStartJob(params: JobParameters): Boolean {
        jobs[params.jobId] = CoroutineScope(Dispatchers.Main).launch {
            val ok = runCatching { withContext(Dispatchers.IO) { ChatJobs.check(applicationContext) } }
            ensureActive()
            val retry = params.jobId == SEND && !ok.getOrDefault(false)
            if (retry) withContext(Dispatchers.IO) {
                runCatching {
                    MemoryStore(applicationContext).use { store ->
                        val actor = owner(store) ?: return@use
                        val settings = ChatOptions.read(store.load(actor.settingsKey))
                        ChatReplies.edit(store, actor) { mail ->
                            mail.rows.filter { it.posted && it.reply != null }.forEach {
                                question(it, settings, "つながったら送ります")
                            }
                        }
                    }
                }
            }
            jobs.remove(params.jobId)
            jobFinished(params, retry)
        }
        return true
    }

    override fun onStopJob(params: JobParameters): Boolean {
        jobs.remove(params.jobId)?.cancel()
        return params.jobId == SEND
    }

    override fun onDestroy() {
        jobs.values.forEach { it.cancel() }
        super.onDestroy()
    }
}

class ChatReceiveService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var listener: Job? = null
    override fun onBind(intent: Intent?): IBinder? = null

    private fun notice(text: String): Notification {
        val stop = PendingIntent.getBroadcast(this, LIVE,
            Intent(this, ChatActionReceiver::class.java).setAction(STOP), PendingIntent.FLAG_IMMUTABLE)
        return Notification.Builder(this, RECEIVING).setSmallIcon(R.drawable.ic_task_reminder)
            .setContentTitle(text).setOngoing(true).setOnlyAlertOnce(true)
            .setContentIntent(PendingIntent.getActivity(this, LIVE, Intent(this, MainActivity::class.java),
                PendingIntent.FLAG_IMMUTABLE))
            .addAction(Notification.Action.Builder(null, "止める", stop).build()).build()
    }

    private fun show(text: String) {
        val type = if (Build.VERSION.SDK_INT >= 34) ServiceInfo.FOREGROUND_SERVICE_TYPE_REMOTE_MESSAGING else 0
        ServiceCompat.startForeground(this, LIVE, notice(text), type)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        try {
            chatChannels()
            show("チャットに接続しています")
            ChatJobs.running.value = true
        } catch (_: RuntimeException) {
            stopSelf(startId)
            return START_NOT_STICKY
        }
        if (listener == null) listener = scope.launch {
            combine(ChatJobs.screen, ChatJobs.active) { screen, account -> screen to account }
                .distinctUntilChanged().collectLatest { (screen, account) ->
                    if (screen && account == null) return@collectLatest
                    var backoff = 2_000L
                    while (isActive) {
                        try {
                            if (screen) listen(requireNotNull(account))
                            else if (ChatJobs.restored(applicationContext) { listen(it) }) {
                                stopSelf()
                                return@collectLatest
                            }
                        } catch (e: Exception) {
                            currentCoroutineContext().ensureActive()
                            if (e is RequestError && deniesAccess(e)) {
                                stopSelf()
                                return@collectLatest
                            }
                        }
                        delay(Random.nextLong(backoff / 2, backoff))
                        backoff = (backoff * 2).coerceAtMost(120_000L)
                    }
                }
        }
        return START_STICKY
    }

    private suspend fun listen(account: ChatAccount) = coroutineScope {
        val client = account.client
        val settings = ChatOptions.read(client.store.load(account.actor.settingsKey))
        if (settings.mode != ReceiveMode.Live || !chatAllowed()) {
            stopSelf()
            return@coroutineScope
        }
        // The socket can outlive the bearer even without any network changes.
        // Leave the saved-account block and re-prove identity before receiving again.
        if (!ChatJobs.screen.value) launch {
            while (isActive) {
                val remaining = client.remainingMillis()
                if (remaining <= 0) throw java.io.IOException("session expired")
                delay(remaining)
            }
        }
        launch(start = CoroutineStart.UNDISPATCHED) {
            client.events.collect { event ->
                try {
                    val row = MessageAlert.event(event)
                    if (row != null) MessageAlerts.receive(this@ChatReceiveService, account, row)
                    else {
                        val eventType = event.optJSONObject("data")?.stringOrNull("type") ?: event.opt("type")
                        if (eventType == "chat.ask") {
                            ChatReplies.sync(this@ChatReceiveService, client, account.actor)
                        } else if (eventType == "message_deleted") {
                            val data = event.optJSONObject("data") ?: event
                            val roomId = data.stringOrNull("session_id") ?: event.stringOrNull("session_id")
                            val msgId = data.stringOrNull("message_id") ?: event.stringOrNull("message_id")
                            if (roomId != null && msgId != null) {
                                MessageAlerts.dismissDeleted(this@ChatReceiveService, account, roomId, msgId)
                            }
                        }
                    }
                } catch (_: Exception) {
                    ensureActive() // A transient failure is recovered by the next check.
                }
            }
        }
        client.hasScreenSocket.collectLatest { connected ->
            if (connected) show("チャットに接続中")
            else connect(account)
        }
    }

    private suspend fun sessionId(client: AuthenticatedClient): String {
        if (allowsWork(client.get("/api/capabilities").obj())) {
            return client.get("/api/aoidots/thread").obj().getString("session_id")
        }
        // An authenticated /ws needs a readable session. chat.notify is user-wide.
        val rows = client.get("/api/conversations", mapOf("limit" to "100", "offset" to "0"))
            .obj().getJSONArray("conversations").objects()
        return rows.firstNotNullOfOrNull {
            if (it.optBoolean("unavailable") || it.stringOrNull("deleted_at") != null) null else it.stringOrNull("id")
        } ?: throw ProtocolError()
    }

    private suspend fun connect(account: ChatAccount) {
        val client = account.client
        val network = getSystemService(ConnectivityManager::class.java)
        var backoff = 2_000L
        while (currentCoroutineContext().isActive && chatAllowed() && owner(client.store) == account.actor) {
            try {
                if (network.activeNetwork != null) {
                    val id = sessionId(client)
                    client.receiveEvents(id).takeWhile { it.optString("type") != "socket_disconnected" }.collect { event ->
                        if (event.optString("type") == "socket_connected") {
                            backoff = 2_000L
                            show("チャットに接続中")
                            runCatching { ChatJobs.sync(this, account) }
                            currentCoroutineContext().ensureActive()
                        }
                    }
                }
            } catch (e: Exception) {
                currentCoroutineContext().ensureActive()
                if (e is RequestError && e.status == 401) break
            }
            show("チャットの再接続を待っています")
            delay(Random.nextLong(backoff / 2, backoff))
            backoff = (backoff * 2).coerceAtMost(120_000L)
        }
        if (client.remainingMillis() <= 0) throw java.io.IOException("session expired")
        stopSelf()
    }

    override fun onDestroy() {
        scope.cancel()
        ChatJobs.running.value = false
        super.onDestroy()
    }
}

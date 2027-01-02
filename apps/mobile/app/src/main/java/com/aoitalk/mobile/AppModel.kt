package com.aoitalk.mobile

import android.app.Application
import android.content.Intent
import androidx.core.content.edit
import android.net.ConnectivityManager
import android.net.Network
import android.net.Uri
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import com.aoitalk.mobile.docs.SharedClip

internal data class Connection(
    val restoring: Boolean = true,
    val showLogin: Boolean = false,
    val requiresSignIn: Boolean = false,
    val canRetryRestore: Boolean = false,
    val busy: Boolean = true,
    val message: String? = null,
    val passwordTarget: Account? = null,
    val servers: List<String> = emptyList(),
    val portal: GatewayStatus = GatewayStatus(),
    val resumeAccount: Boolean = false,
    val pairedServers: Set<String> = emptySet(),
    val client: AuthenticatedClient? = null,
    val sync: SyncEngine? = null,
    val theme: String = "system",
    val update: MobileUpdate? = null,
    val failedUpdate: MobileUpdate? = null,
    val readyUpdate: MobileUpdate? = null,
    val updateDownloading: Boolean = false,
    val updateProgress: UpdateProgress? = null,
    val installBlocked: Boolean = false,
    val checking: Boolean = false,
    val checkAccount: Boolean = false,
    val updateMessage: String? = null,
)

internal class AppModel(application: Application, private val saved: SavedStateHandle) : AndroidViewModel(application) {
    internal val store = MemoryStore(application)
    // Which screen and conversation were open. Kept across a re-sign-in of the
    // same account and, through the saved instance state, across a process
    // that Android stopped in the background. Removing the app from recents
    // drops the saved state, so a fresh launch starts on Today.
    internal var screenState = restoreScreens()
        private set
    private var screenOwner: String? = saved.get<String>("screens.owner")

    private fun restoreScreens() = WorkspaceScreenState().apply {
        saved.get<ArrayList<String>>("screens.stack")?.takeIf { it.isNotEmpty() }?.let {
            stack.clear()
            stack.addAll(it.map(::workspaceRoute))
        }
        lastChat = saved.get<String>("screens.chat")
    }

    internal fun saveScreens(stack: List<String>, chat: String?) {
        if (stack.isNotEmpty()) saved["screens.stack"] = ArrayList(stack)
        saved["screens.chat"] = chat
    }

    private fun resetScreens() {
        screenState = WorkspaceScreenState()
        saved.remove<ArrayList<String>>("screens.stack")
        saved.remove<String>("screens.chat")
    }
    private val updater = MobileUpdater(application)
    private val portal = Portal(store)
    private val prefs = application.getSharedPreferences("workspace.appearance", 0)
    private val connectivity = application.getSystemService(ConnectivityManager::class.java)
    // An old build may have stored a different type; a ClassCastException
    // here would crash every launch before any UI appears.
    private val state = MutableStateFlow(Connection(
        theme = runCatching { prefs.getString("theme", null) }.getOrNull() ?: "system"))
    val connection = state.asStateFlow()
    private var authJob: Job? = null
    private var connectionJob: Job? = null
    private var initialSession: Session? = null
    private val destination = MutableStateFlow<String?>(null)
    val link = destination.asStateFlow()
    val reminderTap = MutableStateFlow<String?>(null)
    fun consumeLink() { destination.value = null }
    // Content from the Android share sheet, held until a signed-in clip form takes it.
    private val incoming = MutableStateFlow<SharedClip?>(null)
    val shared = incoming.asStateFlow()
    fun receiveShare(clip: SharedClip) { incoming.update { it?.merge(clip) ?: clip } }
    fun consumeShare(clip: SharedClip) { incoming.compareAndSet(clip, null) }
    private val networkObserver = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) { state.value.client?.networkAvailable(true) }
        override fun onLost(network: Network) {
            if (connectivity.activeNetwork == null) state.value.client?.networkAvailable(false)
        }
    }

    init {
        com.aoitalk.mobile.notifications.ChatJobs.screenStarted()
        connectivity.registerDefaultNetworkCallback(networkObserver)
        signIn()
        if (!BuildConfig.DEBUG) {
            checkUpdate(automatic = true)
            checkDownloadedUpdate()
        }
    }

    fun checkUpdate(automatic: Boolean = false) {
        if (state.value.checking) return
        state.update { it.copy(checking = true, updateMessage = null) }
        viewModelScope.launch {
            val update = runCatching { updater.available() }
            val message = when {
                automatic -> null
                update.isFailure -> "更新情報を取得できませんでした。"
                update.getOrNull() == null -> "最新版です。"
                else -> null
            }
            state.update { it.copy(checking = false, update = update.getOrNull(), updateMessage = message) }
        }
    }

    fun dismissUpdate() {
        state.value.readyUpdate?.let { prefs.edit().putString("updateReadyDismissed", it.version).apply() }
        state.update {
            it.copy(
                update = null, failedUpdate = null, readyUpdate = null,
                updateProgress = null, installBlocked = false,
            )
        }
    }

    /** Retry a failed download with the same saved receipt and current settings. */
    fun retryUpdateDownload(value: MobileUpdate) {
        if (state.value.checking || state.value.updateDownloading) return
        state.update { it.copy(update = value, failedUpdate = null, installBlocked = false) }
        downloadUpdate(value)
    }

    /** Stop the running download, drop the partial file and offer the update again. */
    fun cancelUpdateDownload() {
        updateWatchJob?.cancel()
        updateWatchJob = null
        state.update {
            it.copy(
                update = null, failedUpdate = null, readyUpdate = null, updateDownloading = false,
                updateProgress = null, installBlocked = false,
            )
        }
        viewModelScope.launch {
            runCatching { updater.cancel() }
            checkUpdate(automatic = true)
        }
    }

    /** A download finished while the app was away still offers installation. */
    private fun checkDownloadedUpdate() {
        viewModelScope.launch {
            val (update, download) = runCatching { updater.downloadState() }.getOrNull() ?: return@launch
            when (download) {
                UpdateDownloadState.Ready ->
                    if (prefs.getString("updateReadyDismissed", null) != update.version) {
                        state.update { it.copy(readyUpdate = update) }
                    }
                UpdateDownloadState.Running -> {
                    state.update {
                        it.copy(
                            updateDownloading = true,
                            updateProgress = runCatching { updater.progress() }.getOrNull(),
                        )
                    }
                    watchUpdateDownload(update)
                }
                else -> Unit
            }
        }
    }

    private var updateWatchJob: Job? = null

    /** Poll the recorded download twice a second so the screen shows real bytes
     * without depending on any system notification. The state survives leaving and
     * re-entering the screen because it is read back from DownloadManager. */
    private fun watchUpdateDownload(value: MobileUpdate) {
        if (updateWatchJob?.isActive == true) return
        updateWatchJob = viewModelScope.launch {
            val deadline = System.currentTimeMillis() + 30 * 60_000L
            var tick = 0
            while (System.currentTimeMillis() < deadline) {
                delay(500)
                tick++
                runCatching { updater.progress() }.getOrNull()?.let { progress ->
                    state.update { it.copy(updateDownloading = true, updateProgress = progress) }
                }
                if (tick % 4 != 0) continue
                val (update, download) = runCatching { updater.downloadState() }.getOrNull() ?: break
                if (update.version != value.version) break
                when (download) {
                    UpdateDownloadState.Ready -> {
                        state.update {
                            it.copy(updateDownloading = false, updateProgress = null, readyUpdate = update)
                        }
                        return@launch
                    }
                    UpdateDownloadState.Failed -> {
                        state.update {
                            it.copy(updateDownloading = false, updateProgress = null, failedUpdate = update)
                        }
                        return@launch
                    }
                    UpdateDownloadState.None -> {
                        state.update { it.copy(updateDownloading = false, updateProgress = null) }
                        return@launch
                    }
                    UpdateDownloadState.Running -> Unit
                }
            }
            state.update { it.copy(updateDownloading = false, updateProgress = null) }
        }
    }

    fun installReadyUpdate() {
        val value = state.value.readyUpdate ?: return
        state.update { it.copy(readyUpdate = null) }
        viewModelScope.launch {
            val intent = runCatching { updater.installer() }.getOrNull()
            if (intent == null) {
                state.update { it.copy(failedUpdate = value, installBlocked = true) }
            } else {
                runCatching {
                    getApplication<Application>().startActivity(
                        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                    )
                }.onFailure { state.update { it.copy(failedUpdate = value, installBlocked = true) } }
            }
        }
    }

    fun downloadUpdate(value: MobileUpdate) {
        if (value != state.value.update || state.value.checking || state.value.updateDownloading) return
        prefs.edit().remove("updateReadyDismissed").apply()
        state.update { it.copy(checking = true, update = null, updateProgress = null) }
        viewModelScope.launch {
            val failure = runCatching { updater.enqueue(value) }.isFailure
            state.update {
                it.copy(
                    checking = false,
                    failedUpdate = if (failure) value else null,
                    updateDownloading = !failure,
                    updateProgress = null,
                )
            }
            if (!failure) watchUpdateDownload(value)
        }
    }

    private fun addresses(): List<String> =
        store.load("app:servers")?.optJSONArray("origins")?.let { list ->
            List(list.length()) { list.getString(it) }
        } ?: emptyList()

    private fun pairedServers(servers: List<String>) = servers.filter { url ->
        store.load("power-login:" + sha256(url.toByteArray()))?.opt("serverFingerprint") == url
    }.toSet()

    private fun rememberServer(url: String) {
        val all = (listOf(url) + addresses()).distinct().take(20)
        store.store("app:servers", JSONObject().put("origins", JSONArray(all)))
    }

    private fun signIn(
        address: String? = null,
        user: String = "",
        password: String = "",
        source: CredentialSource = CredentialSource.Local,
        jwt: Boolean = true,
        change: Account? = null,
        resumeAccount: Boolean = false,
        switchIdentity: Boolean = false,
    ) {
        if (authJob?.isActive == true || state.value.client != null ||
            state.value.passwordTarget !== change) return
        state.update { it.copy(busy = true, message = null, resumeAccount = false, canRetryRestore = false) }
        authJob = viewModelScope.launch {
            var session: Session? = null
            var hasPrevious = false
            var restoringSaved = false
            var restoreGuestAlerts = false
            try {
                val client = withContext(Dispatchers.IO) {
                    val legacy = ExistingMobile(getApplication())
                    val previous = runCatching { legacy.address() }.getOrNull()
                    val saved = store.load(SERVER_TITLE)
                    val reauth = if (saved == null) store.load(REAUTH_PRINCIPAL)?.let { Account.from(it) } else null
                    val restoring = address == null && change == null
                    val previousGateway = if (restoring) runCatching { legacy.stageGateway(store, portal) } else null
                    val link = portal.status()
                    val migrating = restoring && saved == null && reauth == null && previous != null && !legacy.isAnonymous() &&
                        !BuildConfig.DEBUG && store.load(LEGACY_CHECKED) == null
                    hasPrevious = restoring && (saved != null || migrating || reauth != null)
                    if (!restoring || hasPrevious || link.waiting || link.reauthorize || state.value.requiresSignIn) {
                        restoreGuestAlerts = GuestReminders.suspendForLogin(store)
                    }
                    if (restoring && !hasPrevious && !link.waiting && !link.reauthorize && !link.revoking) {
                        restoreGuestAlerts = true
                    }
                    val returning = restoring && !resumeAccount && link.waiting
                    val returnAddress = if (returning) listOf(SERVICE) else emptyList()
                    val addresses = (returnAddress + listOfNotNull(reauth?.origin?.originName()) + addresses() + listOfNotNull(previous)).distinct()
                    val paired = pairedServers(addresses)
                    state.update { it.copy(servers = addresses, pairedServers = paired, portal = link) }
                    // A cold callback can arrive while the Activity is being created.
                    // Do not start a competing restoration or discard the saved principal.
                    if (returning) {
                        state.update { it.copy(resumeAccount = hasPrevious) }
                        return@withContext null
                    }
                    if (migrating && previous == SERVICE && previousGateway?.isFailure == true) {
                        throw GatewayError("以前の Gateway 連携を確認できません。もう一度認証してください。")
                    }
                    val transport = if (change != null) requireNotNull(initialSession) else {
                        val url = address ?: saved?.text("origin") ?: previous?.takeIf { migrating }
                            ?: return@withContext null
                        Session(getApplication(), store, portal, serverUrl(url), previousPrincipal = saved,
                            expectedPrincipal = if (switchIdentity) null else reauth ?: saved?.let { Account.from(it) })
                    }
                    session = transport
                    val actor = when {
                        change != null -> transport.changeInitialPassword(change, password)
                        migrating -> legacy.upgrade(transport)
                        restoring && saved != null -> {
                            restoringSaved = true
                            transport.restore(saved)
                        }
                        else -> transport.login(user.trim(), password, source, jwt)
                    }
                    rememberServer(actor.origin.originName())
                    lateinit var connection: AuthenticatedClient
                    connection = AuthenticatedClient(getApplication(), transport, actor, expired = {
                        recheckSavedSession(connection)
                    }) {
                        // One authorized 401 is not proof the saved login
                        // was revoked (expiry races, gateway/proxy or
                        // metadata changes). Re-enter the pinned restore
                        // path, which renews and re-confirms, instead of
                        // deleting the saved credential.
                        recheckSavedSession(connection)
                    }
                    if (!transport.verifiedOnline()) connection.networkAvailable(false)
                    connection.restoreSelection()
                    if (transport.verifiedOnline()) {
                        try {
                            legacy.stageAfterLogin(connection)
                        } catch (error: CancellationException) {
                            throw error
                        } catch (_: Exception) {
                            // An unreadable legacy database never replaces the authenticated identity.
                            // The original remains available to the explicit recovery view.
                        }
                    }
                    connection
                }
                if (client != null) {
                    val engine = client.sync
                    engine.recover()
                    initialSession = null
                    val owner = "${client.server}\n${client.userId}"
                    if (screenOwner != null && screenOwner != owner) resetScreens()
                    screenOwner = owner
                    saved["screens.owner"] = owner
                    state.update { it.copy(client = client, sync = engine, passwordTarget = null, message = null, showLogin = false, requiresSignIn = false) }
                    observeExpiry(client)
                }
            } catch (initial: InitialPasswordRequired) {
                initialSession = requireNotNull(session)
                state.update { it.copy(passwordTarget = initial.actor, message = null) }
            } catch (error: CancellationException) {
                session?.retire()
                throw error
            } catch (error: Exception) {
                if (change != null && error is RequestError && error.status in setOf(400, 422, 429)) {
                    state.update { it.copy(message = failureMessage(error)) }
                    return@launch
                }
                session?.retire()
                initialSession = null
                val message = when {
                    error is PasswordChangeUnconfirmed ->
                        "変更結果を確認できません。新しいパスワードでログインし直してください。"
                    error is RequestError && error.code == "directory_password" ->
                        "Active Directory でパスワードを変更してください。"
                    change != null && error is RequestError && error.status in setOf(401, 403) ->
                        "認証が無効です。ログインし直してください。"
                    error is OtherPrincipal -> "元のアカウントと一致しません。別のアカウントを使う場合は切り替えを選んでください。"
                    error is RequestError && error.status == 401 -> "認証先とログイン情報を確認してください。"
                    error is IllegalArgumentException -> "サーバー URL を確認してください。HTTP は自宅 LAN・Tailscale の IP アドレスと端末内で使えます。"
                    else -> failureMessage(error)
                }
                // Never delete the saved credential because one restore
                // attempt was rejected. A 401/403 can come from a stale
                // gateway token, a restarted server, or changed account
                // metadata; the credential stays so the next launch or a
                // manual retry can recover, and explicit logout/switch
                // remains the only path that forgets it.
                // Keep the failure category in the log (never the message
                // or any credential) so a recurrence is diagnosable from
                // logcat instead of guesswork.
                android.util.Log.w("AoiTalkRestore",
                    "restore failed category=" + failureCategory(error) +
                        " type=" + error.javaClass.simpleName +
                        (if (error is RequestError) " status=" + error.status else ""))
                state.update {
                    if (hasPrevious && error is GatewayError && !resumeAccount) {
                        it.copy(passwordTarget = null, message = message, resumeAccount = true,
                            canRetryRestore = restoringSaved,
                            servers = (listOf(SERVICE) + it.servers).distinct())
                    } else it.copy(passwordTarget = null, message = message,
                        canRetryRestore = restoringSaved && error.retryableRestore())
                }
            } finally {
                val status = currentGateway()
                state.update { it.copy(busy = false, portal = status, restoring = false,
                    requiresSignIn = it.client == null && (hasPrevious || it.requiresSignIn)) }
                val next = state.value
                if (restoreGuestAlerts && next.client == null && !next.requiresSignIn && next.passwordTarget == null &&
                    !next.resumeAccount && !status.waiting && !status.reauthorize && !status.revoking) {
                    withContext(Dispatchers.IO) { runCatching { GuestReminders.resumeGuest(store) } }
                }
            }
        }
    }

    fun retryRestore() {
        if (state.value.canRetryRestore && !state.value.busy) {
            state.update { it.copy(restoring = true) }
            signIn()
        }
    }

    fun openLogin() {
        if (state.value.client == null && !state.value.busy) state.update { it.copy(showLogin = true) }
    }

    fun closeLogin() {
        if (!state.value.busy && state.value.passwordTarget == null) state.update { it.copy(showLogin = false) }
    }

    fun login(address: String, user: String, password: String, source: CredentialSource, jwt: Boolean, switchIdentity: Boolean = false) {
        if (!state.value.busy) signIn(address, user, password, source, jwt, switchIdentity = switchIdentity)
    }

    fun changePassword(target: Account, password: String, repeat: String) {
        if (state.value.busy || target !== state.value.passwordTarget || initialSession == null) return
        val issue = passwordIssue(password, repeat)
        if (issue != null) {
            state.update { it.copy(message = issue) }
            return
        }
        signIn(password = password, change = target)
    }

    fun cancelPasswordChange() {
        if (state.value.busy) return
        initialSession?.retire()
        initialSession = null
        state.update { it.copy(passwordTarget = null, message = null) }
    }

    private var expiryJob: Job? = null
    private fun observeExpiry(client: AuthenticatedClient) {
        expiryJob?.cancel()
        expiryJob = viewModelScope.launch {
            while (state.value.client === client) {
                val remaining = client.remainingMillis()
                if (remaining <= 0L) {
                    recheckSavedSession(client)
                    return@launch
                }
                kotlinx.coroutines.delay(remaining)
            }
        }
    }

    private var background = false

    // Local expiry is not a revocation. Lock the workspace and re-enter the
    // pinned restore path without renewing indefinitely in the background.
    private fun recheckSavedSession(client: AuthenticatedClient) = viewModelScope.launch {
        authJob?.join()
        if (state.value.client !== client) return@launch
        detach(client)
        state.update { it.copy(restoring = true) }
        if (!background) signIn() else com.aoitalk.mobile.notifications.ChatJobs.screenClosed()
    }

    fun background() {
        background = true
    }

    fun resume() {
        if (!background || state.value.checkAccount) return
        background = false
        val active = state.value.client
        if (active == null) {
            if (state.value.restoring) {
                com.aoitalk.mobile.notifications.ChatJobs.screenStarted()
                signIn()
            }
            return
        }
        state.update { it.copy(checkAccount = true) }
        viewModelScope.launch {
            try {
                val reply = active.get("/api/v2/session").obj()
                val user = reply.optJSONObject("user")
                if (reply.opt("authenticated") != true || user == null || user.opt("id") != active.userId ||
                    user.opt("role") != active.role || user.optBoolean("password_reset_required") ||
                    user.optLong("session_version", -1) != active.account.sessionVersion) {
                    throw RequestError(401)
                }
            } catch (error: GatewayError) {
                if (state.value.client === active) manageGateway(active, failureMessage(error))
            } catch (_: java.io.IOException) {
                if (state.value.client === active) {
                    try {
                        active.requireOffline()
                        active.networkAvailable(false)
                    } catch (_: RequestError) {
                        recheckSavedSession(active)
                    }
                }
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                if (state.value.client === active) {
                    // Same rule as authorized 401s: recheck through the
                    // saved-session restore path, never delete the login.
                    recheckSavedSession(active)
                }
            } finally {
                state.update { it.copy(checkAccount = false) }
            }
        }
    }

    fun setTheme(value: String) {
        if (value !in setOf("system", "light", "dark")) return
        prefs.edit { putString("theme", value) }
        state.update { it.copy(theme = value) }
    }

    private fun detach(client: AuthenticatedClient) {
        reminderTap.value = null
        expiryJob?.cancel()
        expiryJob = null
        client.retire()
        state.update { it.copy(client = null, sync = null, busy = true, message = null, checkAccount = false) }
    }

    /** Renew the device authorization independently. Reopening the account runs
     * the normal server proof and principal checks against the saved session. */
    fun manageGateway(client: AuthenticatedClient, reason: String? = null) {
        if (state.value.client !== client || state.value.busy) return
        detach(client)
        connectionJob = viewModelScope.launch {
            val status = currentGateway()
            state.update { it.copy(busy = false, message = reason, resumeAccount = true, showLogin = true,
                servers = (listOf(SERVICE) + it.servers).distinct(), portal = status) }
        }
    }

    fun resumeAccount() {
        if (state.value.resumeAccount && !state.value.busy) signIn(resumeAccount = true)
    }

    fun switchAccount(reason: String? = null, logout: Boolean = false) {
        val client = state.value.client ?: return
        detach(client)
        resetScreens()
        screenOwner = null
        saved.remove<String>("screens.owner")
        viewModelScope.launch {
            var message = reason
            try {
                val removed = withContext(NonCancellable + Dispatchers.IO) {
                    if (!client.forgetSession(reconnect = reason != null)) return@withContext false
                    com.aoitalk.mobile.notifications.ChatJobs.forget(client)
                    com.aoitalk.mobile.notifications.DeviceReminders.cancel(getApplication(), store, client.scope)
                    if (logout || reason != null) {
                        store.store("power-login:" + sha256(client.server.toByteArray()), null)
                    }
                    true
                }
                if (removed && logout) client.logout()
                if (removed && reason == null) {
                    withContext(Dispatchers.IO) { runCatching { GuestReminders.resumeGuest(store) } }
                }
            } catch (_: Exception) {
                message = if (logout) "全端末のログアウトを確認できませんでした。" else "端末の保存状態を確認できませんでした。"
            } finally {
                val old = withContext(Dispatchers.IO) { addresses() }
                val paired = withContext(Dispatchers.IO) { pairedServers(old) }
                state.update { it.copy(busy = false, servers = old, pairedServers = paired, message = message,
                    showLogin = !logout && reason == null, requiresSignIn = reason != null) }
            }
        }
    }

    private suspend fun currentGateway(): GatewayStatus =
        withContext(Dispatchers.IO) { runCatching { portal.status() }.getOrDefault(GatewayStatus()) }

    fun refreshGatewayStatus() {
        if (state.value.busy || state.value.client != null) return
        viewModelScope.launch {
            val before = state.value
            val status = currentGateway()
            state.compareAndSet(before, before.copy(portal = status))
        }
    }

    private fun gateway(action: () -> Uri?, show: (Uri) -> Unit = {}) {
        if (state.value.client != null || state.value.passwordTarget != null) return
        val previous = connectionJob
        connectionJob = viewModelScope.launch {
            authJob?.join()
            previous?.join()
            if (state.value.client != null || state.value.passwordTarget != null || state.value.busy) return@launch
            state.update { it.copy(busy = true, message = null) }
            try {
                val link = withContext(Dispatchers.IO) { action() }
                if (link != null) show(link)
            } catch (error: Exception) {
                state.update { it.copy(message = failureMessage(error)) }
            } finally {
                val status = currentGateway()
                state.update { it.copy(busy = false, portal = status) }
            }
        }
    }

    fun lanPower(server: String, start: Boolean) {
        if (state.value.busy || state.value.client != null || server !in state.value.pairedServers) return
        state.update { it.copy(busy = true, message = null) }
        connectionJob = viewModelScope.launch {
            try {
                val result = withContext(Dispatchers.IO) {
                    val key = "power-login:" + sha256(server.toByteArray())
                    val pairing = store.load(key) ?: throw ProtocolError()
                    com.aoitalk.mobile.settings.signedPower(pairing, server, if (start) "start" else "status")
                }
                state.update { it.copy(message = when (result) {
                    "running" -> "PC の AoiTalk は稼働中です。"
                    "stopped" -> "PC の AoiTalk は停止中です。"
                    "starting" -> "PC の AoiTalk を起動中です。"
                    "stopping" -> "PC の AoiTalk を停止中です。"
                    else -> "状態を確認できませんでした。"
                }) }
            } catch (_: Exception) {
                state.update { it.copy(message = "自宅 LAN からの応答を確認できませんでした。") }
            } finally {
                state.update { it.copy(busy = false) }
            }
        }
    }

    fun power(start: Boolean) {
        if (state.value.busy || state.value.client != null) return
        state.update { it.copy(busy = true, message = null) }
        connectionJob = viewModelScope.launch {
            try {
                val result = withContext(Dispatchers.IO) {
                    if (start) portal.ready(force = true)
                    portal.runtimeStatus()
                }
                state.update { it.copy(message = when (result) {
                    "running" -> "PC の AoiTalk は稼働中です。"
                    "stopped" -> "PC の AoiTalk は停止中です。"
                    "starting" -> "PC の AoiTalk を起動中です。"
                    else -> "状態を確認できませんでした。"
                }) }
            } catch (e: Exception) {
                state.update { it.copy(message = failureMessage(e)) }
            } finally {
                val status = currentGateway()
                state.update { it.copy(busy = false, portal = status) }
            }
        }
    }

    fun authorize(show: (Uri) -> Unit) = gateway(portal::authorize, show)
    fun receive(callback: String) {
        if (callback.startsWith(CALLBACK + "#") && callback.length <= 4096) gateway({ portal.exchange(callback); null })
        else destination.value = deepRoute(callback)
    }
    fun resumeExchange() = gateway({ portal.exchange(); null })
    fun cancelBrowser() = gateway({ portal.cancelBrowser(); null })
    fun revoke() = gateway({ portal.revoke(); null })

    override fun onCleared() {
        initialSession?.retire()
        state.value.client?.retire()
        connectivity.unregisterNetworkCallback(networkObserver)
        com.aoitalk.mobile.notifications.ChatJobs.screenClosed()
        store.close()
    }
}

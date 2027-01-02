package com.aoitalk.mobile

import android.content.Context
import okhttp3.HttpUrl
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import org.json.JSONArray
import org.json.JSONObject
import org.json.JSONTokener
import java.io.IOException
import java.util.concurrent.atomic.AtomicLong

// A failed challenge may move only to a different reachable network endpoint.
// A TLS error, cancelled call, malformed response or rejection ends selection.
internal fun IOException.routeUnavailable(): Boolean {
    val causes = generateSequence<Throwable>(this) { it.cause }.take(12).toList()
    if (causes.any { it is javax.net.ssl.SSLException || it is java.security.cert.CertificateException })
        return false
    return this is java.net.UnknownHostException || this is java.net.ConnectException ||
        this is java.net.NoRouteToHostException || this is java.net.SocketTimeoutException
}

/**
 * A saved login is only unrecoverable when the server identity proof
 * actually mismatched or a different principal answered. Everything else
 * (gateway renewal failures, malformed replies while the server restarts,
 * rejected tickets) keeps the saved credential, so the restore retry must
 * stay available next to re-login instead of looking like a logout.
 */
internal fun Exception.retryableRestore() = this !is IdentityError && this !is OtherPrincipal

/**
 * A failed identity probe is not always a signature failure. When the
 * server is restarting (the usual companion of an app update) the probe
 * gets a gateway 502/503 or an empty/malformed body; collapsing that
 * into IdentityError showed "signature cannot be verified", offered no
 * retry, and forced a password re-login even though the saved login
 * was intact. Preserve transient failures so restore can retry or
 * open offline; only an actual proof mismatch is an IdentityError.
 */
internal fun identityProbeFailure(error: Exception): Exception = when {
    error is javax.net.ssl.SSLException -> IdentityError()
    error is IOException -> error
    error is GatewayError -> error
    error is RequestError && (error.status in 500..599 || error.status in setOf(401, 403, 408, 429)) -> error
    error is ProtocolError -> IOException("identity probe response unavailable", error)
    else -> IdentityError()
}

internal fun Exception.transientRestore() = this is IOException || this is ProtocolError ||
    (this is RequestError && (status in 500..599 || status in setOf(408, 429)))

internal const val RESTORE_RETRY_MILLIS = 120_000L
internal const val RESTORE_RETRY_INTERVAL_MILLIS = 5_000L
internal const val REAUTH_PRINCIPAL = "app:reauth-principal"
internal const val SERVER_TITLE = "app:principal"
internal fun HttpUrl.originName(): String = toString().removeSuffix("/")

internal fun HttpUrl.resource(path: String, query: Map<String, String> = emptyMap()): HttpUrl {
    require(path.startsWith("/api/") || path == "/ws")
    require(path.none { it == '?' || it == '#' || it == '\\' || it.isISOControl() })
    require(query.keys.none {
        it.lowercase() in setOf("token", "access_token", "refresh_token", "jwt", "authorization", "cookie")
    })
    val parts = path.drop(1).split('/')
    require(parts.all { it.isNotEmpty() && it != "." && it != ".." && !unsafePart.containsMatchIn(it) })
    val built = newBuilder().addEncodedPathSegments(path.drop(1)).apply {
        query.forEach { (key, value) -> addQueryParameter(key, value) }
    }.build()
    require(built.encodedPath.startsWith(encodedPath))
    return built
}

private val unsafePart = Regex("%(?:2e|2f|5c|00|0a|0d)", RegexOption.IGNORE_CASE)

internal fun Response.boundedText(max: Int): String {
    val source = body?.source() ?: return ""
    if (source.request(max.toLong() + 1)) throw ProtocolError()
    return source.readUtf8()
}

internal fun Response.jsonReply(): JsonReply {
    if (code == 401 && header("X-AZV-Gateway-Error").equals("invalid_token", true)) {
        throw GatewayError()
    }
    if (!isSuccessful) {
        val error = runCatching { JSONObject(boundedText(65536)) }.getOrNull()
        val kind = error?.optJSONObject("error")?.stringOrNull("code")
            ?: error?.optJSONObject("detail")?.stringOrNull("code") ?: error?.stringOrNull("code")
        // Keep a short server detail (e.g. "Unsupported tables: [...]") so a
        // protocol mismatch is diagnosable instead of a generic input error.
        val detail = (error?.stringOrNull("detail") ?: error?.optJSONObject("detail")?.stringOrNull("message")
            ?: error?.optJSONArray("detail")?.optJSONObject(0)?.stringOrNull("msg")
            ?: error?.optJSONObject("error")?.stringOrNull("message") ?: error?.stringOrNull("message"))
            ?.lineSequence()?.firstOrNull()?.take(160)
        throw RequestError(code, kind, detail)
    }
    val text = boundedText(16 * 1024 * 1024)
    if (text.isBlank() && (code == 204 || code == 205)) return JsonReply(JSONObject(), status = code)
    val data = try {
        val reader = JSONTokener(text)
        val value = reader.nextValue()
        if ((value !is JSONObject && value !is JSONArray && value != JSONObject.NULL) || reader.nextClean() != '\u0000') throw ProtocolError()
        value
    } catch (_: org.json.JSONException) {
        throw ProtocolError()
    }
    return JsonReply(data, status = code, sharedOwnerId = header("x-shared-character-owner-id"))
}

internal class Account(
    val origin: HttpUrl,
    val fingerprint: String,
    val userId: String,
    val username: String,
    val role: String,
    val sessionVersion: Long,
) {
    val scope = sha256((origin.originName() + "\u0000" + fingerprint + "\u0000" + userId).toByteArray())
    init {
        require(userId.isNotBlank() && username.isNotBlank())
        require(fingerprint.matches(Regex("[0-9a-f]{64}")))
    }
    fun json(): JSONObject = JSONObject()
        .put("origin", origin.originName()).put("fingerprint", fingerprint)
        .put("user", userId).put("username", username).put("role", role).put("version", sessionVersion)

    companion object {
        fun from(value: JSONObject) = Account(
            serverUrl(value.text("origin")), value.text("fingerprint"), value.text("user"),
            value.text("username"), value.text("role"), value.getLong("version"),
        )
    }
}

internal fun Account.homeSettingsKey(): String = "home-routes:" + sha256(
    (fingerprint + "\u0000" + userId).toByteArray()
)

internal class OtherPrincipal : Exception()
internal fun checkReauthentication(expected: Account?, candidate: Account) {
    if (expected != null && expected.scope != candidate.scope) throw OtherPrincipal()
}

internal class Ticket(
    private val token: String,
    private val expiresAt: Long,
    val bearer: Boolean,
    private val cookieName: String = "aoitalk_fastapi_session",
) {
    init {
        require(cookieName.matches(Regex("[A-Za-z0-9_.-]{1,100}")))
        require(token.isNotBlank() && token != "no-auth" && token.all { it.code in 33..126 && it != ';' })
    }

    fun attach(builder: Request.Builder): Request.Builder =
        if (bearer) builder.header("Authorization", "Bearer $token")
        else builder.header("Cookie", "$cookieName=$token")

    fun needsRefresh(now: Long = System.currentTimeMillis() / 1000) = expiresAt <= now + 20
    fun expired(now: Long = System.currentTimeMillis() / 1000) = expiresAt <= now
    fun requireOffline(now: Long = System.currentTimeMillis() / 1000) {
        if (needsRefresh(now)) throw RequestError(401)
    }
    fun remainingMillis() = ((expiresAt - System.currentTimeMillis() / 1000).coerceIn(0, 60) * 1000)
    fun json() = JSONObject().put("token", token).put("expires", expiresAt).put("bearer", bearer).put("cookieName", cookieName)

    companion object {
        fun from(data: JSONObject) = Ticket(data.text("token"), data.getLong("expires"), data.getBoolean("bearer"), data.text("cookieName"))
    }
}

/** One origin only. A verified gateway credential never substitutes for application authentication. */
internal class Session(
    context: Context,
    val store: MemoryStore,
    val portal: Portal,
    val base: HttpUrl,
    transport: OkHttpClient = secureClient(),
    previousPrincipal: JSONObject? = null,
    private val expectedPrincipal: Account? = null,
) {
    private val previous = ExistingMobile(context)
    private val pins = context.getSharedPreferences("workspace.servers", 0)
    private val networkContext = context.applicationContext
    private val credentials = CredentialFence(previousPrincipal)
    private var pendingPassword: Account? = null
    private val generation = AtomicLong()
    private data class Target(val epoch: Long, val ssid: String?)
    @Volatile private var endpoint = base
    @Volatile private var profile: NetworkRules? = null
    private var proofNetwork: Target? = null
    private fun network(): Target = Target(generation.get(),
        if (profile?.enabled == true) activeSsid(networkContext) else null)

    internal val http = transport.withLocalRoutes().newBuilder().addInterceptor { chain ->
        requireTransport()
        val target = chain.request().tag(Target::class.java)
        if (target != null && network() != target) throw IOException("connection changed")
        val response = chain.proceed(chain.request())
        if (response.code == 401) {
            try {
                portal.observeRejection(response)
            } catch (error: Exception) {
                response.close()
                throw IOException("gateway state unavailable", error)
            }
        }
        if (target != null && network() != target) {
            response.close()
            throw IOException("connection changed")
        }
        response
    }.build()

    /**
     * Cancelling calls / evicting the pool closes TLS sockets synchronously.
     * These entry points are reached from the main thread (network callback,
     * logout, expiry), where that write throws NetworkOnMainThreadException.
     */
    private fun closeOffMain(action: () -> Unit) {
        runCatching { http.dispatcher.executorService.execute { runCatching(action) } }
    }

    fun invalidateNetwork() {
        generation.incrementAndGet()
        closeOffMain { http.dispatcher.cancelAll() }
    }

    fun currentRoute() = when {
        proofTime == 0L || proofNetwork != network() -> "未確認"
        endpoint.originName() == DIRECT_AT -> "直結（$DIRECT_AT）"
        else -> endpoint.originName()
    }
    fun canRoute() = ticket?.bearer == true

    @Synchronized
    fun routing(): NetworkRules = if (canRoute()) bearerRoutes(requireNotNull(account)) else NetworkRules()

    private fun bearerRoutes(owner: Account): NetworkRules {
        profile?.let { return it }
        val local = store.load("wifi:" + owner.scope)
        if (!usesHomeRoutes(base)) {
            return NetworkRules.read(local, base).also { profile = it }
        }
        // Share just the network preferences across login origins. Credentials
        // and offline data remain bound to their original account.
        val personal = NetworkRules.read(local, base)
        val rules = if (personal.isHomePolicy()) {
            val shared = store.load(owner.homeSettingsKey())
            when {
                shared != null -> NetworkRules.read(shared, base)
                else -> {
                    if (local != null) store.store(owner.homeSettingsKey(), personal.json())
                    personal
                }
            }
        } else personal
        profile = rules
        return rules
    }

    @Synchronized
    fun configure(value: NetworkRules) {
        check(canRoute())
        requireLive()
        val owner = requireNotNull(account)
        val checked = value.validated()
        store.transaction {
            store.store("wifi:" + owner.scope, checked.json())
            if (usesHomeRoutes(base) && checked.isHomePolicy()) store.store(owner.homeSettingsKey(), checked.json())
        }
        profile = checked
        invalidateNetwork()
    }
    private var proofTime = 0L
    @Volatile private var held = false
    @Volatile private var ticket: Ticket? = null
    @Volatile internal var onExpired: (() -> Unit)? = null
    fun remainingMillis() = ticket?.remainingMillis() ?: 0L
    fun requireOffline() = requireNotNull(ticket).requireOffline()
    private var account: Account? = null

    fun requireLive() {
        if (!credentials.live) throw kotlinx.coroutines.CancellationException("session retired")
        if (ticket?.expired() == true) {
            val notify = onExpired ?: throw RequestError(401)
            notify()
            throw kotlinx.coroutines.CancellationException("session expired")
        }
    }

    fun requireTransport() {
        if (!credentials.live || ticket?.expired() == true) throw IOException("session retired")
    }

    fun hold(value: Boolean) {
        val current = requireNotNull(account)
        held = value
        store.store("hold:" + current.scope, if (value) JSONObject().put("held", true) else null)
        if (value) com.aoitalk.mobile.notifications.DeviceReminders.cancel(networkContext, store, current.scope)
    }

    fun retire() {
        credentials.retire()
        closeOffMain {
            http.dispatcher.cancelAll()
            http.connectionPool.evictAll()
        }
    }

    private fun raw(path: String, query: Map<String, String> = emptyMap(), origin: HttpUrl = endpoint,
                    network: Target? = proofNetwork): Request.Builder {
        val target = origin.resource(path, query)
        val request = Request.Builder().url(target).tag(Target::class.java, network)
            .header("X-AoiTalk-Client", "workspace").header("Accept", "application/json")
            .header("Cache-Control", "no-cache, no-store")
        if (origin.originName() == SERVICE) request.header(GATEWAY_HEADER, portal.authorization(target))
        return request
    }

    private fun verify(expected: String?, origin: HttpUrl = base, observed: Target = network()): String {
        requireLive()
        if (origin.originName() == SERVICE) portal.ready()
        val nonce = nonce()
        val challenge = raw("/api/mobile/server-identity/challenge",
            mapOf("nonce" to nonce, "target_namespace" to origin.originName()), origin, observed)
            .header("X-AoiTalk-SDK-Gateway", "identity-probe-v1")
        try {
            val response = http.newCall(challenge.build()).execute().use {
                val data = it.jsonReply().obj()
                if (origin.originName() == DIRECT_AT && it.header("X-AoiTalk-Ingress") != "direct")
                    throw IdentityError()
                data
            }
            val pin = pins.getString(origin.toString(), null)
            val fingerprint = verifyProof(response, nonce, origin.originName(), pin)
            if (expected != null && expected != fingerprint) throw IdentityError()
            val existing = previous.pin(origin.originName())
            if (existing != null && existing != fingerprint) throw IdentityError()
            requireLive()
            if (network() != observed) throw IOException("connection changed")
            persistPin(origin, fingerprint)
            endpoint = origin
            proofNetwork = observed
            proofTime = android.os.SystemClock.elapsedRealtime()
            return fingerprint
        } catch (error: Exception) {
            throw identityProbeFailure(error)
        }
    }

    @android.annotation.SuppressLint("UseKtx")
    private fun persistPin(origin: HttpUrl, pin: String) {
        if (pins.getString(origin.toString(), null) == pin) return
        check(pins.edit().putString(origin.toString(), pin).commit())
    }

    /** Only an unauthenticated, read-only identity probe may try another target.
     * No request body, app token or failed mutation participates in fallback. */
    private fun ensureRoute(actor: Account, primary: Boolean) {
        val policy = routing()
        selectRoute(actor, policy, canRoute() && !primary)
    }

    private fun selectRoute(actor: Account, policy: NetworkRules, allowAliases: Boolean) {
        val observed = network()
        val candidates = policy.choices(base, observed.ssid, allowAliases)
        if (proofNetwork == observed && endpoint in candidates && proofTime > 0 &&
            android.os.SystemClock.elapsedRealtime() - proofTime <= 30_000L) return
        for (target in candidates) {
            try {
                verify(actor.fingerprint, target, observed)
                return
            } catch (failure: IOException) {
                if (observed != network() || target == candidates.last() || !failure.routeUnavailable()) throw failure
            }
        }
        throw IOException("no route")
    }

    @Synchronized
    fun login(name: String, password: String, source: CredentialSource, mobile: Boolean): Account {
        // Direct accepts an existing mobile bearer only, never a password.
        if (base.host == DIRECT_HOST) throw GatewayError("ポータルでログインしてから直結を選択してください。")
        if (expectedPrincipal != null && expectedPrincipal.origin != base) throw IdentityError()
        val fingerprint = verify(expectedPrincipal?.fingerprint)
        requireLive()
        val request = raw(if (mobile) "/api/auth/login/mobile" else "/api/auth/login")
            .post(loginBody(name, password, source).toString().toRequestBody(jsonMedia))
        val actor = http.newCall(request.build()).execute().use { response ->
            val data = response.jsonReply().obj()
            if (data.opt(if (mobile) "success" else "authenticated") != true) throw RequestError(401)
            val user = if (mobile) data else data.getJSONObject("user")
            val owner = Account(base, fingerprint, user.text(if (mobile) "user_id" else "id"),
                user.stringOrNull("username") ?: name, user.stringOrNull("role") ?: "user",
                data.optLong("session_version", 1))
            checkReauthentication(expectedPrincipal, owner)
            ticket = authorizedTicket(base, mobile, data, response)
            if (user.optBoolean("password_reset_required") || user.optBoolean("is_password_reset_required")) {
                if (source != CredentialSource.Local || data.opt("auth_source") != source.wireValue) {
                    throw RequestError(403, "directory_password")
                }
                return@use owner to true
            }
            owner to false
        }
        if (actor.second) {
            // This credential may confirm identity and perform one initial change.
            // Keep account unset so request(), offline access and refresh are unavailable.
            confirmPasswordSubject(actor.first, identify(), pending = true)
            pendingPassword = actor.first
            throw InitialPasswordRequired(actor.first)
        }
        return finishLogin(confirm(actor.first))
    }

    private fun identify(): JSONObject {
        requireLive()
        val request = requireNotNull(ticket).attach(raw("/api/v2/session"))
        val status = http.newCall(request.build()).execute().use { it.jsonReply().obj() }
        requireLive()
        if (status.opt("authenticated") != true) throw RequestError(401)
        return status.optJSONObject("user") ?: throw RequestError(401)
    }

    @Synchronized
    fun changeInitialPassword(actor: Account, password: String): Account {
        if (pendingPassword !== actor || account != null || actor.origin != base) throw RequestError(401)
        if (passwordIssue(password, password) != null) throw RequestError(422)
        verify(actor.fingerprint)
        confirmPasswordSubject(actor, identify(), pending = true)
        val reset = requireNotNull(ticket)
        val change = reset.attach(raw("/api/auth/change-password")).post(
            JSONObject().put("new_password", password).toString().toRequestBody(jsonMedia),
        ).build()
        // Never repeat a mutation after a lost reply. Only re-enable the form
        // on a definitive validation or rate-limit rejection.
        pendingPassword = null
        val updated = try {
            http.newCall(change).execute().use { response ->
                if (response.code in setOf(400, 422, 429)) pendingPassword = actor
                val data = response.jsonReply().obj()
                val next = afterPasswordChange(actor, data)
                ticket = authorizedTicket(base, reset.bearer, data, response)
                next
            }
        } catch (error: RequestError) {
            if (error.status in 400..499) throw error
            throw PasswordChangeUnconfirmed()
        } catch (error: kotlinx.coroutines.CancellationException) {
            throw error
        } catch (_: Exception) {
            throw PasswordChangeUnconfirmed()
        }
        try {
            confirmPasswordSubject(updated, identify(), pending = false)
        } catch (error: kotlinx.coroutines.CancellationException) {
            throw error
        } catch (_: Exception) {
            throw PasswordChangeUnconfirmed()
        }
        return finishLogin(updated)
    }

    private fun finishLogin(confirmed: Account): Account {
        requireLive()
        account = confirmed
        hold(false)
        // A fresh login may no longer hold its previous Project or document permissions.
        store.invalidate(confirmed.scope)
        remember(confirmed)
        return confirmed
    }

    private fun confirm(actor: Account, upgrade: Boolean = false): Account {
        val user = identify()
        if (user.text("id") != actor.userId || user.optBoolean("password_reset_required")) throw RequestError(401)
        val role = user.text("role")
        val currentVersion = user.opt("session_version")
        if (upgrade && (role != actor.role || user.opt("username") != actor.username)) throw RequestError(401)
        if (user.opt("password_reset_required") != false || currentVersion !is Number ||
            currentVersion.toLong() != actor.sessionVersion) throw RequestError(401)
        if (role != actor.role) store.invalidate(actor.scope)
        return Account(actor.origin, actor.fingerprint, actor.userId, user.text("username"), role,
            actor.sessionVersion)
    }

    @Synchronized
    fun upgrade(expected: Account, routes: NetworkRules, load: () -> Pair<Account, Ticket>): Account {
        require(base == expected.origin)
        val pin = pins.getString(base.toString(), null)
        if (pin != null && pin != expected.fingerprint) throw IdentityError()
        // Only an authenticated predecessor with a pinned primary enters this
        // path. The chosen alias must prove that same key before reading its JWT.
        profile = routes
        selectRoute(expected, routes, allowAliases = true)
        requireLive()
        val (actor, credential) = load()
        require(actor.scope == expected.scope && actor.username == expected.username && actor.role == expected.role)
        if (!credential.bearer || credential.needsRefresh()) throw RequestError(401)
        ticket = credential
        val verified = confirm(actor, upgrade = true)
        account = verified
        persistPin(base, expected.fingerprint)
        remember(verified, routes)
        return verified
    }

    private fun remember(actor: Account, importedRules: NetworkRules? = null) {
        requireLive()
        check(pendingPassword == null && account?.scope == actor.scope)
        val saved = actor.json().put("credential", requireNotNull(ticket).json())
        store.transaction {
            val current = store.load(SERVER_TITLE)
            store.store(SERVER_TITLE, credentials.replacement(current, saved))
            store.store(REAUTH_PRINCIPAL, null)
            if (importedRules != null && store.load("wifi:" + actor.scope) == null) {
                store.store("wifi:" + actor.scope, importedRules.json())
            }
            store.store(LEGACY_CHECKED, JSONObject().put("completed", true))
        }
        credentials.committed()
    }

    /** Retire first. A late response cannot overwrite or remove another login. */
    fun forget(reconnect: Boolean = false): Boolean {
        check(!credentials.live)
        return store.transaction {
            val saved = store.load(SERVER_TITLE)
            if (!credentials.owns(saved)) return@transaction false
            // Never retain a ticket or a password after revocation.
            val prior = account ?: saved?.let { Account.from(it) } ?: expectedPrincipal
            if (reconnect && prior != null) store.store(REAUTH_PRINCIPAL, prior.json())
            else if (!reconnect) store.store(REAUTH_PRINCIPAL, null)
            store.store(SERVER_TITLE, null)
            store.store(LEGACY_CHECKED, JSONObject().put("completed", true))
            true
        }
    }

    /** Global revocation uses a fresh proof and the last ticket only. Never refresh or save it. */
    fun revokeRetired() {
        check(!credentials.live)
        val actor = requireNotNull(account)
        val retiring = requireNotNull(ticket)
        if (retiring.expired()) throw RequestError(401)
        val remote = Session(networkContext, store, portal, base)
        try {
            remote.account = actor
            remote.ticket = retiring
            remote.ensureRoute(actor, primary = false)
            val request = retiring.attach(remote.raw("/api/auth/logout"))
                .post(ByteArray(0).toRequestBody()).build()
            val response = remote.http.newCall(request).execute().use { it.jsonReply().obj() }
            check(response.opt("authenticated") == false && response.opt("global_revocation") == true)
        } finally {
            remote.retire()
        }
    }

    @Synchronized
    fun restore(saved: JSONObject): Account {
        val actor = Account.from(saved)
        require(actor.origin == base)
        if (pins.getString(base.toString(), null) != actor.fingerprint) throw IdentityError()
        val savedTicket = Ticket.from(saved.getJSONObject("credential"))
        account = actor
        held = store.load("hold:" + actor.scope)?.optBoolean("held") == true
        if (held) throw GatewayError("停止中です。ログインすると接続を再開します。")
        if (!savedTicket.bearer && savedTicket.needsRefresh()) throw RequestError(401)
        // An app update usually lands while the server is also restarting,
        // so the first restore can meet a gateway 502 or a refused
        // connection for a minute or two. That must never look like a
        // logout: with a still-valid ticket open offline immediately, and
        // with an expired ticket keep retrying the renewal for a bounded
        // window before surfacing a retryable failure. The saved login
        // itself is never deleted here.
        val deadline = System.currentTimeMillis() + RESTORE_RETRY_MILLIS
        while (true) {
            try {
                // An expired bearer is only presented for renewal, after the
                // selected endpoint proves the saved identity. Never install it as
                // a live ticket or use a provisional replacement for offline access.
                val routes = if (savedTicket.bearer) bearerRoutes(actor) else NetworkRules()
                selectRoute(actor, routes, allowAliases = savedTicket.bearer)
                ticket = if (savedTicket.needsRefresh()) renew(actor, savedTicket) else savedTicket
                val confirmed = confirm(actor)
                account = confirmed
                remember(confirmed)
                return confirmed
            } catch (e: Exception) {
                if (!e.transientRestore()) throw e
                if (!savedTicket.needsRefresh()) {
                    ticket = savedTicket
                    proofTime = 0
                    remember(actor)
                    return actor
                }
                if (System.currentTimeMillis() >= deadline) throw e
                ticket = null
                Thread.sleep(RESTORE_RETRY_INTERVAL_MILLIS)
            }
        }
    }

    fun verifiedOnline() = proofTime != 0L

    @Synchronized
    fun request(path: String, query: Map<String, String> = emptyMap()): Request.Builder {
        requireLive()
        val actor = requireNotNull(account)
        if (held) throw IOException("workspace suspended")
        var current = requireNotNull(ticket)
        ensureRoute(actor, path == "/api/admin/shutdown" || path == "/api/health")
        if (current.needsRefresh()) {
            current = renew(actor, current)
            ticket = current
            remember(actor)
        }
        requireLive()
        return current.attach(raw(path, query))
    }

    private fun renew(actor: Account, current: Ticket): Ticket {
        if (!current.bearer) throw RequestError(401)
        val request = current.attach(raw("/api/auth/refresh")).post(ByteArray(0).toRequestBody())
        val data = http.newCall(request.build()).execute().use { it.jsonReply().obj() }
        requireLive()
        val token = try { data.text("access_token") } catch (_: Exception) { throw ProtocolError() }
        val claims = token.split('.').getOrNull(1) ?: throw ProtocolError()
        val body = try {
            JSONObject(String(java.util.Base64.getUrlDecoder().decode(claims), Charsets.UTF_8))
        } catch (_: Exception) { throw ProtocolError() }
        if (body.text("user_id") != actor.userId || body.optLong("session_version", -1) != actor.sessionVersion ||
            body.optBoolean("is_password_reset_required") || body.opt("password_reset_required") != false ||
            body.opt("role") != actor.role || body.opt("type") != "access") throw RequestError(401)
        return Ticket(token, body.getLong("exp"), true).also {
            if (it.needsRefresh()) throw RequestError(401)
        }
    }
}

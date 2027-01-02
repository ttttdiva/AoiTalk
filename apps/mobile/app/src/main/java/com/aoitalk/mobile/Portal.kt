package com.aoitalk.mobile

import android.net.Uri
import androidx.core.net.toUri
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.io.IOException
import java.net.URI
import java.net.URLDecoder
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.Base64
import java.util.UUID
import java.util.concurrent.TimeUnit

internal const val PORTAL_HOST = "az-vnetspace.com"
internal const val PORTAL = "https://$PORTAL_HOST"
internal const val SERVICE = "$PORTAL/at"
internal const val CALLBACK = "$PORTAL/.gateway/mobile/callback/aoitalk"
internal const val GATEWAY_HEADER = "X-AZV-Gateway-Authorization"
internal const val CLIENT_ID = "aoitalk-android"
internal const val PENDING_TTL = 600L
internal val gatewayIdentifier = Regex("[A-Za-z0-9_-]{8,128}")
private const val CALL_TIMEOUT = 30L
private const val RECEIPT_TTL = 300L

/** A used token can revoke its whole family after the issuer forgets the receipt.
 * Leave enough of the five-minute replay window for the bounded request. */
internal fun JSONObject.canReplayAt(now: Long): Boolean {
    val started = optLong("requestAt")
    return started > 0 && now >= started && now - started < RECEIPT_TTL - CALL_TIMEOUT
}

private fun JSONObject.needsRenewal(time: Long) = !has("access") || getLong("expires") <= time + 30

private fun JSONObject.exchangeExpired(time: Long) =
    getLong("deadline") <= time || (has("code") && !canReplayAt(time))

internal enum class GatewayStep { None, Browser, Exchange, Expired }

internal data class GatewayStatus(
    val connected: Boolean = false,
    val step: GatewayStep = GatewayStep.None,
    val revoking: Boolean = false,
    val reauthorize: Boolean = false,
) {
    val waiting get() = step == GatewayStep.Browser || step == GatewayStep.Exchange
    val label get() = when {
        step == GatewayStep.Browser -> "ブラウザで認証中"
        step == GatewayStep.Exchange -> "認証の再試行待ち"
        step == GatewayStep.Expired -> "認証の時間切れ"
        connected -> "連携済み"
        revoking -> "連携解除待ち"
        reauthorize -> "再認証が必要です"
        else -> "未接続"
    }
}

class GatewayError(message: String = "Gateway の認証が必要です。") : Exception(message)

internal fun nonce(size: Int = 24): String = base64(ByteArray(size).also { SecureRandom().nextBytes(it) })
private fun base64(bytes: ByteArray): String = Base64.getUrlEncoder().withoutPadding().encodeToString(bytes)

internal fun gatewayChallenge(verifier: String): String =
    base64(MessageDigest.getInstance("SHA-256").digest(verifier.toByteArray()))

/** A null code is a verified cancellation, never a malformed callback. */
internal fun callbackCode(callback: String, state: String): String? {
    require(callback.length <= 4096)
    val uri = URI(callback)
    require(uri.rawQuery == null && callback.substringBefore('#') == CALLBACK)
    val parameters = requireNotNull(uri.rawFragment).split('&').map {
        require('=' in it)
        URLDecoder.decode(it.substringBefore('='), "UTF-8") to URLDecoder.decode(it.substringAfter('=', ""), "UTF-8")
    }
    val fields = parameters.toMap()
    require(parameters.size == 3 && fields.size == 3)
    require(fields["state"] == state && state.isNotBlank())
    require(fields.getValue("iss") in setOf(PORTAL, "$PORTAL/"))
    if (fields["error"] == "access_denied") return null
    return fields.getValue("code").also { require(gatewayIdentifier.matches(it)) }
}

internal fun verifyGrant(grant: JSONObject, now: Long): JSONObject {
    require(grant.text("token_type").equals("Bearer", true))
    require(grant.text("service_id") == "at" && grant.text("device_id").isNotBlank())
    require(grant.text("api_base_url") in setOf(SERVICE, "$SERVICE/"))
    listOf("access_token", "refresh_token").forEach { key ->
        require(grant.text(key).let { token -> token.isNotEmpty() && token.all { it.code in 33..126 } })
    }
    val expires = grant.getLong("expires_in")
    require(expires in 1..86400)
    val refresh = grant.getLong("refresh_expires_at")
    val end = grant.getLong("grant_expires_at")
    require(refresh > now && refresh <= end && end <= now + 366L * 86400)
    return JSONObject().put("access", grant.text("access_token"))
        .put("refresh", grant.text("refresh_token"))
        .put("expires", now + expires).put("renewBy", refresh).put("ends", end)
}

internal fun secureClient(): OkHttpClient = OkHttpClient.Builder()
    .followRedirects(false).followSslRedirects(false).retryOnConnectionFailure(false)
    .callTimeout(CALL_TIMEOUT, TimeUnit.SECONDS).connectTimeout(10, TimeUnit.SECONDS)
    .readTimeout(CALL_TIMEOUT, TimeUnit.SECONDS).writeTimeout(CALL_TIMEOUT, TimeUnit.SECONDS).build()

internal val jsonMedia = "application/json; charset=utf-8".toMediaType()

/**
 * Gateway and AoiTalk are distinct issuers. No app credential is sent on these requests.
 * State is serialized across refresh, exchange and revocation, with stable replay IDs.
 */
internal class Portal(
    private val store: MemoryStore,
    private val client: OkHttpClient = secureClient(),
    private val now: () -> Long = { System.currentTimeMillis() / 1000 },
) {
    private val prefix = "portal:" + sha256(("$PORTAL/\u0000$SERVICE\u0000at\u0000$CLIENT_ID").toByteArray())
    private val active = "$prefix:grant"
    private val pending = "$prefix:exchange"
    private val revoking = "$prefix:revoke"
    private val previousRevoke = "$prefix:previous-revoke"
    private val imported = "$prefix:imported"
    private var readyUntil = 0L

    private fun recordOwnership() = store.store(imported, JSONObject().put("version", 1))

    @Synchronized
    fun importVerifiedGrant(restoreSession: Boolean, read: () -> String?) {
        if (store.load(imported) != null) return
        val serialized = read()
        if (serialized == null) {
            recordOwnership()
            return
        }
        val currentRevoke = store.load(revoking)
        val current = store.load(active)
        val restore = restoreSession && current == null && currentRevoke == null && store.load(pending) == null
        val records = try {
            previousGateway(JSONObject(serialized), now(), restore)
        } catch (_: Exception) {
            throw GatewayError("旧版の Gateway 連携を確認できません。もう一度認証してください。")
        }
        store.transaction {
            if (restore) {
                store.store(active, records.grant)
                store.store(pending, records.exchange)
            }
            records.revocation?.let { previous ->
                val retired = previous.text("refresh_token")
                if (current?.text("refresh") == retired) store.store(active, null)
                if (currentRevoke?.text("refresh_token") != retired) {
                    store.store(if (currentRevoke == null) revoking else previousRevoke, previous)
                }
            }
            recordOwnership()
        }
    }

    @Synchronized
    fun authorize(): Uri {
        if (status().step == GatewayStep.Exchange) throw GatewayError("認証の再試行を選んでください。")
        val verifier = nonce(48)
        val state = nonce()
        val challenge = gatewayChallenge(verifier)
        store.transaction {
            recordOwnership()
            store.store(pending, JSONObject().put("state", state).put("verifier", verifier)
                .put("deadline", now() + PENDING_TTL).put("request", UUID.randomUUID().toString()))
        }
        return "$SERVICE/.gateway/mobile/authorize".toUri().buildUpon()
            .appendQueryParameter("client_id", CLIENT_ID).appendQueryParameter("redirect_uri", CALLBACK)
            .appendQueryParameter("state", state).appendQueryParameter("code_challenge", challenge)
            .appendQueryParameter("code_challenge_method", "S256").appendQueryParameter("device_name", "AoiTalk mobile")
            .build()
    }

    @Synchronized
    fun exchange(callback: String? = null) {
        val record = store.load(pending) ?: throw GatewayError("認証要求が見つかりません。")
        if (record.exchangeExpired(now())) {
            throw GatewayError("Gateway の認証時間を過ぎました。やり直してください。")
        }
        if (callback != null) {
            val code = try {
                callbackCode(callback, record.text("state"))
            } catch (_: Exception) {
                throw GatewayError("認証元を確認できません。開始したブラウザから戻ってください。")
            }
            require(!record.has("code") || record.text("code") == code)
            if (code == null) {
                cancelBrowser()
                throw GatewayError("Gateway 認証をキャンセルしました。")
            }
            if (!record.has("code")) store.store(pending, record.put("code", code).put("requestAt", now()))
        }
        if (!record.has("code")) throw GatewayError("ブラウザでの認証が完了していません。")
        val body = JSONObject().put("client_id", CLIENT_ID).put("grant_type", "authorization_code")
            .put("redirect_uri", CALLBACK).put("code", record.text("code"))
            .put("code_verifier", record.text("verifier")).put("request_id", record.text("request"))
        val grant = issue(body, pending)
        store.transaction {
            store.store(active, grant)
            store.store(pending, null)
            recordOwnership()
        }
        readyUntil = 0
    }

    @Synchronized
    fun cancelBrowser() {
        if (store.load(pending)?.has("code") != false) return
        store.transaction {
            store.store(pending, null)
            recordOwnership()
        }
    }

    @Synchronized
    fun revoke() {
        val receipt = if (store.load(previousRevoke) != null) previousRevoke else revoking
        val existing = store.load(receipt)
        val record = existing ?: store.load(active)?.let {
            JSONObject().put("client_id", CLIENT_ID).put("refresh_token", it.text("refresh"))
                .put("request_id", UUID.randomUUID().toString())
        }
        if (existing == null) {
            store.transaction {
                store.store(pending, null)
                store.store(revoking, record)
                store.store(active, null)
                recordOwnership()
            }
            readyUntil = 0L
        }
        if (record == null) return
        val request = Request.Builder().url("$PORTAL/.gateway/mobile/revoke")
            .post(record.toString().toRequestBody(jsonMedia)).build()
        client.newCall(request).execute().use { response ->
            if (!response.isSuccessful || JSONObject(response.boundedText(65536)).opt("revoked") != true) {
                throw GatewayError("連携解除を完了できません。再試行してください。")
            }
        }
        store.transaction {
            store.store(receipt, null)
            recordOwnership()
        }
    }

    @Synchronized
    fun status(): GatewayStatus {
        val time = now()
        val request = store.load(pending)
        val step = when {
            request == null -> GatewayStep.None
            request.exchangeExpired(time) -> GatewayStep.Expired
            request.has("code") -> GatewayStep.Exchange
            else -> GatewayStep.Browser
        }
        val grant = store.load(active)
        // A rejected access token is still connected while its refresh
        // grant can renew it. Even when a previous renewal result is
        // unknown and its replay window has passed, authorization() makes
        // one recovery attempt before asking for browser reauthorization,
        // so only an expired refresh grant needs reauthorization here.
        val valid = grant != null && grant.getLong("renewBy") > time
        return GatewayStatus(
            connected = valid, reauthorize = grant != null && !valid,
            step = step, revoking = store.load(revoking) != null || store.load(previousRevoke) != null,
        )
    }

    private fun okhttp3.Response.rejectedGrant(): Boolean =
        code == 400 && runCatching { JSONObject(boundedText(65536)).opt("error") == "invalid_grant" }
            .getOrDefault(false)

    private fun issue(body: JSONObject, attempted: String): JSONObject {
        val request = Request.Builder().url("$PORTAL/.gateway/mobile/token")
            .post(body.toString().toRequestBody(jsonMedia)).build()
        client.newCall(request).execute().use { response ->
            if (response.rejectedGrant()) {
                // The server rejected this operation. Do not destroy an unrelated
                // grant, retry a consumed token or reimport the original on boot.
                store.transaction {
                    store.store(attempted, null)
                    recordOwnership()
                }
                readyUntil = 0
                throw GatewayError("Gateway 認証が無効です。もう一度認証してください。")
            }
            if (!response.isSuccessful) {
                // A 5xx/408/429 from the gateway (restarting, overloaded)
                // says nothing about the grant itself. Collapsing it into
                // GatewayError made a transient failure look like a logout
                // with no retry; keep it transient so restore can retry
                // the same request inside its replay window.
                if (response.code in 500..599 || response.code in setOf(408, 429)) {
                    throw IOException("gateway token endpoint unavailable: HTTP " + response.code)
                }
                throw GatewayError("Gateway 認証を更新できませんでした。")
            }
            return verifyGrant(JSONObject(response.boundedText(65536)), now())
        }
    }

    private fun accepts(target: HttpUrl): Boolean =
        target.isHttps && target.host == PORTAL_HOST && target.port == 443 &&
            target.encodedPath.startsWith("/at/") && target.username.isEmpty() && target.password.isEmpty()

    /** Returns true when the rejected access token was retired, so the
     * caller can renew from the refresh grant and try again. */
    @Synchronized
    fun observeRejection(response: okhttp3.Response): Boolean {
        if (response.code != 401 || !accepts(response.request.url) ||
            !response.header("X-AZV-Gateway-Error").equals("invalid_token", true)) return false
        val grant = store.load(active) ?: return false
        val token = grant.stringOrNull("access") ?: return false
        if (response.request.header(GATEWAY_HEADER) != "Bearer $token") return false
        // A delayed response for an older access token must not retire its replacement.
        grant.remove("access")
        store.store(active, grant.put("rejected", true))
        readyUntil = 0
        return true
    }

    @Synchronized
    fun authorization(target: HttpUrl): String {
        require(accepts(target))
        var grant = store.load(active) ?: throw GatewayError()
        if (grant.getLong("renewBy") <= now()) throw GatewayError()
        // invalid_token retired only the access token. Renew with the
        // stored refresh grant before asking for browser reauthorization;
        // issue() still retires the grant on a definitive invalid_grant.
        if (grant.optBoolean("rejected") || grant.needsRenewal(now())) {
            if (!grant.has("request") || !grant.canReplayAt(now())) {
                // No attempt yet, or the previous attempt's result is
                // unknown and its replay receipt has expired (the app was
                // updated/killed mid-renewal, or the reply was lost and
                // the user came back later). Refusing here turned that
                // into a permanent logout. Make one recovery attempt with
                // a fresh request id: if the refresh token was never
                // consumed it renews normally; if it was consumed, the
                // issuer answers invalid_grant and only this device's
                // grant is retired, which is the same reauthorization the
                // refusal demanded. The attempt cannot leave the user
                // worse off than refusing.
                grant.put("request", UUID.randomUUID().toString()).put("requestAt", now())
                store.store(active, grant)
            }
            grant = issue(JSONObject().put("grant_type", "refresh_token").put("client_id", CLIENT_ID)
                .put("refresh_token", grant.text("refresh")).put("request_id", grant.text("request")), active)
            store.store(active, grant)
        }
        return "Bearer " + grant.text("access")
    }

    @Synchronized
    fun runtimeStatus(): String {
        val endpoint = "$SERVICE/.gateway/mobile/runtime".toHttpUrl()
        val request = Request.Builder().url(endpoint).header(GATEWAY_HEADER, authorization(endpoint)).build()
        client.newCall(request).execute().use {
            observeRejection(it)
            if (it.code == 401) throw GatewayError()
            val data = JSONObject(it.boundedText(16 * 1024))
            require(data.text("service") == "at")
            return when (it.code to data.text("state")) {
                200 to "ready" -> if (data.opt("ready") == true) "running" else throw ProtocolError()
                202 to "starting" -> "starting"
                200 to "stopped" -> "stopped"
                503 to "failed" -> "failed"
                else -> throw ProtocolError()
            }
        }
    }

    @Synchronized
    fun ready(force: Boolean = false) {
        if (!force && readyUntil > now()) return
        val endpoint = "$SERVICE/.gateway/mobile/runtime".toHttpUrl()
        val deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(180)
        var activate = true
        var renewals = 0
        while (System.nanoTime() < deadline) {
            val request = Request.Builder().url(endpoint).header(GATEWAY_HEADER, authorization(endpoint))
            if (activate) request.post(ByteArray(0).toRequestBody())
            var rejected = false
            client.newCall(request.build()).execute().use {
                rejected = observeRejection(it)
                if (it.code == 401 && !rejected) throw GatewayError()
                if (it.code != 401 && !it.isSuccessful) throw IOException("Gateway service unavailable")
                if (it.code != 401 && !activate) {
                    val body = try {
                        JSONObject(it.boundedText(16 * 1024)).also { parsed ->
                            require(parsed.text("service") == "at")
                        }
                    } catch (_: Exception) {
                        throw IOException("Gateway service response unavailable")
                    }
                    when (body.optString("state")) {
                        "ready" -> {
                            if (it.code != 200 || body.opt("ready") != true) {
                                throw IOException("Gateway service unavailable")
                            }
                            readyUntil = now() + 5
                            return
                        }
                        "starting", "stopped" -> {
                            if (body.opt("ready") != false) throw IOException("Gateway service unavailable")
                        }
                        else -> throw IOException("Gateway service unavailable")
                    }
                }
            }
            if (rejected) {
                // The access token was retired; authorization() renews it
                // from the refresh grant on the next pass. Giving up here
                // showed a logout for a token that could simply renew.
                if (++renewals > 3) throw GatewayError()
                activate = true
                continue
            }
            if (!activate) Thread.sleep(500)
            activate = false
        }
        throw IOException("Gateway service timeout")
    }
}

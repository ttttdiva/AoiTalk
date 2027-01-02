package com.aoitalk.mobile

import android.net.Uri
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.StateFlow
import okhttp3.HttpUrl.Companion.toHttpUrl
import org.json.JSONArray
import org.json.JSONObject

/** One authenticated user at one verified origin. Never share this object between logins. */
interface MobileClient {
    val scope: String
    val userId: String
    val username: String
    val role: String
    val server: String
    val online: StateFlow<Boolean>
    val permissionRevision: StateFlow<Long>
    val events: Flow<JSONObject>
    val projectId: StateFlow<String?>
    val spaceId: StateFlow<String?>
    val dotsPending: StateFlow<Boolean>
    fun setDotsPending(pending: Boolean)
    fun sessionEvents(sessionId: String): Flow<JSONObject>
    fun sendEvent(sessionId: String, payload: JSONObject): Boolean
    suspend fun selectProject(id: String?, spaceId: String?)
    suspend fun localTasks(): List<JSONObject>
    suspend fun localRows(table: String, limit: Int = 500): List<JSONObject>
    suspend fun queueEdit(table: String, action: String, entityId: String, patch: JSONObject, baseUpdatedAt: String?): String
    suspend fun flushEdits()
    suspend fun readSecret(name: String): String?
    suspend fun writeSecret(name: String, value: String?)
    suspend fun readLocal(key: String): JSONObject?
    suspend fun writeLocal(key: String, value: JSONObject?)
    suspend fun cachedGet(path: String, query: Map<String, String> = emptyMap()): JsonReply? = null
    suspend fun get(path: String, query: Map<String, String> = emptyMap(), cache: Boolean = false): JsonReply
    suspend fun send(
        method: String,
        path: String,
        body: JSONObject? = null,
        query: Map<String, String> = emptyMap(),
        expectedUpdatedAt: String? = null,
        idempotencyKey: String? = null,
    ): JsonReply
    suspend fun upload(
        path: String,
        uri: Uri,
        field: String,
        fields: Map<String, String> = emptyMap(),
        query: Map<String, String> = emptyMap(),
    ): JsonReply
    fun mediaGeneration(): String
    fun sealMedia(slot: String, bytes: ByteArray): ByteArray
    fun openMedia(slot: String, bytes: ByteArray): ByteArray
    suspend fun clearHttpCache()
    suspend fun postMediaBytes(path: String, body: JSONObject, maxBytes: Int): ByteArray
    suspend fun streamMedia(path: String, query: Map<String, String> = emptyMap(), consume: (java.io.InputStream) -> Unit)
    suspend fun mediaBytes(path: String, maxBytes: Int, query: Map<String, String> = emptyMap()): ByteArray
    suspend fun download(path: String, uri: Uri, query: Map<String, String> = emptyMap())
}

class JsonReply(val value: Any, val offline: Boolean = false, val status: Int = 200,
                val sharedOwnerId: String? = null) {
    fun obj(): JSONObject = value as? JSONObject ?: throw ProtocolError()
    fun array(): JSONArray = value as? JSONArray ?: throw ProtocolError()
}

class ProtocolError : Exception("サーバーの応答形式を確認できません。")

/**
 * Gateway / restart failures are transient: the request may never have reached
 * the app server, so cached data stays valid and no red error is warranted.
 * A 502 from the gateway while the backend restarts must not look like the
 * completed work failed, nor wipe the conversation list.
 */
internal fun isTransient(error: Throwable): Boolean = error is java.io.IOException ||
    (error is RequestError && error.status in setOf(408, 429, 502, 503, 504))

fun segment(value: String): String {
    require(value.isNotBlank() && value != "." && value != "..")
    require(value.none { it == '/' || it == '\\' || it.isISOControl() })
    return "https://localhost/".toHttpUrl().newBuilder().addPathSegment(value).build().encodedPath.drop(1)
}

internal fun JSONArray.objects(): List<JSONObject> = List(length(), ::getJSONObject)
internal fun JSONObject.stringOrNull(key: String): String? = (opt(key) as? String)?.takeIf { it.isNotBlank() }
internal val JSONObject.modelDisabled get() = !isNull("disabled_by")
internal const val MODEL_DISABLED = "無効になっています"
internal fun String.modelLabel(disabled: Boolean) = if (disabled) "$this　$MODEL_DISABLED" else this

private fun isTimeout(error: Throwable): Boolean = error is java.net.SocketTimeoutException ||
    (error is java.io.InterruptedIOException && error.message?.contains("timeout", ignoreCase = true) == true)

private val internalError = Regex("""[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)\b|Traceback \(|encrypted field authentication failed""")

internal fun safeNotice(text: String) =
    if (internalError.containsMatchIn(text)) "処理を続けられませんでした。もう一度お試しください。" else text

fun failureMessage(error: Throwable): String = when {
    error is UnsupportedPersonalFacts -> "このサーバーでは基本情報を開けません。サーバーの更新後に再試行してください。"
    error is IdentityError -> "接続先の署名を確認できません。サーバー設定を確認してください。"
    error is GatewayError -> error.message ?: "Gateway 認証を確認してください。"
    error is RequestError -> error.detail?.let(::safeNotice) ?: when (error.status) {
        400, 422 -> "入力内容を確認してください。"
        401 -> "ログインし直してください。"
        403 -> "この操作は許可されていません。"
        404 -> "対象が見つかりません。"
        408, 429, 502, 503, 504 -> "サーバーに接続できません。起動中かもしれません。しばらくして再接続してください。"
        409, 412 -> "別の更新があります。再取得して変更内容を確認してください。"
        else -> "サーバーで処理できませんでした（HTTP " + error.status + "）。"
    }
    error is ProtocolError -> "サーバーの応答形式を確認できません。"
    isTimeout(error) -> "サーバーの応答がタイムアウトしました。時間をおいて再試行してください。"
    error is java.io.IOException -> "通信できません。接続を確認して再試行してください。"
    else -> "処理を完了できませんでした。"
}

internal fun failureCategory(error: Throwable): String = when {
    error is IdentityError -> "identity_error"
    error is GatewayError -> "gateway_auth"
    error is RequestError -> when {
        error.status == 401 -> "auth_401"
        error.status == 403 -> "auth_403"
        error.status >= 500 -> "server_5xx"
        else -> "http_${error.status}"
    }
    error is ProtocolError -> "protocol_error"
    isTimeout(error) -> "timeout"
    error is java.net.UnknownHostException ||
        error is java.net.ConnectException ||
        error is java.net.NoRouteToHostException ||
        error is javax.net.ssl.SSLException -> "unreachable"
    error is java.io.IOException -> if (error.message?.contains("connection changed", ignoreCase = true) == true) {
        "network_changed"
    } else {
        "io_error"
    }
    else -> "unknown"
}

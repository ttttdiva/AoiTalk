package com.aoitalk.mobile

import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrl
import org.bouncycastle.math.ec.rfc8032.Ed25519
import org.json.JSONObject
import java.io.IOException
import java.security.MessageDigest
import java.util.Base64

enum class CredentialSource(val wireValue: String, val label: String) {
    Local("local", "ローカル"),
    Directory("active_directory", "Active Directory"),
}

internal fun loginBody(username: String, password: String, source: CredentialSource): JSONObject =
    JSONObject().put("username", username).put("password", password)
        .put("credential_source", source.wireValue)

data class Entry(
    val id: String, val title: String, val body: String, val status: String,
    val updated: String, val source: String, val version: Int?,
) {
    fun json(): JSONObject = JSONObject().put("id", id).put("title", title).put("body", body)
        .put("status", status).put("updated_at", updated).put("source", source)
        .put("version", version ?: JSONObject.NULL)
}

data class Page(val items: List<Entry>, val more: Boolean)

internal fun JSONObject.text(key: String): String = get(key) as? String ?: error("invalid field")
internal fun JSONObject.positive(key: String): Int = (get(key) as Int).also { require(it > 0) }

internal fun parsePage(json: JSONObject): Page {
    val rows = json.getJSONArray("items")
    val entries = List(rows.length()) {
        val row = rows.getJSONObject(it)
        Entry(
            row.text("id").also { id -> require(id.isNotBlank()) },
            row.text("title"), row.text("body"), row.text("status"),
            row.text("updated_at"), row.text("source"),
            if (row.isNull("version")) null else row.positive("version"),
        )
    }
    require(entries.distinctBy { it.id }.size == entries.size)
    return Page(entries, json.get("has_more") as Boolean)
}

internal fun serverUrl(raw: String): HttpUrl {
    val uri = java.net.URI(raw.trim())
    require(uri.rawUserInfo == null && uri.rawPath in setOf("", "/", "/at", "/at/"))
    val url = raw.trim().toHttpUrl()
    require(url.isHttps || url.host == "127.0.0.1" || privateRoute(url.host) != null)
    require(url.username.isEmpty() && url.password.isEmpty())
    require(url.query == null && url.fragment == null)
    require(url.encodedPath in setOf("/", "/at", "/at/"))
    require(raw.trim().substringAfter("://").none { it == '\\' || it == '@' || it.isISOControl() })
    if (url.host.trimEnd('.') == DIRECT_HOST) {
        require(url.host == DIRECT_HOST && url.isHttps && url.port == 443 && url.encodedPath != "/")
    }
    if (url.host == PORTAL_HOST) require(url.isHttps && url.port == 443 && url.encodedPath != "/")
    return if (url.encodedPath == "/at") url.newBuilder().addPathSegment("").build() else url
}

internal fun sha256(value: ByteArray): String =
    MessageDigest.getInstance("SHA-256").digest(value).joinToString("") { "%02x".format(it) }

internal fun verifyProof(json: JSONObject, nonce: String, origin: String, pin: String?): String {
    require(json.get("protocol_version") == 2 && json.text("algorithm") == "Ed25519")
    require(nonce == json.text("nonce") && origin == json.text("target_namespace"))
    val key = Base64.getUrlDecoder().decode(json.text("public_key"))
    val signature = Base64.getUrlDecoder().decode(json.text("signature"))
    require(key.size == 32 && signature.size == 64)
    val server = sha256(key)
    require(server == json.text("server_id") && (pin == null || pin == server))
    val message = "AoiTalk-Mobile-Server-Identity/v2\u0000$server\u0000$nonce\u0000$origin".toByteArray()
    require(Ed25519.verify(signature, 0, key, 0, message, 0, message.size))
    return server
}

class RequestError(val status: Int, val code: String? = null, val detail: String? = null) :
    Exception("HTTP " + status)
class IdentityError : Exception()

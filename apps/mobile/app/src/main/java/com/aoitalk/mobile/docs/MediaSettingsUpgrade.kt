package com.aoitalk.mobile.docs

import android.content.Context
import com.aoitalk.mobile.legacyPreferences
import com.aoitalk.mobile.openLegacyDatabase
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.sha256
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

private const val PREVIOUS = "media-cache-settings-v1"

internal fun previousPolicyKey(server: String, user: String): String {
    require(server.isNotBlank() && user.isNotBlank())
    // Match JSON.stringify([server, userId]); Android's JSONStringer additionally
    // escapes slashes. No credentials or raw URL are used as storage keys.
    val payload = JSONArray(listOf(server, user)).toString().replace("\\/", "/")
    return "$PREVIOUS-scope-" + sha256(payload.toByteArray())
}

internal fun previousPolicy(limit: JSONObject?, actor: JSONObject?): CachePolicy {
    val toggles = CachePolicy.decode(actor)
    return CachePolicy(gib = CachePolicy.decode(limit).gib, photos = toggles.photos, videos = toggles.videos,
        awaitingConsent = toggles.photos || toggles.videos)
}

/** ExistingMobile calls this only after signed-package continuity, server-key
 * pinning and account identity have all been verified online. No cache bytes,
 * legacy cursors or previous grants are eligible to cross this boundary. */
internal suspend fun importMediaSettings(context: Context, client: MobileClient) = withContext(Dispatchers.IO) {
    if (client.readLocal(SETTINGS) != null) return@withContext
    val source = context.legacyPreferences()
    if (!source.isFile) return@withContext
    try {
        val policy = source.openLegacyDatabase().use { db ->
            if (!db.isReadOnly) return@withContext
            fun read(key: String): JSONObject? = db.rawQuery(
                "SELECT value FROM catalystLocalStorage WHERE key=? AND length(value)<=4096",
                arrayOf(key),
            ).use {
                if (it.moveToFirst()) runCatching { JSONObject(it.getString(0)) }.getOrNull() else null
            }
            val limit = read(PREVIOUS)
            val actor = read(previousPolicyKey(client.server, client.userId))
            if (limit == null && actor == null) return@withContext
            previousPolicy(limit, actor)
        }
        if (client.readLocal(SETTINGS) == null) client.writeLocal(SETTINGS, policy.encode())
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (_: android.database.SQLException) {
        // An older app may not have created AsyncStorage. Never initialize it.
    }
}

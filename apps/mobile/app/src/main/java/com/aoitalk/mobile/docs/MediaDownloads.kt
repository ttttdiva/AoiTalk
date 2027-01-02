package com.aoitalk.mobile.docs

import com.aoitalk.mobile.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.IOException

internal const val MEDIA = "$DOCS/album-media"
internal const val PAGE_SIZE = "50"
internal const val INTERVAL = 60L * 60 * 1000
internal val capacityChoices = listOf(2, 5, 10, 20, 0)
internal const val SETTINGS = "docs.media.settings.v1"
private const val CHECKPOINT = "docs.media.auto.v1"
private const val CONNECTION = "docs.media.connection"
private val scanLock = Mutex()
private val policyLock = Mutex()
internal val mediaChanges = MutableStateFlow(0L)
internal val scanStatus = MutableStateFlow<ScanStatus?>(null)

internal data class CachePolicy(
    val gib: Int = 5, val photos: Boolean = false, val videos: Boolean = false,
    val metered: Boolean = false, val awaitingConsent: Boolean = false,
) {
    init { require(gib in capacityChoices) }
    val maximum get() = if (gib == 0) Long.MAX_VALUE else gib * GIB
    val enabled get() = (photos || videos) && !awaitingConsent
    fun encode(): JSONObject = JSONObject().put("limitGb", gib).put("autoPhotos", photos)
        .put("autoVideos", videos).put("metered", metered).put("awaitingConsent", awaitingConsent)
    fun accepts(mime: String) =
        (photos && mime.startsWith("image/")) || (videos && mime.startsWith("video/"))
    companion object {
        fun decode(data: JSONObject?): CachePolicy {
            val limit = data?.opt("limitGb") as? Int
            return CachePolicy(limit?.takeIf { it in capacityChoices } ?: 5, data?.opt("autoPhotos") == true,
                data?.opt("autoVideos") == true, data?.opt("metered") == true, data?.opt("awaitingConsent") == true)
        }
    }
}

internal suspend fun MobileClient.cachePolicy() = CachePolicy.decode(readLocal(SETTINGS))

internal suspend fun MobileClient.setPolicy(policy: CachePolicy, resetScan: Boolean) = policyLock.withLock {
    if (resetScan) writeLocal(CHECKPOINT, null)
    writeLocal(SETTINGS, policy.encode())
    mediaChanges.value++
}

internal data class ScanStatus(
    val scope: String, val automatic: Boolean, val total: Int = 0, val completed: Int = 0,
    val failed: Int = 0, val bytes: Long = 0, val hits: Int = 0,
)

internal fun scanDue(started: Long, now: Long) = started <= 0 || now < started || now - started >= INTERVAL

internal suspend fun MobileClient.newConnection() {
    writeLocal(CONNECTION, JSONObject().put("id", newId()))
}

private suspend fun MobileClient.epoch(): String = readLocal(CONNECTION)?.text("id") ?: "initial"

/** A cached list from another connection must not revive an association
 * silently omitted by a new ACL-filtered page. The epoch is separate from
 * login and policy generations; it expires metadata, not authorized bytes. */
internal suspend fun MobileClient.mediaPage(
    path: String, params: Map<String, String>, onlineOnly: Boolean = false, listKey: String = "items",
): JsonReply = withContext(Dispatchers.IO) {
    val generation = mediaGeneration()
    val startedEpoch = epoch()
    val key = "media.page." + sha256((path + JSONObject(params.toSortedMap()).toString()).toByteArray())
    val result = try {
        get(path, params, cache = true)
    } catch (failure: RequestError) {
        if (failure.status in setOf(401, 403, 404)) newConnection()
        throw failure
    }
    if (mediaGeneration() != generation || epoch() != startedEpoch) throw GrantChanged()
    val rows = result.obj().getJSONArray(listKey).objects()
    val digest = sha256(rows.joinToString("\n") {
        listOf(it.str("node_id"), it.str("id"), it.str("asset_id"),
            it.optJSONObject("cover")?.str("id").orEmpty()).joinToString(":")
    }.toByteArray())
    if (result.offline) {
        val permission = readLocal(key)
        if (onlineOnly || permission?.str("generation") != generation ||
            permission.str("epoch") != startedEpoch || permission.str("digest") != digest) throw GrantChanged()
    } else {
        writeLocal(key, JSONObject().put("generation", generation).put("epoch", startedEpoch).put("digest", digest))
    }
    result
}

private fun checkpoint(generation: String, now: Long, cursor: String?): JSONObject =
    JSONObject().put("generation", generation).put("started", now).put("cursor", cursor)

internal class MeteredNetwork : Exception("従量課金回線のため取得を中止しました。")
internal fun mediaFailure(error: Throwable) = when (error) {
    is GrantChanged, is CapacityError, is MeteredNetwork -> error.message ?: failureMessage(error)
    is IOException -> "保存できません。接続と端末の空き容量を確認してください。"
    else -> failureMessage(error)
}

/**
 * One foreground scan at a time. A manual request walks the ordered page
 * cursor; automatic work consumes at most one page per hour. Only completed
 * pages with no errors advance the stored automatic cursor.
 */
internal suspend fun MobileClient.downloadLibrary(
    vault: MediaVault, policy: CachePolicy, automatic: Boolean, checkNetwork: () -> Unit,
): ScanStatus? = withContext(Dispatchers.IO) {
    if (!scanLock.tryLock()) throw CapacityError("別のメディア取得が進行中です。")
    try {
        val generation = mediaGeneration()
        val startedEpoch = epoch()
        val now = System.currentTimeMillis()
        val change = mediaChanges.value
        val previous = readLocal(CHECKPOINT)?.takeIf { it.str("generation") == generation }
        var cursor = if (automatic) previous?.stringOrNull("cursor") else null
        if (automatic) {
            if (!policy.enabled || !scanDue(previous?.optLong("started") ?: 0, now)) return@withContext null
            checkNetwork()
            policyLock.withLock {
                if (policy != cachePolicy()) return@withContext null
                writeLocal(CHECKPOINT, checkpoint(generation, now, cursor))
            }
        }
        val seen = mutableSetOf<String>()
        cursor?.let(seen::add)
        var progress = ScanStatus(scope, automatic)
        scanStatus.value = progress
        fun check() {
            if (mediaGeneration() != generation || mediaChanges.value != change) throw GrantChanged()
            checkNetwork()
        }
        do {
            currentCoroutineContext().ensureActive()
            check()
            if (epoch() != startedEpoch) throw GrantChanged()
            val query = buildMap {
                put("limit", PAGE_SIZE)
                cursor?.let { put("cursor", it) }
            }
            val response = try {
                mediaPage(MEDIA, query, onlineOnly = true)
            } catch (failure: RequestError) {
                if (automatic && failure.status in setOf(400, 422)) {
                    policyLock.withLock {
                        if (mediaChanges.value == change) writeLocal(CHECKPOINT, checkpoint(generation, now, null))
                    }
                }
                throw failure
            }
            val page = response.obj()
            for (item in page.list("items")) {
                if (!policy.accepts(item.str("mime_type"))) continue
                currentCoroutineContext().ensureActive()
                check()
                progress = progress.copy(total = progress.total + 1)
                scanStatus.value = progress
                try {
                    val bytes = vault.fetch(albumOriginal(item), generation, policy.maximum, ::check)
                    progress = progress.copy(completed = progress.completed + 1,
                        bytes = progress.bytes + bytes, hits = progress.hits + if (bytes == 0L) 1 else 0)
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (failure: RequestError) {
                    if (failure.status in setOf(401, 403, 404)) {
                        newConnection()
                        throw failure
                    }
                    if (failure.status == 429) throw failure
                    progress = progress.copy(failed = progress.failed + 1)
                } catch (failure: Exception) {
                    if (failure is GrantChanged || failure is MeteredNetwork || failure is IOException) throw failure
                    progress = progress.copy(failed = progress.failed + 1)
                }
                scanStatus.value = progress
            }
            cursor = page.stringOrNull("next_cursor")
            if (cursor != null && (!seen.add(cursor) || seen.size >= 10_000)) throw ProtocolError()
        } while (cursor != null && !automatic)
        if (automatic && progress.failed == 0) policyLock.withLock {
            check()
            writeLocal(CHECKPOINT, checkpoint(generation, now, cursor))
        }
        progress
    } finally {
        scanStatus.value = null
        scanLock.unlock()
    }
}

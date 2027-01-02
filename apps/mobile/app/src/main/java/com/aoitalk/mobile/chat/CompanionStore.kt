package com.aoitalk.mobile.chat

import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.RequestError
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONObject
import org.json.JSONArray

internal const val HOME_ID = "hime.home"
private const val SETTINGS_PATH = "/api/users/me/settings"
private const val CACHE = "companion.home.v1"

internal val activities = linkedMapOf("write" to "書きもの", "read" to "読書", "music" to "音楽", "draw" to "お絵描き", "rest" to "休憩")
internal val scenes = linkedMapOf("home" to "自宅", "sea" to "海辺", "night" to "夜景", "plain" to "背景なし")
internal val gifts = linkedMapOf("none" to "片づける", "tea" to "お茶", "flower" to "梅の花", "plush" to "ぬいぐるみ")
internal val lights = linkedMapOf("auto" to "時刻に合わせる", "day" to "昼", "evening" to "夕方", "night" to "夜")
internal val weathers = linkedMapOf("auto" to "自動", "clear" to "晴れ", "rain" to "雨", "snow" to "雪")

/** The 3D page that has a room, and what it can be asked for there. */
internal const val ROOM_PAGE = "front3d113"
internal val roomLives = linkedMapOf("home" to "会話", "window" to "窓辺に座る", "desk" to "机に向かう", "bed" to "ベッドに腰かける", "roam" to "気ままに過ごす")
internal val roomViews = linkedMapOf("full" to "全身", "knee" to "膝上", "upper" to "上半身", "face" to "顔", "room" to "部屋全体")

/** The 113 background follows the tab. Keep the independent 2D room selection intact. */
internal fun roomLook(home: CompanionHome, life: Boolean): String = JSONObject()
    .put("scene", if (life) "home" else "plain")
    .put("light", home.state.optString("light", "auto"))
    .put("weather", home.state.optString("weather", "auto")).toString()

/** Preserve fields (including furniture positions) owned by other clients. */
internal data class CompanionHome(
    val state: JSONObject = JSONObject(),
    val revision: Long = 0,
    val dirty: Boolean = false,
    val base: JSONObject = state,
) {
    val activity get() = state.optJSONObject("life")?.optString("activity")?.takeIf { it in activities } ?: "write"
    fun edit(key: String, value: Any): CompanionHome = copy(
        state = JSONObject(state.toString()).put(key, value), dirty = true,
    )
    fun local(): JSONObject = JSONObject().put("state", state).put("revision", revision)
        .put("dirty", dirty).put("base", base)
    fun patch(owner: String) = JSONObject().put("expected_companion_owner", owner)
        .put("expected_companion_revision", revision)
        .put("companion_rooms", JSONObject().put(HOME_ID, JSONObject().put("state", state)))
    companion object {
        fun parse(value: JSONObject, local: Boolean = false): CompanionHome {
            val revision = value.optLong("revision", -1)
            if (revision < 0 || (!local && revision == 0L)) throw ProtocolError()
            val state = value.optJSONObject("state") ?: throw ProtocolError()
            val base = if (local) value.optJSONObject("base") ?: state else state
            return CompanionHome(state, revision, local && value.optBoolean("dirty"), base)
        }

        fun remote(root: JSONObject, userId: String): CompanionHome? {
            if (root.optString("companion_owner") != userId || userId.isBlank()) return null
            val settings = root.optJSONObject("settings") ?: throw ProtocolError()
            if (!settings.has("companion_rooms")) return CompanionHome()
            val rooms = settings.optJSONObject("companion_rooms") ?: throw ProtocolError()
            if (!rooms.has(HOME_ID)) return CompanionHome()
            return parse(rooms.optJSONObject(HOME_ID) ?: throw ProtocolError())
        }
    }
}

// Reapply changes to independent fields. A remote deletion always beats a cached copy.
internal fun CompanionHome.reconcile(remote: CompanionHome): CompanionHome? {
    val merged = JSONObject(remote.state.toString())
    for (key in listOf("gift", "light", "weather", "scene")) {
        if (state.has(key) && state.opt(key) != base.opt(key) && base.opt(key) == remote.state.opt(key)) {
            merged.put(key, state.opt(key))
        }
    }
    fun works(snapshot: JSONObject): Map<String, JSONObject> {
        val list = snapshot.optJSONObject("life")?.optJSONArray("works") ?: return emptyMap()
        return (0 until list.length()).mapNotNull(list::optJSONObject).associateBy { it.optString("id") }
    }
    val old = works(base)
    val local = works(state)
    val others = works(remote.state)
    val union = others.filterKeys { it !in old || it in local } +
        local.filterKeys { it !in old && it !in others }
    if (union.size > 128) return null
    val original = base.optJSONObject("life")?.optString("activity", "write") ?: "write"
    val mine = activity != original && remote.activity == original
    val selected = (if (mine) state else merged).optJSONObject("life") ?: state.optJSONObject("life")
    if (selected != null) {
        val list = union.values.sortedByDescending { it.optLong("createdAt") }
        merged.put("life", JSONObject(selected.toString()).put("works", JSONArray(list)))
    }
    return remote.copy(state = merged, dirty = merged.toString() != remote.state.toString())
}

internal data class HomeResult(
    val home: CompanionHome,
    val status: String? = null,
    val conflict: CompanionHome? = null,
)

internal class CompanionStore(private val client: MobileClient) {
    private val lock = Mutex()
    private var supported = false
    private var home = CompanionHome()
    private var conflict: CompanionHome? = null

    suspend fun open(): HomeResult = lock.withLock {
        home = client.readLocal(CACHE)?.let { CompanionHome.parse(it, true) } ?: CompanionHome()
        synchronize()
    }

    // Passive preview and short interruptions only move the local clock. Synchronize
    // when an activity completes, or on an explicit change, not on every touch.
    suspend fun tick(now: Long, paused: Boolean, poll: Boolean = false): HomeResult = lock.withLock {
        val advanced = home.advance(now, paused)
        val changed = home.activity != advanced.activity ||
            (home.state.optJSONObject("life")?.optJSONArray("works")?.length() ?: 0) !=
            advanced.state.getJSONObject("life").getJSONArray("works").length()
        val next = advanced.copy(dirty = home.dirty || changed)
        client.writeLocal(CACHE, next.local())
        home = next
        when {
            conflict != null -> HomeResult(home, conflict = conflict)
            changed || poll -> synchronize()
            !client.online.value -> HomeResult(home, "オフライン・端末に保存")
            home.dirty -> HomeResult(home, "端末に保存・未同期")
            !supported -> HomeResult(home, "端末のみ")
            else -> HomeResult(home)
        }
    }

    suspend fun update(edit: (CompanionHome) -> CompanionHome): HomeResult = lock.withLock {
        val next = edit(home)
        client.writeLocal(CACHE, next.local())
        home = next
        if (conflict != null) return@withLock HomeResult(home, conflict = conflict)
        synchronize()
    }

    suspend fun refresh(useServer: Boolean = false): HomeResult = lock.withLock {
        supported = false
        synchronize(useServer)
    }

    private suspend fun synchronize(useServer: Boolean = false, retry: Boolean = true): HomeResult {
        if (!client.online.value) return HomeResult(home, "オフライン・端末に保存")
        try {
            if (!supported || !home.dirty) {
                val remote = CompanionHome.remote(client.get(SETTINGS_PATH).obj(), client.userId)
                    ?: return HomeResult(home, "端末のみ・サーバー未対応")
                if (remote.revision < home.revision) throw ProtocolError()
                if (home.dirty && home.revision != remote.revision && !useServer) {
                    val merged = home.reconcile(remote)
                    if (merged == null) {
                        conflict = remote
                        return HomeResult(home, conflict = remote)
                    }
                    accept(merged)
                }
                supported = true
                conflict = null
                if (useServer || !home.dirty && remote.revision != home.revision) return accept(remote)
                if (!home.dirty) return HomeResult(home)
            }
            val saved = CompanionHome.remote(
                client.send("PATCH", SETTINGS_PATH, home.patch(client.userId)).obj(), client.userId,
            ) ?: throw ProtocolError()
            if (saved.revision != home.revision + 1) throw ProtocolError()
            return accept(saved)
        } catch (e: Exception) {
            if (e is CancellationException) throw e
            supported = false
            if (e is RequestError && e.status == 409 && retry) return synchronize(retry = false)
            return HomeResult(home, "同期に失敗しました")
        }
    }

    private suspend fun accept(next: CompanionHome): HomeResult {
        client.writeLocal(CACHE, next.local())
        home = next
        return HomeResult(home)
    }
}

package com.aoitalk.mobile

import org.json.JSONObject
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.IOException

data class Screen(
    val signedIn: Boolean = false,
    val busy: Boolean = false,
    val search: String = "",
    val page: Page? = null,
    val detail: Entry? = null,
    val draft: String? = null,
    val offline: Boolean = false,
    val pending: Correction? = null,
    val message: String? = null,
    val creating: Boolean = false,
)

internal fun Screen.selecting(entry: Entry?): Screen =
    copy(detail = entry, draft = null, message = message.takeIf { offline }, creating = false)

internal fun Screen.canSubmit(): Boolean = signedIn && !busy &&
    detail?.version != null && !draft.isNullOrBlank() && draft.trim() != detail.body &&
    pending == null

internal fun Screen.afterLoad(query: String, page: Page?, offline: Boolean,
                               edit: Correction?, savedId: String? = null): Screen = Screen(
    signedIn = true, search = query, page = page, offline = offline,
    pending = edit,
    detail = page?.items?.find { it.id == savedId },
    message = when {
        savedId != null && page == null -> "保存しました。一覧を再取得してください。"
        savedId != null -> "訂正を保存しました。"
        offline && page == null -> "接続できません。利用できる端末データがありません。"
        offline -> "オフラインです。端末に保存した範囲を表示しています。"
        else -> null
    },
)

internal class WorkspaceModel(private val client: AuthenticatedClient) : ViewModel() {
    private val store = client.store
    private val mutable = MutableStateFlow(Screen(signedIn = true))
    val screen = mutable.asStateFlow()

    private fun submit(loading: Screen, work: suspend () -> Screen) {
        if (mutable.value.busy) return
        mutable.value = loading.copy(busy = true, message = null)
        viewModelScope.launch {
            mutable.value = try {
                withContext(Dispatchers.IO) { work() }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                loading.copy(message = failureMessage(e))
            }
        }
    }
    fun load(query: String = "") {
        val active = client
        val start = Screen(signedIn = true, search = query.trim())
        submit(start) { fetch(active, start) }
    }

    internal suspend fun personalFactChanged(retiredId: String?) {
        if (retiredId != null) withContext(Dispatchers.IO) { store.retireCachedFact(client.scope, retiredId) }
        val now = mutable.value
        if (now.busy || now.draft != null) return
        val retained = now.detail?.takeUnless { it.id == retiredId }
        mutable.value = now.copy(page = null, detail = retained, message = null)
    }

    private suspend fun fetch(active: AuthenticatedClient, start: Screen, savedId: String? = null): Screen {
        val pending = store.pending(active.scope)
        val page = try {
            parsePage(active.get("/api/v2/workspace/memories",
                mapOf("q" to start.search, "limit" to "50")).obj())
        } catch (e: IOException) {
            return start.afterLoad(start.search, store.cached(active.scope, start.search),
                true, pending, savedId)
        }
        if (start.search.isEmpty()) store.cache(active.scope, page)
        return start.afterLoad(start.search, page, false, pending, savedId)
    }

    fun select(entry: Entry?) {
        val now = mutable.value
        if (!now.busy) mutable.value = now.selecting(entry)
    }

    fun draft(text: String?) {
        val now = mutable.value
        if (!now.busy) mutable.value = now.copy(draft = text)
    }

    fun create() {
        val now = mutable.value
        if (now.busy || now.pending != null) return
        val id = java.util.UUID.randomUUID().toString()
        mutable.value = now.copy(detail = Entry(id, "個人の記憶を追加", "", "", "", "", 1),
            draft = "", creating = true, message = null)
    }

    fun forget() {
        val now = mutable.value
        val entry = now.detail ?: return
        val version = entry.version ?: return
        if (now.creating || now.offline || now.pending != null) return
        submit(now) {
            val result = client.send("DELETE", "/api/memories/" + segment(entry.id),
                query = mapOf("version" to version.toString())).obj()
            check(result.optBoolean("success"))
            store.clear(client.scope)
            fetch(client, Screen(signedIn = true)).copy(message = "記憶を忘却しました。")
        }
    }

    fun save() {
        val now = mutable.value
        if (!now.canSubmit()) return
        val record = requireNotNull(now.detail)
        val edit = Correction(record.id, requireNotNull(record.version), requireNotNull(now.draft).trim(), false,
            if (now.creating) "create" else "correct")
        val active = client
        submit(now) {
            check(store.pending(active.scope) == null)
            if (now.offline) {
                store.stage(active.scope, edit)
                now.copy(detail = null, draft = null, creating = false, pending = edit, message = "入力内容を端末に保管しました。")
            } else send(active, now, edit)
        }
    }

    suspend fun resumePending() {
        val edit = withContext(Dispatchers.IO) { store.pending(client.scope) } ?: return
        val now = mutable.value
        if (edit.attempted || now.busy || now.draft != null) return
        submit(now) {
            check(store.pending(client.scope) == edit)
            send(client, now, edit)
        }
    }

    fun sendPending() {
        val now = mutable.value
        val edit = now.pending ?: return
        val active = client
        if (now.offline || edit.attempted) return
        submit(now) {
            check(store.pending(active.scope) == edit)
            send(active, now, edit)
        }
    }

    private suspend fun send(active: AuthenticatedClient, now: Screen, edit: Correction): Screen {
        // Persist before sending. Interrupted requests require reconciliation, never blind replay.
        val attempted = edit.copy(attempted = true)
        store.stage(active.scope, attempted)
        val savedId = try {
            if (edit.action == "create") {
                val receipt = active.send("POST", "/api/memories", JSONObject().put("scope", "user")
                    .put("memory_type", "fact").put("status", "active").put("content", edit.content)
                    .put("idempotency_key", edit.id)).obj()
                val created = receipt.getJSONObject("memory")
                check(receipt.optBoolean("success") && created.opt("status") == "active" &&
                    created.opt("user_id") == active.userId && created.opt("scope_type") == "user")
                created.text("id")
            } else {
                val receipt = active.send("PATCH", "/api/v2/workspace/memories/" + segment(edit.id),
                    JSONObject().put("version", edit.version).put("content", edit.content)).obj()
                receipt.positive("version")
                receipt.text("id")
            }
        } catch (e: Exception) {
            if (e is RequestError && e.status in setOf(401, 403)) throw e
            val reason = when ((e as? RequestError)?.status) {
                404, 409, 412 -> "別の更新と競合しました。再取得して訂正案と比較してください。"
                400, 422 -> "訂正は反映されませんでした。記憶の内容と履歴を確認してください。"
                else -> "保存を確認できませんでした。再取得し、反映済みか確認してください。"
            }
            return now.copy(detail = null, draft = null, creating = false, pending = attempted, message = reason)
        }
        store.clear(active.scope)
        return try {
            fetch(active, Screen(signedIn = true), savedId).let { result ->
                if (edit.action == "create") result.copy(message = "記憶を保存しました。") else result
            }
        } catch (e: Exception) {
            if (e is RequestError && e.status in setOf(401, 403)) throw e
            Screen(signedIn = true, message = "保存しました。一覧を再取得してください。")
        }
    }

    fun discardPending() {
        val now = mutable.value
        val active = client
        if (now.pending == null) return
        submit(now) {
            check(store.pending(active.scope) == now.pending)
            store.discard(active.scope)
            now.copy(pending = null, message = "端末の訂正案を削除しました。")
        }
    }
}

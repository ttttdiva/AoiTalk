package com.aoitalk.mobile.chat

import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.projectSpaceLabel
import com.aoitalk.mobile.spaceNames
import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.RequestError
import com.aoitalk.mobile.isTransient
import com.aoitalk.mobile.stringOrNull
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.time.Instant

// Quarantine malformed entries without throwing away all other conversations.
// Only complete snapshots can establish that a cached conversation disappeared.
internal fun readHistoryPage(page: JSONObject, accept: (Thread) -> Unit): Int {
    val rows = page.optJSONArray("conversations") ?: throw ProtocolError()
    var rejected = 0
    for (i in 0 until rows.length()) {
        val row = rows.optJSONObject(i)
        if (row == null) { rejected++; continue }
        if (row.stringOrNull("deleted_at") != null || isPrivateSurface(row)) continue
        val item = try {
            Thread.decode(row)
        } catch (_: ProtocolError) {
            rejected++
            continue
        } catch (_: org.json.JSONException) {
            rejected++
            continue
        }
        accept(item)
    }
    return rejected
}

/** この起動でキャラクター一覧をサーバーから取れたか。端末の保存分を表示中でも区別する。 */
internal enum class Catalog { PENDING, LOADING, LOADED, FAILED }

internal data class ChatIndex(
    val threads: List<Thread> = emptyList(),
    val projects: Map<String, String> = emptyMap(),
    val projectSpaces: Map<String, String> = emptyMap(),
    val characters: List<Character> = emptyList(),
    val catalog: Catalog = Catalog.PENDING,
    val models: List<ModelChoice> = emptyList(),
    val modelsCatalog: Catalog = Catalog.PENDING,
    val modelsError: String? = null,
    val matches: List<SearchMatch>? = null,
    val query: String = "",
    val busy: Boolean = false,
    val offline: Boolean = false,
    val ready: Boolean = false,
    val error: String? = null,
    /** The chat mode whose conversations the list shows (the Web History mode query). */
    val mode: ChatMode = ChatMode.AGENT,
) {
    fun modeOf(thread: Thread) = modeOf(thread, characters)

    /** Conversations of the current mode; the index itself keeps every mode for offline use. */
    val visibleThreads get() = threads.filter { modeOf(it) == mode }
}

/** A direct request is never an outbox item. Persist the original input before contacting its endpoint. */
internal data class DirectDraft(val request: String? = null, val error: String? = null)

internal data class Composer(
    val text: String = "",
    val files: List<Attachment> = emptyList(),
    val editId: String? = null,
    val model: ModelChoice? = null,
    val effort: String? = null,
    val includeProject: Boolean = false,
    val direct: DirectDraft? = null,
    val mentions: List<ComposerMention> = emptyList(),
    val deepResearch: Boolean = false,
) {
    fun cleared() = copy(text = "", files = emptyList(), editId = null,
        direct = direct?.let { DirectDraft() }, mentions = emptyList(), deepResearch = false)

    fun recoverDirect(history: List<Line>): Composer {
        val sent = direct?.request ?: return this
        // A process may stop between storing the completed pair and clearing its draft.
        return if (history.any { it.clientId == sent && it.role == "user" }) cleared() else this
    }
}

internal data class Room(
    val thread: Thread,
    val lines: List<Line> = emptyList(),
    val draft: Composer = Composer(),
    val focusMessage: String? = null,
    val state: Inference = Inference(),
    val permissions: List<ApprovalRequest> = emptyList(),
    val offline: Boolean = false,
    val busy: Boolean = false,
    val uploadPercent: Int? = null,
    val loading: Boolean = true,
    val socket: Boolean = false,
    val error: String? = null,
    val notice: String? = null,
    val muted: Boolean? = null,
    val direct: Boolean = false,
    // A new-conversation draft that has not been sent yet. It has no server
    // session and no archive entry; the first send creates the session.
    val unsent: Boolean = false,
    // Generation steps for answer progress display
    val generationSteps: List<Step> = emptyList(),
    val generationStartedAt: Long = 0L,
    val generationPhase: Phase? = null,
    val generationEndedAt: Long? = null,
) {
    val canSwitchMode get() = !busy && !loading && !(direct && state.awaiting)
}

private fun List<Thread>.sortedHistory() = sortedWith(
    compareByDescending<Thread> { it.pinned }.thenByDescending { timeOf(it.updated) }
)

/** The encrypted archive stores public fields. No private Agent instructions or ephemeral grants. */
internal class Archive(
    private val client: MobileClient,
    private val scope: CoroutineScope,
    private val outbox: ChatOutbox,
    private val open: (String) -> Unit,
) {
    private val wire = ChatWire(client)
    private val write = Mutex()
    private val rowWrite = Mutex()
    private val view = MutableStateFlow(ChatIndex())
    val index = view.asStateFlow()
    private var queryJob: Job? = null
    private var lastRefreshAt = 0L
    private var lastRefreshAllModes = false
    private var includeAllModes = false
    private var lastChoicesAt = 0L
    private var choicesJob: Job? = null
    private var choicesPermission: Long? = null
    private var choicesInventoryPending = false
    private var charactersJob: Job? = null
    private var epoch = 0L
    private var editing = false
    private var revoked = emptySet<String>()
    private var parked = emptyList<Thread>()
    private var noGreeting = emptySet<String>()

    /**
     * The list follows the chat mode. Switching re-reads the list with the
     * server's mode filter; conversations of the other mode stay cached.
     */
    fun setMode(mode: ChatMode) {
        if (view.value.mode == mode) return
        epoch++
        queryJob?.cancel()
        view.update { it.copy(mode = mode, matches = if (it.query.isEmpty()) null else emptyList(), busy = false) }
        if (view.value.ready) refresh(view.value.query, force = true)
    }

    /** A thread keeps the mode it was listed under; a new row is classified by its character. */
    private fun tagged(thread: Thread): Thread {
        if (thread.mode != null) return thread
        val index = view.value
        val known = index.threads.firstOrNull { it.id == thread.id && it.character == thread.character }?.mode
        // Mixed history can arrive before the character catalogue. Do not persist the fallback mode.
        if (known == null && thread.character.isNotBlank() && index.catalog != Catalog.LOADED) return thread
        return thread.copy(mode = known ?: index.modeOf(thread))
    }

    /**
     * Sessions created by a draft's first send. Their creation suppresses
     * the character greeting on the server; this set also hides it locally
     * if an older server still inserted one before the first message.
     */
    suspend fun markNoGreeting(session: String) {
        if (session in noGreeting) return
        noGreeting = (noGreeting + session).toList().takeLast(200).toSet()
        runCatching {
            client.writeLocal("chat.noGreeting.v1",
                JSONObject().put("ids", JSONArray(noGreeting.toList())))
        }
    }

    fun withoutGreeting(session: String, lines: List<Line>): List<Line> =
        if (session in noGreeting && lines.firstOrNull()?.role == "assistant" &&
            lines.any { it.role == "user" }) lines.drop(1) else lines

    fun permits(project: String?) = project == null || project !in revoked

    suspend fun initialize() {
        try {
            val snapshot = client.readLocal("chat.index")
            val stored = snapshot?.objList("threads")?.map { Thread.decode(it, true) }.orEmpty()
            val accessible = client.readLocal("projects.visible")?.strings("ids")?.toSet()
            revoked = revoked + snapshot?.strings("revoked").orEmpty() +
                stored.mapNotNull { it.projectId }.filter { accessible != null && it !in accessible }
            outbox.hideProjects(revoked)
            parked = stored.filter { it.local && !permits(it.projectId) }
            noGreeting = client.readLocal("chat.noGreeting.v1")?.strings("ids")?.toSet().orEmpty()
            // 旧版の保存分には種類（character_type）が無い。そのまま使うと全員がエージェント扱いになり、
            // キャラクター側の一覧が空になるので、使わずに取り直す。
            val chars = client.readLocal("chat.characters")
                ?.takeIf { saved -> saved.children("characters").all { it.has("character_type") } }
                ?.let(Character::read).orEmpty()
            // 復元中に届いた取得結果（キャラクター・プロジェクト・モデル）は上書きしない。
            view.update { old ->
                ChatIndex(stored.filter { permits(it.projectId) },
                    projects = old.projects, projectSpaces = old.projectSpaces, models = old.models, catalog = old.catalog,
                    modelsCatalog = old.modelsCatalog, modelsError = old.modelsError,
                    characters = if (old.catalog == Catalog.LOADED) old.characters else chars,
                    ready = true, mode = old.mode)
            }
        } catch (e: Exception) {
            if (e is CancellationException) throw e
            view.update { it.copy(error = "端末の会話を復元できませんでした。再ログインして確認してください。") }
        }
    }

    private suspend fun saveIndex() = write.withLock {
        val all = (view.value.threads + parked).distinctBy(Thread::id)
        client.writeLocal("chat.index", JSONObject().put("threads", jsonList(all.map(Thread::json)))
            .put("revoked", JSONArray(revoked.toList())))
    }

    suspend fun hideProjects(ids: Set<String>) {
        if (ids.isEmpty()) return
        revoked += ids
        outbox.hideProjects(ids)
        epoch++
        queryJob?.cancel()
        val hidden = view.value.threads.filter { it.projectId in ids }
        parked = (parked + hidden.filter { it.local }).distinctBy(Thread::id)
        view.update { old ->
            old.copy(threads = old.threads.filterNot { it.projectId in ids },
                projects = old.projects.filterKeys { it !in ids },
                projectSpaces = old.projectSpaces.filterKeys { it !in ids }, query = "", matches = null, busy = false,
                error = "アクセス権が変更されたプロジェクトの会話を非表示にしました。")
        }
        if (!view.value.ready) return
        saveIndex()
        // Preserve drafts and local originals, but never reuse a denied server transcript.
        for (row in hidden.filterNot { it.local }) client.writeLocal("chat.messages." + row.id, null)
    }

    suspend fun restoreProjects(ids: Set<String>) {
        if (ids.none { it in revoked }) return
        revoked -= ids
        outbox.projectsAvailable(ids)
        val restored = parked.filter { permits(it.projectId) }
        parked = parked.filterNot { permits(it.projectId) }
        view.update { old -> old.copy(threads = (old.threads + restored).distinctBy(Thread::id).sortedHistory()) }
        saveIndex()
    }

    suspend fun remember(thread: Thread, rows: List<Line>? = null) {
        if (!permits(thread.projectId)) throw DeliveryError("プロジェクトの権限が変更されました。")
        val preview = if (rows != null) {
            rows.lastOrNull { (it.role == "assistant" || it.role == "user") && it.text.isNotBlank() }
                ?.text.orEmpty().take(160).dropLastWhile { it.isHighSurrogate() }
        } else view.value.threads.firstOrNull {
            it.id == thread.id && it.ownerId == thread.ownerId && it.projectId == thread.projectId
        }?.preview ?: thread.preview
        val entry = tagged(thread).copy(preview = preview)
        view.update { it.copy(threads = (listOf(entry) + it.threads.filterNot { old -> old.id == thread.id }).sortedHistory()) }
        saveIndex()
    }

    suspend fun remove(session: String) {
        view.update { it.copy(threads = it.threads.filterNot { row -> row.id == session },
            matches = it.matches?.filterNot { match -> match.sessionId == session }) }
        saveIndex()
        client.writeLocal("chat.messages.$session", null)
        client.writeLocal("chat.draft.$session", null)
    }

    /** A session can move between Projects. A body from the previous scope is never an offline fallback. */
    suspend fun rows(session: String): List<Line>? {
        val thread = view.value.threads.find { it.id == session } ?: return null
        val saved = client.readLocal("chat.messages.$session") ?: return null
        if (!permits(thread.projectId) || saved.stringOrNull("owner") != thread.ownerId || saved.stringOrNull("project") != thread.projectId ||
            saved.stringOrNull("account") != client.scope || saved.opt("local") != thread.local
        ) return null
        return withContext(Dispatchers.Default) { transcript(saved, session) }
    }

    private suspend fun clearRemote(session: String) {
        if (view.value.threads.any { it.id == session && it.local }) return
        client.writeLocal("chat.messages.$session", null)
    }

    suspend fun revokeRemote() {
        val remote = view.value.threads.filterNot { it.local }
        view.update { index -> index.copy(threads = index.threads.filter(Thread::local), matches = emptyList()) }
        saveIndex()
        for (row in remote) clearRemote(row.id)
    }

    suspend fun saveRows(thread: Thread, rows: List<Line>) = rowWrite.withLock {
        // Local histories contain originals, so only trim remote read caches.
        val values = if (thread.local) rows else rows.takeLast(300)
        val value = withContext(Dispatchers.Default) {
            JSONObject().put("messages", jsonList(values.map(Line::json)))
                .put("owner", thread.ownerId).put("account", client.scope)
                .put("project", thread.projectId).put("local", thread.local)
        }
        if (thread.local || permits(thread.projectId)) client.writeLocal("chat.messages." + thread.id, value)
    }

    private val lastModelKey = "chat.lastModel.v1." + client.userId

    suspend fun rememberModel(model: ModelChoice, effort: String?) = write.withLock {
        client.writeLocal(lastModelKey, model.snapshot(effort).put("options", JSONArray(model.efforts)))
    }

    suspend fun newComposer(): Composer {
        val saved = write.withLock { client.readLocal(lastModelKey) }
        val options = view.value.models
        val model = ModelChoice.restore(saved, options) ?: options.firstOrNull { it.current && !it.disabled }
        return Composer(model = model, effort = saved?.stringOrNull("reasoning_effort") ?: model?.preferred)
    }

    suspend fun draft(thread: Thread): Composer {
        val raw = client.readLocal("chat.draft." + thread.id)?.takeIf {
            permits(thread.projectId) && it.stringOrNull("owner") == thread.ownerId && it.stringOrNull("project") == thread.projectId &&
                it.stringOrNull("account") == client.scope
        }
        val choice = raw?.optJSONObject("model")
        val options = view.value.models
        val model = ModelChoice.restore(choice, options) ?: options.firstOrNull { it.current && !it.disabled }
        val sameProject = raw?.stringOrNull("project") == thread.projectId
        return Composer(raw?.textValue("text").orEmpty(),
            if (sameProject) raw?.children("files").orEmpty().mapNotNull(Attachment::decode) else emptyList(),
            raw?.stringOrNull("edit"),
            model, choice?.stringOrNull("reasoning_effort") ?: model?.preferred,
            sameProject && raw?.opt("includeProject") == true,
            raw?.optJSONObject("direct")?.takeIf { thread.local }?.let {
                DirectDraft(it.stringOrNull("request"), it.stringOrNull("error"))
            },
            raw?.children("mentions").orEmpty().mapNotNull(ComposerMention::decode),
            raw?.opt("deepResearch") == true)
    }

    suspend fun saveDraft(thread: Thread, draft: Composer) = write.withLock {
        val raw = JSONObject().put("text", draft.text).put("project", thread.projectId)
            .put("account", client.scope).put("owner", thread.ownerId)
            .put("files", jsonList(draft.files.map(Attachment::json)))
            .put("edit", draft.editId)
            .put("includeProject", draft.includeProject)
            .put("mentions", jsonList(draft.mentions.map(ComposerMention::json)))
            .put("deepResearch", draft.deepResearch)
        if (thread.local) draft.direct?.let {
            raw.put("direct", JSONObject().put("request", it.request).put("error", it.error))
        }
        draft.model?.let { raw.put("model", it.snapshot(draft.effort).put("options", JSONArray(it.efforts))) }
        client.writeLocal("chat.draft." + thread.id, raw)
    }

    fun updateRuntime(choice: ModelChoice, state: String?, error: String?) {
        view.update { index ->
            index.copy(models = index.models.map {
                if (it.provider == choice.provider && it.model == choice.model)
                    it.copy(runtime = state, runtimeError = error) else it
            })
        }
    }

    fun loadChoices(force: Boolean = false, onModels: (List<ModelChoice>) -> Unit) {
        val permission = client.permissionRevision.value
        if (!force && choicesJob?.isActive == true && choicesPermission == permission) return
        // Foregrounding re-asked for models/characters/projects every time;
        // they change rarely, so reuse a recent load for a few minutes.
        val now = System.currentTimeMillis()
        // A failed fetch (e.g. while the server was restarting) or a
        // response whose local inventory was still pending must not be
        // reused: the picker would otherwise stay empty / miss local
        // models until the next foreground after the cache window.
        if (!force && choicesPermission == permission && now - lastChoicesAt < 300_000 &&
            view.value.models.isNotEmpty() && !choicesInventoryPending &&
            view.value.catalog != Catalog.FAILED && view.value.modelsCatalog != Catalog.FAILED) {
            onModels(view.value.models)
            return
        }
        lastChoicesAt = now
        choicesJob?.cancel()
        if (choicesPermission != permission) charactersJob?.cancel()
        choicesPermission = permission
        choicesJob = scope.launch { fetchChoices(permission, onModels) }
    }

    /**
     * キャラクター一覧を読む。取得に一度失敗しても（サーバー再起動中・回線の切替など）既定の
     * キャラクターだけのまま残らないよう、選択を開いた時と接続が戻った時にも呼ぶ。
     */
    fun loadCharacters(force: Boolean = false) {
        if (charactersJob?.isActive == true) return
        if (!force && view.value.catalog == Catalog.LOADED) return
        view.update { if (it.catalog == Catalog.LOADED) it else it.copy(catalog = Catalog.LOADING) }
        charactersJob = scope.launch {
            try {
                val chars = Character.read(client.get("/api/characters/manage", mapOf("enabled_only" to "true")).obj())
                view.update { it.copy(characters = chars, catalog = Catalog.LOADED) }
                val values = chars.map { JSONObject().put("name", it.name).put("slug", it.slug)
                    .put("system_prompt", it.persona).put("id", it.id).put("avatar_url", it.avatarUrl)
                    .put("has_model", it.hasModel)
                    .put("display_name", it.display).put("character_type", it.type) }
                client.writeLocal("chat.characters", JSONObject().put("characters", jsonList(values)))
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                if (e is RequestError && e.status in setOf(401, 403)) {
                    view.update { it.copy(characters = emptyList(), catalog = Catalog.FAILED) }
                    runCatching { client.writeLocal("chat.characters", null) }
                } else view.update { if (it.catalog == Catalog.LOADED) it else it.copy(catalog = Catalog.FAILED) }
            }
        }
    }

    private fun CoroutineScope.fetchChoices(permission: Long, onModels: (List<ModelChoice>) -> Unit) {
        launch {
            view.update {
                if (it.modelsCatalog == Catalog.LOADED && it.models.isNotEmpty()) it
                else it.copy(modelsCatalog = Catalog.LOADING)
            }
            try {
                val catalog = client.get("/api/llm/models").obj()
                choicesInventoryPending = catalog.optBoolean("local_inventory_pending")
                val models = ModelChoice.list(catalog)
                view.update { it.copy(models = models, modelsCatalog = Catalog.LOADED, modelsError = null) }
                onModels(models)
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                choicesInventoryPending = true
                view.update {
                    if (it.modelsCatalog == Catalog.LOADED && it.models.isNotEmpty() &&
                        !(e is RequestError && e.status in setOf(401, 403))) it
                    else it.copy(models = emptyList(), modelsCatalog = Catalog.FAILED, modelsError = description(e))
                }
            }
        }
        loadCharacters(force = true)
        launch {
            try {
                val page = client.get("/api/projects", cache = true)
                // The catalog response itself reconciles lost access and may advance the revision.
                val catalogRevision = client.permissionRevision.value
                val rows = page.obj().objList("projects")
                val projects = rows.associate { row -> row.requiredStr("id") to row.requiredStr("name") }
                if (!page.offline && permission == client.permissionRevision.value) restoreProjects(projects.keys)
                val spaces = client.spaceNames()
                if (catalogRevision != client.permissionRevision.value) return@launch
                val allowed = projects.filterKeys { permits(it) }
                val labels = rows.filter { it.requiredStr("id") in allowed }
                    .associate { it.requiredStr("id") to projectSpaceLabel(it, spaces) }
                view.update { it.copy(projects = allowed, projectSpaces = labels) }
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                view.update { it.copy(projects = emptyMap(), projectSpaces = emptyMap()) }
            }
        }
    }

    // A reconnect repeats the visible query. Explicit drawer searches use the selected mode.
    fun refresh(query: String? = null, force: Boolean = false, allModes: Boolean = query == null && includeAllModes) {
        if (!view.value.ready || editing) return
        val clean = (query ?: view.value.query).trim()
        // Foreground, online and socket-connected all ask for a refresh at
        // startup, and each one pages through every conversation (over a
        // thousand). Coalesce automatic refreshes; explicit ones pass force.
        val now = System.currentTimeMillis()
        if (!force && clean.isEmpty() && view.value.query.isEmpty() && (!allModes || lastRefreshAllModes) &&
            view.value.threads.isNotEmpty() &&
            now - lastRefreshAt < 30_000) return
        includeAllModes = allModes
        if (clean.isEmpty()) {
            lastRefreshAt = now
            lastRefreshAllModes = allModes
        }
        val version = ++epoch
        val mode = view.value.mode
        val filter = if (allModes) emptyMap() else mapOf("mode" to mode.wire)
        queryJob?.cancel()
        view.update { it.copy(query = clean, busy = true, matches = if (clean.isEmpty()) null else emptyList(), error = null) }
        queryJob = scope.launch {
            try {
                if (clean.isNotEmpty()) {
                    delay(220)
                    val remote = client.get("/api/conversations/search",
                        mapOf("q" to clean, "limit" to "50") + filter)
                        .obj().objList("results").filterNot(::isPrivateSurface)
                        .map(SearchMatch::decode).filter { permits(it.projectId) }
                        // Also correct for a server without the mode filter: drop hits on known other-mode conversations.
                        .filter { hit ->
                            val index = view.value
                            allModes || index.threads.firstOrNull { it.id == hit.sessionId }?.let { index.modeOf(it) == mode } != false
                        }
                    val local = localMatches(clean, true, allModes)
                    if (version == epoch) view.update { it.copy(matches = mergeSearch(remote, local, "all"), offline = false) }
                } else {
                    val fresh = linkedMapOf<String, Thread>()
                    var start = 0
                    var rejected = 0
                    do {
                        val page = client.get("/api/conversations",
                            mapOf("limit" to "100", "offset" to start.toString()) + filter)
                            .obj().checked()
                        // Decoding over a thousand rows on the main thread
                        // made startup visibly heavy.
                        val decoded = withContext(Dispatchers.Default) {
                            val rows = mutableListOf<Thread>()
                            val bad = readHistoryPage(page) { item ->
                                if (permits(item.projectId)) rows.add(if (allModes) item else item.copy(mode = mode))
                            }
                            bad to rows
                        }
                        rejected += decoded.first
                        decoded.second.forEach { fresh[it.id] = it }
                        if (page.opt("has_more") != true) break
                        val next = page.optInt("next_offset", -1)
                        if (next <= start) throw ProtocolError()
                        start = next
                    } while (version == epoch)
                    if (version == epoch) {
                        val current = view.value
                        for (old in current.threads) {
                            val row = fresh[old.id] ?: continue
                            if (!row.unavailable && row.preview.isEmpty() && old.preview.isNotEmpty() &&
                                row.ownerId == old.ownerId && row.projectId == old.projectId &&
                                row.updated == old.updated && row.count == old.count) {
                                fresh[old.id] = row.copy(preview = old.preview)
                            }
                        }
                        // A server without the mode filter returns every conversation. A row whose
                        // character is known to belong to the other mode proves it; then this is a
                        // complete snapshot of both modes, classified by character like the server would.
                        val modeOnly = !allModes && fresh.values.none { row ->
                            findCharacter(current.characters, row.character)?.let { ChatMode.ofKind(it.type) != mode } == true
                        }
                        if (!modeOnly && !allModes) fresh.replaceAll { _, row -> row.copy(mode = null) }
                        // The mixed response has no mode field. Keep known modes while the character catalog loads.
                        if (allModes && current.catalog != Catalog.LOADED) {
                            for (old in current.threads) {
                                val row = fresh[old.id] ?: continue
                                if (old.mode != null && old.character == row.character) fresh[old.id] = row.copy(mode = old.mode)
                            }
                        }
                        val locals = current.threads.filter { it.local && it.id !in fresh }
                        val others = if (!modeOnly) emptyList() else
                            current.threads.filter { !it.local && it.id !in fresh && current.modeOf(it) != mode }
                        val removed = current.threads.filter { old ->
                            val new = fresh[old.id]
                            !old.local && if (new == null) rejected == 0 && (!modeOnly || current.modeOf(old) == mode)
                            else old.projectId != new.projectId || old.ownerId != new.ownerId
                        }
                        view.update { it.copy(threads = (locals + others + fresh.values).sortedHistory(), offline = false,
                            error = if (rejected == 0) null else "読み込めない会話が ${rejected} 件あります。") }
                        saveIndex()
                        for (item in removed) clearRemote(item.id)
                    }
                }
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                if (version != epoch) return@launch
                if (isTransient(e)) {
                    // A gateway 502 while the backend restarts is not a
                    // failure of completed work: keep the cached list and
                    // show the soft offline notice instead of a red banner.
                    lastRefreshAt = 0L
                    val matches = if (clean.isEmpty()) null else runCatching { localMatches(clean, false, allModes) }.getOrNull()
                    if (version == epoch) view.update {
                        it.copy(matches = matches, error = "オフラインです。端末で開いた履歴だけを表示します。", offline = true)
                    }
                } else {
                    if (e is RequestError && e.status in setOf(401, 403, 404)) {
                        runCatching { revokeRemote() }
                    }
                    view.update { row -> row.copy(threads = row.threads.filter { it.local },
                        matches = if (clean.isEmpty()) null else emptyList(), error = description(e), offline = false) }
                }
            } finally {
                if (version == epoch) view.update { it.copy(busy = false) }
            }
        }
    }

    private suspend fun localMatches(q: String, localOnly: Boolean, allModes: Boolean): List<SearchMatch> {
        val hits = mutableListOf<SearchMatch>()
        val index = view.value
        for (entry in index.threads) {
            if (entry.unavailable || (!allModes && index.modeOf(entry) != index.mode)) continue
            if (entry.local && entry.count == 0 && entry.title.isBlank()) continue
            val queued = outbox.pending.value.filter { it.session == entry.id && it.op == Action.DISPATCH }
            if (localOnly && !entry.local && queued.isEmpty()) continue
            if (entry.title.contains(q, true) && (!localOnly || entry.local)) hits.add(SearchMatch.from(entry))
            val stored = if (entry.local || !localOnly) rows(entry.id).orEmpty() else emptyList()
            for (row in stored + queued.map(Pending::line)) {
                val at = row.text.indexOf(q, ignoreCase = true)
                if (at >= 0) hits.add(SearchMatch.from(entry, row.text.substring((at - 30).coerceAtLeast(0)).take(160), row.id))
                if (hits.size >= 50) return hits.take(50)
            }
        }
        return hits
    }

    // The single unsent new-conversation draft. Only its selection and title
    // live here; the composer text uses the ordinary per-thread draft slot,
    // so tab switches and process restarts keep both without creating a
    // server session or an archive entry.
    // Each mode keeps its own new-conversation draft, so switching modes never
    // discards typed text. The agent slot is the original key (existing drafts).
    suspend fun saveUnsent(thread: Thread) {
        client.writeLocal(unsentKey(thread.mode ?: ChatMode.AGENT), JSONObject().put("thread", thread.json())
            .put("account", client.scope).put("owner", thread.ownerId))
    }

    suspend fun loadUnsent(mode: ChatMode = ChatMode.AGENT): Thread? {
        val raw = client.readLocal(unsentKey(mode)) ?: return null
        if (raw.stringOrNull("account") != client.scope || raw.stringOrNull("owner") != client.userId) return null
        val thread = runCatching { Thread.decode(raw.getJSONObject("thread"), true) }.getOrNull() ?: return null
        return thread.takeIf { it.local && permits(it.projectId) }?.let { it.copy(mode = it.mode ?: mode) }
    }

    suspend fun clearUnsent(session: String) {
        for (mode in ChatMode.entries) {
            if (loadUnsent(mode)?.id == session) client.writeLocal(unsentKey(mode), null)
        }
    }

    fun group(characters: List<String>, users: List<String>, agents: List<String>, project: String?) = action {
        val body = JSONObject().put("character_names", JSONArray(characters))
            .put("user_ids", JSONArray(users)).put("agent_ids", JSONArray(agents)).ifPresent("project_id", project)
        val result = client.send("POST", "/api/conversations/group", body).obj().checked()
        val created = Thread.decode(result.getJSONObject("session"))
        val thread = created.copy(sharedWithPeople = created.sharedWithPeople || users.any { it != client.userId })
        remember(thread)
        open(thread.id)
    }

    suspend fun mutate(thread: Thread, changes: JSONObject): Thread {
        if (outbox.pending.value.any { it.session == thread.id || it.sourceSession == thread.id }) throw DeliveryError("送信待ちの内容を確認してください。")
        if (!thread.local) {
            val reply = client.send("PUT", threadPath(thread.id), changes).obj().checked()
            return Thread.decode(reply.getJSONObject("session")).also { if (it.id != thread.id) throw ProtocolError() }
        }
        return thread.copy(title = changes.stringOrNull("title") ?: thread.title,
            pinned = if (changes.has("is_pinned")) changes.getBoolean("is_pinned") else thread.pinned,
            character = changes.stringOrNull("character_name") ?: thread.character,
            projectId = if (changes.has("project_id")) changes.stringOrNull("project_id") else thread.projectId)
    }

    fun edit(session: String, changes: JSONObject) = action { remember(mutate(resolve(session), changes)) }

    fun delete(session: String) = action {
        if (outbox.pending.value.any { it.session == session || it.sourceSession == session }) throw DeliveryError("送信待ちの内容を確認してください。")
        if (!resolve(session).local) client.send("DELETE", threadPath(session)).obj().checked()
        remove(session)
    }

    fun upload(session: String) = action {
        val source = resolve(session)
        if (!outbox.ready.value || outbox.pending.value.any { it.session == session || it.sourceSession == session }) {
            throw DeliveryError("同期の完了を待ってください。")
        }
        val rows = rows(session) ?: throw DeliveryError("端末の会話がありません。")
        outbox.stage(Pending.promotion(source, rows))
    }

    companion object {
        const val UNSENT_KEY = "chat.unsentDraft.v1"
        fun unsentKey(mode: ChatMode) = if (mode == ChatMode.AGENT) UNSENT_KEY else "$UNSENT_KEY.${mode.wire}"
    }

    private suspend fun resolve(session: String) =
        view.value.threads.firstOrNull { it.id == session } ?: wire.thread(session)

    fun fork(session: String, through: String? = null) = action {
        val source = resolve(session)
        val rows = requireEntireBranch(if (source.local) rows(session).orEmpty() else wire.history(session))
        val end = if (through == null) rows.lastIndex else rows.indexOfFirst { it.id == through }
        if (end < 0) throw DeliveryError("分岐元の発言を取得できません。")
        val title = source.label.take(165) + "（分岐）"
        val pending = outbox.pending.value.filter { it.session == session && it.op == Action.DISPATCH &&
            rows.none { row -> row.clientId == it.request } }
        if (source.local || (through == null && pending.isNotEmpty())) {
            if (source.group || source.explicitAgent != null || source.appId != null) {
                throw DeliveryError("グループ・Agent・アプリの未送信発言を含む会話は複製できません。")
            }
            val copy = (rows.take(end + 1) + if (through == null) pending.map(Pending::line) else emptyList())
                .map { it.copy(id = id(), clientId = id(), parent = null, branches = 1, branchIndex = 0,
                    reactions = emptyList()) }
            val target = Thread(id(), title, source.character, client.userId, source.projectId,
                updated = Instant.now().toString(), count = copy.size, local = true)
            try {
                saveRows(target, copy)
                remember(target, copy)
            } catch (e: Exception) {
                view.update { index -> index.copy(threads = index.threads.filterNot { it.id == target.id }) }
                remove(target.id)
                throw e
            }
            open(target.id)
        } else {
            val data = JSONObject().put("from_message_id", rows[end].id).put("title", title)
            val result = client.send("POST", threadPath(session) + "/fork", data).obj().checked()
            val target = Thread.decode(result.getJSONObject("session"))
            remember(target)
            open(target.id)
        }
    }

    private fun action(work: suspend () -> Unit) {
        if (editing || !view.value.ready) return
        epoch++
        queryJob?.cancel()
        editing = true
        view.update { it.copy(busy = true, error = null) }
        scope.launch {
            try { work() } catch (e: Exception) {
                if (e is CancellationException) throw e
                view.update { it.copy(error = description(e)) }
            } finally {
                editing = false
                view.update { it.copy(busy = false) }
            }
        }
    }
}

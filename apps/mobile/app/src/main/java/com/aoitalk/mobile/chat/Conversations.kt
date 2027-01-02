package com.aoitalk.mobile.chat

import android.net.Uri
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.RequestError
import com.aoitalk.mobile.UploadProgress
import com.aoitalk.mobile.isTransient
import com.aoitalk.mobile.segment
import com.aoitalk.mobile.stringOrNull
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.time.Instant

/** Active screen lifecycle and the background delivery queue have independent lifetimes. */
internal class Conversations(
    private val client: MobileClient,
    private val scope: CoroutineScope,
    private val replyDirect: suspend (MobileClient, Thread, Character, List<Line>) -> Line = DirectReply::ask,
) {
    private val current = MutableStateFlow<Room?>(null)
    val room = current.asStateFlow()
    private val wire = ChatWire(client)
    val outbox = ChatOutbox(client, scope, false, ::onAccepted)
    val archive = Archive(client, scope, outbox) { open(it) }
    val reactions = MessageReactions(client, scope, ::applyReactions) { session, error ->
        change(session) { it.copy(error = error) }
    }
    val peopleStore = PeopleStore(client, scope)
    private var opening: Job? = null
    private var watching: Job? = null
    private var refreshing: Job? = null
    private var directJob: Job? = null
    private var epoch = 0L
    // Stable while a local draft acquires its server ID, distinct for every newly opened room.
    val roomEpoch get() = epoch
    private val retiredRequests = linkedSetOf<String>()
    private var visible = false
    private val chosenMode = MutableStateFlow(ChatMode.AGENT)

    /** The agent / character chat mode. The last one used is remembered per user on this device. */
    val mode = chosenMode.asStateFlow()

    private val companionOpen = MutableStateFlow(false)
    /** 鳴花ヒメの部屋（正面／生活）を開いているか。下書きを作り直しても閉じない。 */
    val companion = companionOpen.asStateFlow()
    private var enterOnArrival = false
    fun openCompanion() {
        enterOnArrival = false
        companionOpen.value = true
    }
    fun closeCompanion() {
        enterOnArrival = false
        companionOpen.value = false
    }

    // Only an explicit navigation can arm this. A late catalogue may finish that navigation once.
    private fun enterIfReady() {
        if (!enterOnArrival) return
        val room = current.value ?: return
        val index = archive.index.value
        if (room.loading || index.modeOf(room.thread) != chosenMode.value || index.characters.isEmpty()) return
        enterOnArrival = false
        if (opensInRoom(room.thread, index.characters)) openCompanion()
    }

    init {
        scope.launch {
            client.events.collect { event ->
                if (event.opt("type") == "projects.revoked") {
                    val ids = event.strings("ids").toSet()
                    if (current.value?.thread?.projectId in ids) closeRoom()
                    try { archive.hideProjects(ids) } catch (e: Exception) {
                        if (e is CancellationException) throw e
                        outbox.warning.value = "アクセス権の変更を端末に保存できません。"
                    }
                }
            }
        }
        scope.launch {
            // The mode is known before the archive is ready, so the first draft and list use it.
            chosenMode.value = storedMode(client)
            archive.setMode(chosenMode.value)
            archive.initialize()
            if (!archive.index.value.ready) return@launch
            launch {
                // A new draft started before the character catalogue loaded gets a character of its mode.
                archive.index.map { it.characters }.distinctUntilChanged().collect { characters ->
                    fitDraftCharacter()
                    val row = current.value
                    if (row != null && !row.unsent && !row.loading && row.thread.mode == null &&
                        findCharacter(characters, row.thread.character) != null) followMode(row.thread)
                    enterIfReady()
                }
            }
            launch { outbox.start() }
            launch {
                combine(room, outbox.pending) { active, pending ->
                    active?.rejectedDraft(pending)
                }.distinctUntilChanged().collect { item -> if (item != null) restoreRejected(item) }
            }
            client.online.collect { reachable ->
                if (visible && reachable) {
                    archive.refresh()
                    archive.loadCharacters()
                    if (current.value?.thread?.local == false) refreshRoom()
                }
            }
        }
    }

    fun foreground(active: Boolean) {
        if (visible == active) return
        visible = active
        if (active) {
            if (archive.index.value.ready) archive.refresh()
            archive.loadChoices { choices ->
                current.value?.let { row ->
                    change(row.thread.id) {
                        val old = it.draft.model
                        val choice = choices.firstOrNull { model ->
                            if (old != null) model.provider == old.provider && model.model == old.model else model.current && !model.disabled
                        }
                        if (choice == null) it else it.copy(draft = it.draft.copy(model = choice,
                            effort = it.draft.effort?.takeIf { effort -> effort in choice.efforts } ?: choice.preferred))
                    }
                }
            }
            current.value?.let { row -> if (!row.thread.local && !row.loading) { watch(row.thread.id); refreshRoom() } }
        } else {
            watching?.cancel()
            refreshing?.cancel()
            current.value?.let { change(it.thread.id) { row -> row.copy(socket = false, permissions = emptyList()) } }
        }
    }

    private fun change(session: String, update: (Room) -> Room) {
        current.update { if (it?.thread?.id == session) update(it) else it }
    }

    fun closeRoom() {
        epoch++
        runtimeJob?.cancel()
        opening?.cancel()
        watching?.cancel()
        refreshing?.cancel()
        directJob?.cancel()
        current.value = null
    }

    private var drafting: Job? = null
    private var draftingMode: ChatMode? = null

    /**
     * Show the new-conversation draft. No server session and no archive
     * entry is created here; the first send creates the session. A restored
     * unsent draft (selection, title, typed text) is reused as-is, and an
     * explicit new-draft request never discards typed content. [character] is
     * an explicit pick from the selector and applies to whichever draft opens.
     */
    fun ensureDraft(forceNew: Boolean = false, character: String? = null) {
        // A new conversation started from her room stays there and is with her.
        val hers = if (forceNew && character == null && companionOpen.value && chosenMode.value == ChatMode.CHARACTER)
            companionVoiceSlug(archive.index.value.characters) else null
        val picked = character ?: hers
        if (forceNew && hers == null) closeCompanion()
        val active = current.value
        val wanted = chosenMode.value
        // A conversation belongs to one mode: a room of the other mode is replaced by this mode's draft.
        val sameMode = active == null || archive.index.value.modeOf(active.thread) == wanted
        if (picked == null) {
            if (sameMode && active?.unsent == true) {
                val hasContent = active.draft.text.isNotBlank() || active.draft.files.isNotEmpty() ||
                    active.thread.title.isNotBlank()
                if (!forceNew || hasContent) return
            } else if (sameMode && !forceNew && active != null) return
        }
        if (drafting?.isActive == true) {
            if (draftingMode == wanted && picked == null) return
            drafting?.cancel()
        }
        draftingMode = wanted
        val token = epoch
        drafting = scope.launch {
            try {
                // A failed slot deletion must never reopen archived history as an empty draft.
                val restored = runCatching { archive.loadUnsent(wanted) }.getOrNull()
                    ?.takeUnless { draft -> archive.index.value.threads.any { it.id == draft.id } }
                if (restored != null) {
                    var draft = runCatching { archive.draft(restored) }.getOrNull() ?: Composer()
                    val hasContent = draft.text.isNotBlank() || draft.files.isNotEmpty() ||
                        restored.title.isNotBlank()
                    // An explicit new draft resets an empty one, but typed
                    // content in the saved draft is never discarded.
                    if (!forceNew || hasContent) {
                        if (!hasContent && draft.direct == null) {
                            val last = archive.newComposer()
                            if (last.model != null) draft = draft.copy(model = last.model, effort = last.effort)
                        }
                        if (token != epoch || chosenMode.value != wanted) return@launch
                        closeRoom()
                        val thread = picked?.let { restored.copy(character = it) } ?: restored
                        current.value = Room(thread, draft = draft, loading = false, unsent = true,
                            direct = draft.direct != null, error = draft.direct?.error)
                        // A draft saved while the catalogue was unavailable may carry the other mode's character.
                        if (picked == null) fitDraftCharacter() else runCatching { archive.saveUnsent(thread) }
                        enterIfReady()
                        return@launch
                    }
                }
                val state = archive.index.value
                val remembered = runCatching {
                    LastSelection.decode(client.readLocal(LastSelection.KEY))
                }.getOrNull()
                val configured = runCatching {
                    client.readLocal("chat.defaultCharacter")?.stringOrNull("slug")
                }.getOrNull()
                // Character mode is conversation only: no Project and no assigned Agent.
                val working = wanted == ChatMode.AGENT
                val projectId = client.projectId.value?.takeIf { working && archive.permits(it) }
                val speaker = if (working) "" else (picked ?: resolveCharacter(remembered?.character, configured,
                    state.characters.forMode(wanted).map { it.slug }))
                val agentId = if (!working) null else remembered?.agentId?.let { wanted ->
                    val available = runCatching {
                        val query = projectId?.let { mapOf("project_id" to it) }.orEmpty()
                        Agent.read(client.get("/api/conversation-agents", query, cache = true).obj())
                            .map { it.id }.toSet()
                    }.getOrDefault(emptySet())
                    resolveAgent(remembered, available)
                }
                val thread = Thread(id(), "", speaker, client.userId, projectId,
                    agentId = agentId, updated = Instant.now().toString(), local = true, mode = wanted)
                val draft = archive.newComposer()
                if (token != epoch || chosenMode.value != wanted) return@launch
                closeRoom()
                current.value = Room(thread, draft = draft,
                    loading = false, unsent = true)
                runCatching { archive.saveUnsent(thread) }
                if (picked == null && speaker.isBlank() && !working) fitDraftCharacter()
                enterIfReady()
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                if (current.value == null) {
                    val thread = Thread(id(), "", "", client.userId,
                        local = true, updated = Instant.now().toString(), mode = wanted)
                    current.value = Room(thread, loading = false, unsent = true,
                        error = "新しい会話の準備に失敗しました。")
                }
            }
        }
    }

    private fun keepMode(next: ChatMode) {
        chosenMode.value = next
        archive.setMode(next)
        scope.launch { saveMode(client, next) }
    }

    fun switchMode(next: ChatMode) {
        if (next == chosenMode.value || !archive.index.value.ready || current.value?.canSwitchMode == false) return
        closeCompanion()
        keepMode(next)
        enterOnArrival = next == ChatMode.CHARACTER
        ensureDraft()
        enterIfReady()
    }

    fun chooseCharacter(slug: String) {
        val row = current.value ?: return
        val index = archive.index.value
        val target = findCharacter(index.characters, slug) ?: return
        val next = ChatMode.ofKind(target.type)
        val inPlace = next == index.modeOf(row.thread) && !row.thread.group && row.thread.appId == null &&
            row.thread.explicitAgent == null
        if (inPlace) {
            if (row.thread.character != slug) update(JSONObject().put("character_name", slug))
            return
        }
        if (next != chosenMode.value) keepMode(next)
        scope.launch { runCatching { rememberSelection(client) { it.copy(character = slug) } } }
        ensureDraft(forceNew = true, character = slug)
    }

    /** A conversation opened directly (search, link, memory screen) shows the mode it belongs to. */
    private fun followMode(thread: Thread) {
        val wanted = archive.index.value.modeOf(thread)
        if (wanted != chosenMode.value) keepMode(wanted)
    }

    /** Re-fit an untouched new draft when the character catalogue reveals its character belongs to the other mode. */
    private suspend fun fitDraftCharacter() {
        val row = current.value ?: return
        if (!row.unsent || row.busy || row.draft.text.isNotBlank() || row.draft.files.isNotEmpty()) return
        val mode = row.thread.mode ?: return
        val remembered = runCatching { LastSelection.decode(client.readLocal(LastSelection.KEY)) }.getOrNull()
        val configured = runCatching { client.readLocal("chat.defaultCharacter")?.stringOrNull("slug") }.getOrNull()
        val slug = fittingCharacter(row.thread.character, mode, archive.index.value.characters,
            remembered?.character, configured) ?: return
        val latest = current.value?.takeIf { it.thread == row.thread && it.unsent &&
            !it.busy && it.draft.text.isBlank() && it.draft.files.isEmpty() } ?: return
        val thread = latest.thread.copy(character = slug)
        change(thread.id) { it.copy(thread = thread) }
        runCatching { archive.saveUnsent(thread) }
    }

    fun open(session: String, focus: String? = null) {
        val stored = archive.index.value.threads.firstOrNull { it.id == session }
        closeCompanion()
        enterOnArrival = focus == null
        closeRoom()
        val token = epoch
        stored?.let(::followMode)
        current.value = Room(stored ?: Thread(session, "", "", ""), focusMessage = focus)
        opening = scope.launch {
            try {
                val thread = if (stored?.local == true) stored else wire.thread(session)
                val rows = archive.withoutGreeting(session,
                    if (thread.local) archive.rows(session).orEmpty() else wire.history(session))
                var draft = archive.draft(thread).recoverDirect(rows)
                if (!thread.local && client.online.value && draft.model == null && !thread.isPeopleChat()) {
                    val route = try {
                        client.get("/api/llm/session-settings", mapOf("session_id" to session))
                            .obj().optJSONObject("settings")?.optJSONObject("main_route")
                    } catch (e: Exception) {
                        if (e is CancellationException) throw e
                        null
                    }
                    val choice = ModelChoice.restore(route, archive.index.value.models)
                    if (choice != null) draft = draft.copy(model = choice,
                        effort = route?.stringOrNull("effort") ?: choice.preferred)
                }
                if (token != epoch) return@launch
                if (!archive.permits(thread.projectId)) throw RequestError(403)
                val opened = thread.copy(unread = false, status = stored?.status ?: thread.status,
                    mode = thread.mode ?: stored?.mode)
                followMode(opened)
                current.value = Room(opened, rows, draft, focus, loading = false,
                    direct = draft.direct != null, error = draft.direct?.error)
                enterIfReady()
                if (!thread.local) {
                    watch(session)
                    markRead(session)
                    recoverGeneration(session)
                    scope.launch {
                        val muted = try {
                            client.get(threadPath(session) + "/notification-mute").obj().getBoolean("muted")
                        } catch (e: Exception) { if (e is CancellationException) throw e else null }
                        if (epoch == token) change(session) { it.copy(muted = muted) }
                    }
                    archive.saveRows(opened, rows)
                }
                archive.remember(opened, rows)
                // Opening never creates a server session. A local thread is
                // promoted only when a message is actually sent (see send),
                // so merely viewing a draft cannot mint an untitled session
                // or insert the character greeting before the first message.
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                if (epoch != token) return@launch
                if (isTransient(e) && stored != null && archive.permits(stored.projectId)) {
                    val previous = runCatching { archive.rows(session) }.getOrNull()
                    val draft = runCatching { archive.draft(stored) }.getOrNull()
                    if (epoch != token) return@launch
                    current.value = Room(stored, previous.orEmpty(), draft ?: Composer(), focus, offline = true,
                        loading = false, error = if (previous == null) "保存された履歴がありません。" else null)
                    enterIfReady()
                } else handleError(session, e)
            }
        }
    }

    private suspend fun handleError(session: String, error: Exception) {
        if (error is RequestError && error.status in setOf(401, 403, 404)) {
            if (current.value?.thread?.id != session) return
            // Invalidate reads already in flight, including a reconnect racing the denial.
            closeRoom()
            // The failing job may have cancelled itself. Cleanup belongs to the account scope.
            scope.launch {
                runCatching { archive.remove(session) }
                archive.refresh()
            }
        } else if (isTransient(error)) {
            // Backend restart / gateway 502: keep the visible log and show
            // the soft offline notice, not a red failure banner.
            change(session) { it.copy(error = null, offline = true, loading = false) }
        } else change(session) { it.copy(error = description(error), offline = false, loading = false) }
    }

    private fun markRead(session: String) {
        val version = epoch
        scope.launch {
            try { client.send("POST", threadPath(session) + "/read").obj().checked() } catch (error: Exception) {
                if (error is CancellationException) throw error
                if (epoch == version) change(session) { it.copy(notice = "既読の反映を確認できません。") }
            }
        }
    }

    private fun recoverGeneration(session: String) {
        val version = epoch
        scope.launch {
            val before = current.value?.state ?: return@launch
            val value = try { wire.state(session) } catch (e: Exception) {
                if (e is CancellationException) throw e else return@launch
            }
            if (version != epoch) return@launch
            val running = value.getBoolean("running")
            val serverRun = value.stringOrNull("agent_run_id")
            val serverMessage = value.stringOrNull("message")
            val nowMs = System.currentTimeMillis()
            val startedMs = value.stringOrNull("started_at")?.let { timeOf(it)?.toEpochMilli() }
            val serverPhase = Phase.parse(value.stringOrNull("phase"))
            val serverSteps = if (value.has("steps")) stepsFrom(value.optJSONArray("steps"), nowMs) else null
            change(session) { row ->
                row.copy(
                    state = reconcileGeneration(before, row.state, running, serverRun, serverMessage),
                    generationSteps = serverSteps ?: row.generationSteps,
                    generationStartedAt = startedMs ?: if (running && row.generationStartedAt == 0L) nowMs else row.generationStartedAt,
                    generationPhase = serverPhase ?: row.generationPhase,
                    generationEndedAt = if (!running && row.generationEndedAt == null && row.generationStartedAt > 0L) nowMs else if (running) null else row.generationEndedAt,
                )
            }
        }
    }

    private fun applyReactions(session: String, message: String, items: List<MessageReaction>) {
        val room = current.value?.takeIf { it.thread.id == session && !it.thread.local } ?: return
        val lines = room.lines.replaceReactions(message, items)
        if (lines === room.lines) return
        change(session) { it.copy(lines = lines) }
        scope.launch {
            try {
                archive.saveRows(room.thread, lines)
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                change(session) { it.copy(error = "リアクションを端末に保存できませんでした。") }
            }
        }
    }

    fun refreshRoom() {
        val selected = current.value ?: return
        if (selected.thread.local || selected.loading || !visible) return
        val session = selected.thread.id
        val token = epoch
        refreshing?.cancel()
        refreshing = scope.launch {
            try {
                delay(120)
                val thread = wire.thread(session).let { it.copy(mode = it.mode ?: selected.thread.mode) }
                val (history, updates) = reactions.readHistory { wire.history(session) }
                val rows = archive.withoutGreeting(session, updates.merge(session, history))
                if (token != epoch) return@launch
                if (!archive.permits(thread.projectId)) throw RequestError(403)
                if (watching?.isActive != true) watch(session)
                change(session) {
                    val draft = if (it.thread.projectId != thread.projectId || it.thread.ownerId != thread.ownerId) {
                        Composer()
                    } else it.draft
                    it.copy(thread = thread, lines = rows, offline = false, error = null, draft = draft)
                }
                recoverGeneration(session)
                if (selected.offline) markRead(session)
                archive.saveRows(thread, rows)
                archive.remember(thread, rows)
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                if (token == epoch) handleError(session, e)
            }
        }
    }

    private fun watch(session: String) {
        watching?.cancel()
        if (!visible) return
        val token = epoch
        watching = scope.launch {
            try {
                client.sessionEvents(session).collect { event ->
                    if (current.value?.thread?.id != session || !visible) return@collect
                    when (val type = event.textValue("type")) {
                        "message_reactions" -> reactions.receive(session, event)
                        "socket_connected" -> {
                            change(session) { it.copy(socket = true) }
                            refreshRoom()
                        }
                        "socket_disconnected" -> change(session) { it.copy(socket = false, permissions = emptyList()) }
                        in ApprovalRequest.types -> {
                            val request = ApprovalRequest.parse(event, session, Instant.now())
                            if (request != null && request.key !in retiredRequests) change(session) {
                                it.copy(permissions = it.permissions.filterNot { p -> p.key == request.key } + request)
                            }
                        }
                        "external_llm_permission_resolved", "aoidots.permission_resolved" -> {
                            val key = event.optJSONObject("data")?.stringOrNull("request_id")
                            change(session) { it.copy(permissions = it.permissions.filterNot { p -> p.key == key }) }
                        }
                        "conversation_persisted", "new_message", "message_ack", "title_updated", "conversation_title_updated" -> refreshRoom()
                        "tool_start", "tool_end" -> {
                            val nowMs = System.currentTimeMillis()
                            change(session) { row ->
                                val baseStart = if (row.generationStartedAt > 0L) row.generationStartedAt else nowMs
                                row.copy(
                                    generationSteps = applyStep(row.generationSteps, event, nowMs),
                                    generationStartedAt = baseStart,
                                    generationEndedAt = null,
                                )
                            }
                        }
                        "generation_phase" -> {
                            val data = event.optJSONObject("data") ?: event
                            val phase = Phase.parse(data.stringOrNull("phase") ?: event.stringOrNull("phase"))
                            val nowMs = System.currentTimeMillis()
                            if (phase != null) change(session) { row ->
                                row.copy(
                                    generationPhase = phase,
                                    generationStartedAt = if (row.generationStartedAt > 0L) row.generationStartedAt else nowMs,
                                    generationEndedAt = null,
                                )
                            }
                        }
                        "chat.person" -> {
                            val data = event.optJSONObject("data")
                            data?.let { peopleStore.applyPersonUpdate(PeopleApi.decodePerson(it)) }
                        }
                        "message_deleted" -> {
                            val deletedId = event.optJSONObject("data")?.stringOrNull("message_id")
                                ?: event.stringOrNull("message_id")
                            if (deletedId != null) {
                                val room = current.value?.takeIf { it.thread.id == session }
                                if (room != null) {
                                    val remaining = room.lines.filterNot { it.id == deletedId }
                                    change(session) { it.copy(lines = remaining) }
                                    scope.launch {
                                        runCatching { archive.saveRows(room.thread, remaining) }
                                    }
                                }
                            }
                            refreshRoom()
                        }
                        "message_restored" -> refreshRoom()
                        "generated_image" -> {
                            val imageStatus = event.stringOrNull("status")
                                ?: event.optJSONObject("data")?.stringOrNull("status")
                            if (imageStatus == null || imageStatus.equals("succeeded", ignoreCase = true)) {
                                refreshRoom()
                            }
                        }
                        else -> {
                            change(session) { it.copy(state = it.state.reduce(session, event)) }
                            if (type in setOf(
                                    "stream_end", "response", "stream_cancelled", "ai_state",
                                    "error", "stream_error", "generation_error",
                                )
                            ) refreshRoom()
                        }
                    }
                }
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                if (token != epoch || !visible) return@launch
                if (e is RequestError && e.status in setOf(401, 403, 404)) {
                    handleError(session, e)
                } else change(session) {
                    it.copy(socket = false, permissions = emptyList(),
                        error = if (isTransient(e)) null else description(e),
                        offline = isTransient(e) || it.offline)
                }
            }
        }
    }

    fun permission(request: ApprovalRequest, approved: Boolean, remember: Boolean, text: String?) {
        val row = current.value ?: return
        if (!row.socket || request !in row.permissions || request.key in retiredRequests) return
        val data = request.answer(Instant.now(), row.thread.id, approved, remember, text)
        if (data == null || !client.sendEvent(row.thread.id, data)) {
            change(row.thread.id) { it.copy(error = "確認期限または接続を確認してください。") }
            return
        }
        retiredRequests.add(request.key)
        change(row.thread.id) { it.copy(permissions = it.permissions - request) }
    }

    private var runtimeJob: Job? = null
    private val modelChanges = Mutex()

    // Only the picker calls this. Restoring a draft and editing text never request startup.
    fun selectModel(value: Composer) {
        val room = current.value ?: return
        val choice = value.model?.takeUnless { it.disabled || it.provider == "routing-profile" } ?: return
        runtimeJob?.cancel()
        compose(value)
        scope.launch(start = CoroutineStart.UNDISPATCHED) {
            try {
                archive.rememberModel(choice, value.effort)
                if (!room.thread.local && room.thread.ownerId == client.userId && client.online.value) {
                    modelChanges.withLock {
                        val settings = JSONObject().put("main_route", choice.mainRoute(value.effort))
                        client.send("PUT", "/api/llm/session-settings",
                            JSONObject().put("session_id", room.thread.id).put("settings", settings)).obj().checked()
                    }
                }
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                change(room.thread.id) {
                    if (it.draft.model != choice) it else it.copy(error = "モデルの選択を保存できませんでした。" + description(e))
                }
            }
        }
        if (!choice.activate) return
        fun display(state: String?, error: String? = null) {
            archive.updateRuntime(choice, state, error)
            current.update { active ->
                val model = active?.draft?.model
                if (active == null || model == null || model.provider != choice.provider || model.model != choice.model)
                    active
                else active.copy(draft = active.draft.copy(model = model.copy(runtime = state, runtimeError = error)))
            }
        }
        runtimeJob = scope.launch {
            if (choice.runtime != "ready") display("starting")
            try {
                var field = "start_local_model"
                do {
                    val body = JSONObject().put(field, choice.model)
                    if (!room.thread.local) body.put("session_id", room.thread.id)
                    val result = client.send("PUT", "/api/llm/session-settings", body).obj().checked()
                    val state = result.requiredStr("runtime_state")
                    display(state, result.stringOrNull("runtime_error"))
                    if (state != "starting") break
                    delay(2000)
                    field = "local_model_status"
                } while (true)
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                display(null, (e as? RequestError)?.detail ?: description(e))
            }
        }
    }

    fun compose(value: Composer) {
        val room = current.value ?: return
        if (room.direct && room.state.awaiting) return
        val entry = room.thread
        val next = when {
            !room.direct -> value.copy(direct = null)
            value.text != room.draft.text || value.files != room.draft.files -> value.copy(direct = DirectDraft())
            else -> value.copy(direct = value.direct ?: DirectDraft())
        }
        change(entry.id) { it.copy(draft = next, notice = null) }
        // Queue edits on the archive lock before a direct send can persist its recovery draft.
        scope.launch(start = if (room.direct) CoroutineStart.UNDISPATCHED else CoroutineStart.DEFAULT) {
            try {
                archive.saveDraft(entry, next)
                if (room.unsent) archive.saveUnsent(entry)
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                change(entry.id) { it.copy(error = "端末への下書き保存に失敗しました。") }
            }
        }
    }

    private fun Room.rejectedDraft(pending: List<Pending>): Pending? {
        if (loading || busy || direct || draft.text.isNotEmpty() || draft.files.isNotEmpty() ||
            draft.editId != null || !archive.permits(thread.projectId)) return null
        return pending.firstOrNull {
            it.session == thread.id && it.state == Delivery.DRAFT && it.op == Action.DISPATCH &&
                it.observed != null && it.observed.ownerId == thread.ownerId && it.observed.projectId == thread.projectId
        }
    }

    private suspend fun restoreRejected(item: Pending) {
        val row = current.value ?: return
        if (row.rejectedDraft(outbox.pending.value) != item) return
        val body = item.body
        val command = body.strings("command_capabilities").firstOrNull()?.let { capability ->
            ComposerCommand.entries.find { it.capability == capability && it != ComposerCommand.HELP }
        }
        val restored = row.draft.copy(
            text = command?.let { it.token + " " + item.content } ?: item.content,
            files = item.line().attachments,
            editId = body.stringOrNull("edit_message_id"),
            mentions = body.children("mentions").mapNotNull(ComposerMention::decode),
            includeProject = body.optBoolean("include_project_context"),
        )
        change(item.session) { it.copy(draft = restored, error = item.error) }
        try {
            archive.saveDraft(row.thread, restored)
            outbox.discard(item.request)
        } catch (e: Exception) {
            if (e is CancellationException) throw e
            change(item.session) { it.copy(error = "端末への下書き保存に失敗しました。") }
        }
    }

    fun retryFailed(failedMessageId: String) {
        val row = current.value ?: return
        if (row.loading || row.busy || row.state.awaiting) return
        val inFlight = outbox.pending.value.any {
            it.session == row.thread.id && it.state in setOf(Delivery.QUEUED, Delivery.SENDING, Delivery.UNCERTAIN)
        }
        if (inFlight) return
        val target = retryTargetUserMessage(row.lines, failedMessageId, client.userId, row.thread.isPeopleChat()) ?: return
        send(text = target.text, fromRoom = true, roomFiles = target.attachments)
    }

    fun deleteMessage(messageId: String) {
        val row = current.value ?: return
        val session = row.thread.id
        val remaining = row.lines.filterNot { it.id == messageId }
        change(session) { it.copy(lines = remaining) }
        scope.launch {
            runCatching { archive.saveRows(row.thread, remaining) }
            val success = wire.deleteMessage(session, messageId)
            if (success) {
                refreshRoom()
            } else {
                change(session) { it.copy(error = "削除に失敗しました") }
                refreshRoom()
            }
        }
    }

    fun restoreMessage(messageId: String) {
        val row = current.value ?: return
        scope.launch {
            val success = wire.restoreMessage(row.thread.id, messageId)
            if (success) {
                refreshRoom()
            } else {
                change(row.thread.id) { it.copy(error = "復元に失敗しました") }
            }
        }
    }

    fun send(text: String? = null, intent: IntentSelection? = null, fromRoom: Boolean = false,
             r18: Boolean = false, roomFiles: List<Attachment> = emptyList()) {
        val row = current.value ?: return
        // The room has its own text field. Only model settings are shared with the chat composer.
        val draft = if (fromRoom) Composer(files = roomFiles, model = row.draft.model, effort = row.draft.effort) else row.draft
        val raw = try { intent?.apply(row) ?: (text ?: draft.text).trim() }
            catch (e: DeliveryError) { showError(e.explanation); return }
        // Only an explicit leading command in the typed draft may require a tool.
        // Dictation and direct connections are not parsed for server commands.
        val parsedCommand = if (text == null && !row.direct) composerCommand(draft.text) else null
        var effectiveCommand = parsedCommand
        var effectiveIncludeProject = draft.includeProject
        var effectiveDeepResearch = draft.deepResearch
        val content = when {
            parsedCommand == ComposerCommand.PROJECT -> {
                val rest = raw.drop(parsedCommand.token.length).trimStart()
                if (rest.isEmpty()) {
                    compose(draft.copy(text = "", includeProject = !draft.includeProject))
                    return
                }
                effectiveIncludeProject = true
                effectiveCommand = null
                rest
            }
            parsedCommand == ComposerCommand.RESEARCH -> {
                val rest = raw.drop(parsedCommand.token.length).trimStart()
                if (rest.isEmpty()) {
                    compose(draft.copy(text = "", deepResearch = !draft.deepResearch))
                    return
                }
                effectiveDeepResearch = true
                effectiveCommand = null
                rest
            }
            parsedCommand == ComposerCommand.HELP -> raw
            parsedCommand?.capability != null -> {
                if (draft.text.trim().length == parsedCommand.token.length) {
                    showError("コマンドに続けて処理する内容を入力してください。")
                    return
                }
                raw.drop(parsedCommand.token.length).trimStart()
            }
            else -> raw
        }
        val thread = row.thread
        if (!archive.permits(thread.projectId) || (content.isEmpty() && draft.files.isEmpty()) ||
            row.loading || row.busy || !outbox.ready.value || thread.ownerId.isBlank()) return
        if (content.length > 131072) { showError("一度に送れる文字数を超えています。"); return }
        if (row.direct) { directSend(row, content); return }
        if (syncingOriginal(thread.id)) { showError("履歴の同期が完了するまでこの会話は編集できません。"); return }
        if (effectiveDeepResearch && text == null) {
            if (draft.files.isNotEmpty()) {
                showError("Deep Research ではファイルを添付できません。")
                return
            }
            if (content.length < 3 || content.length > 2000) {
                showError("Deep Research のクエリは 3〜2000 文字で入力してください。")
                return
            }
            if (!client.online.value) {
                showError("Deep Research はオンライン時に実行できます。")
                return
            }
            sendDeepResearch(row, content, effectiveIncludeProject)
            return
        }
        if (!thread.isPeopleChat() && (draft.model == null || draft.model.disabled || draft.model.provider == "routing-profile")) {
            showError(if (draft.model == null) "応答するモデルを選択してください。" else "このモデルは使えません。別のモデルを選択してください。")
            return
        }
        val pending = outbox.pending.value.filter { it.session == thread.id }
        val mentions = if (text == null) retainedMentions(content, draft.mentions) else emptyList()
        try {
            val creation = if (thread.local && pending.none { it.op == Action.PROMOTE }) {
                Pending.promotion(thread, row.lines, draft.model?.mainRoute(draft.effort))
            } else emptyList()
            val agentChange = pending.lastOrNull { it.op == Action.BIND }
            val destination = if (agentChange == null) thread else thread.copy(
                agentId = agentChange.body.stringOrNull("agent_id"), implicit = false)
            val request = Pending.dispatch(destination, content, draft.model?.snapshot(draft.effort),
                draft.files, draft.editId, row.state.run, effectiveIncludeProject, actor = client.userId,
                command = effectiveCommand, mentions = mentions, companion = fromRoom, companionR18 = r18)
            outbox.stage(creation + request)
            if (thread.local && row.lines.isEmpty()) {
                scope.launch { archive.markNoGreeting(thread.id) }
            }
            if (row.unsent) {
                // The staged promotion owns creation now, keyed by this
                // thread id, so retries reuse it instead of creating a
                // second session. The draft slot is consumed.
                change(thread.id) { it.copy(unsent = false) }
                scope.launch { runCatching { archive.clearUnsent(thread.id) } }
            }
            if (text == null) compose(draft.cleared())
            change(thread.id) { it.copy(error = null, notice = null) }
        } catch (e: Exception) {
            showError(description(e))
        }
    }

    private fun sendDeepResearch(row: Room, query: String, includeProject: Boolean) {
        val originalThread = row.thread
        val requestId = id()
        val msgId = id()
        compose(row.draft.cleared())
        change(originalThread.id) {
            it.copy(error = null, notice = null, state = it.state.started(requestId, "Deep Research を開始しています…"))
        }
        scope.launch {
            var activeId = originalThread.id
            try {
                val targetThread = if (originalThread.local) {
                    val create = JSONObject().put("character_name", originalThread.character)
                        .ifPresent("project_id", originalThread.projectId)
                        .ifPresent("agent_id", originalThread.explicitAgent)
                    if (row.lines.isEmpty()) create.put("initial_greeting", false)
                    val res = client.send("PUT", "/api/conversations/client/" + segment(originalThread.id), create).obj().checked()
                    val remote = Thread.decode(res.getJSONObject("session")).copy(mode = originalThread.mode)
                    if (row.lines.isEmpty()) archive.markNoGreeting(remote.id)
                    if (row.unsent) runCatching { archive.clearUnsent(originalThread.id) }
                    archive.remember(remote)
                    archive.remove(originalThread.id)
                    activeId = remote.id
                    change(originalThread.id) { it.copy(thread = remote, unsent = false) }
                    watch(remote.id)
                    remote
                } else originalThread
                client.send("POST", threadPath(targetThread.id) + "/messages", JSONObject()
                    .put("role", "user").put("content", query).put("client_message_id", msgId)).obj().checked()
                val jobBody = JSONObject()
                    .put("query", query)
                    .put("client_request_id", requestId)
                    .put("session_id", targetThread.id)
                    .ifPresent("project_id", targetThread.projectId)
                    .put("include_local_knowledge", includeProject)
                    .put("engines", JSONArray().put("searxng"))
                    .put("mode", "detailed")
                    .put("strategy", "imozuru")
                    .put("max_iterations", 3)
                    .put("questions_per_iteration", 3)
                    .put("max_results_per_query", 5)
                val jobRes = client.send("POST", "/api/deep-research/jobs", jobBody).obj().checked()
                val jobId = jobRes.optJSONObject("job")?.stringOrNull("id") ?: jobRes.requiredStr("job_id")
                change(activeId) { it.copy(state = it.state.started(requestId, "Deep Research を実行中…")) }
                var status = "running"
                var errorMessage: String? = null
                repeat(300) {
                    delay(2000)
                    val poll = client.get("/api/deep-research/jobs/" + segment(jobId)).obj().checked()
                    val job = poll.optJSONObject("job") ?: poll
                    status = job.textValue("status").ifBlank { "running" }
                    val progressMsg = job.stringOrNull("progress_message") ?: job.stringOrNull("current_step")
                    if (!progressMsg.isNullOrBlank()) {
                        change(activeId) { it.copy(state = it.state.started(requestId, progressMsg)) }
                    }
                    if (status in setOf("completed", "failed", "cancelled")) {
                        errorMessage = job.stringOrNull("error")
                        return@repeat
                    }
                }
                if (status == "completed") {
                    client.send("POST", "/api/deep-research/jobs/" + segment(jobId) + "/publish", JSONObject()
                        .put("session_id", targetThread.id).put("client_request_id", requestId)).obj().checked()
                    change(activeId) { it.copy(state = it.state.retire()) }
                    refreshRoom()
                } else {
                    change(activeId) {
                        it.copy(state = it.state.retire(),
                            error = errorMessage ?: "Deep Research が完了しませんでした（$status）。")
                    }
                    refreshRoom()
                }
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                change(activeId) { it.copy(state = it.state.retire(), error = description(e)) }
            }
        }
    }

    private fun syncingOriginal(session: String) = outbox.pending.value.any { it.sourceSession == session }
    private suspend fun onAccepted(event: Accepted) {
        val step = event.step
        if (step.op == Action.PROMOTE) {
            val created = event.updated ?: throw ProtocolError()
            // The new session stays in the mode its draft was written in.
            val target = created.copy(mode = created.mode ?: current.value?.takeIf { it.thread.id == step.session }?.thread?.mode
                ?: step.observed?.mode)
            val draft = current.value?.takeIf { it.thread.id == step.session }?.draft
                ?: step.observed?.let { archive.draft(it) }
            if (draft != null) archive.saveDraft(target, draft)
            // Syncing an existing local history merges the server greeting
            // ahead of the local lines. A first-send draft has no local
            // lines and its creation suppresses the greeting, so nothing is
            // inserted before the user's first message.
            val localLines = current.value?.takeIf { it.thread.id == step.session }?.lines
                ?: archive.rows(step.session).orEmpty()
            if (localLines.isEmpty()) archive.markNoGreeting(target.id)
            val serverLines = if (localLines.isEmpty()) emptyList()
                else runCatching { wire.history(target.id) }.getOrDefault(emptyList())
            if (current.value?.thread?.id == step.session) {
                change(step.session) { row ->
                    row.copy(thread = target, offline = false, error = null,
                        lines = row.lines.fold(serverLines, ::mergeLine))
                }
                watch(target.id)
            }
            if (serverLines.isNotEmpty()) {
                val existing = archive.rows(step.session).orEmpty()
                archive.saveRows(target, existing.fold(serverLines, ::mergeLine))
            }
            archive.remember(target)
            if (!syncingOriginal(step.session)) archive.remove(step.session)
            return
        }
        if (step.op == Action.VERIFY_IMPORT) {
            val source = step.sourceSession ?: throw ProtocolError()
            val original = archive.rows(source)
            if (original != null) {
                confirmImport(original, event.lines, client.userId)
                archive.saveRows(event.updated ?: throw ProtocolError(), event.lines)
                archive.remove(source)
                if (current.value?.thread?.id == source) open(step.session)
            }
            if (current.value?.thread?.id == step.session) refreshRoom()
            return
        }
        val session = step.session
        val selected = current.value?.takeIf { it.thread.id == session }
        val thread = event.updated?.let { it.copy(mode = it.mode ?: selected?.thread?.mode) } ?: selected?.thread
            ?: archive.index.value.threads.find { it.id == session } ?: step.observed ?: throw ProtocolError()
        val lines = event.lines.fold(selected?.lines ?: archive.rows(session).orEmpty(), ::mergeLine)
        change(session) {
            it.copy(thread = thread, lines = lines,
                state = if (event.generating) it.state.started(event.run, "応答を待機中") else it.state,
                error = null, notice = event.notice, offline = false)
        }
        if (selected != null && step.op != Action.IMPORT) refreshRoom()
        archive.saveRows(thread, lines)
        archive.remember(thread.copy(updated = step.time), lines)
    }

    fun stop() {
        val row = current.value ?: return
        if (row.direct) { directJob?.cancel(); return }
        runInRoom { active ->
            if (!wire.stop(active.thread.id, active.state.run)) {
                throw DeliveryError("応答の停止を確認できません。再読み込みしてください。")
            }
            change(active.thread.id) { it.copy(state = it.state.retire()) }
            refreshRoom()
        }
    }

    fun showError(text: String?) {
        current.value?.let { row -> change(row.thread.id) { it.copy(error = text) } }
    }

    private fun runInRoom(work: suspend (Room) -> Unit) {
        val selected = current.value ?: return
        if (selected.loading || selected.busy) return
        val key = selected.thread.id
        val token = epoch
        change(key) { it.copy(busy = true, error = null) }
        scope.launch(UploadProgress { percent -> change(key) { it.copy(uploadPercent = percent) } }) {
            try { work(selected) } catch (e: Exception) {
                if (e is CancellationException) throw e
                if (epoch == token) change(key) { it.copy(error = description(e)) }
            } finally {
                if (epoch == token) change(key) { it.copy(busy = false) }
            }
        }
    }

    fun attach(uri: Uri) = attach(listOf(uri))

    fun attach(uris: List<Uri>) = runInRoom { active ->
        if (active.draft.files.size + uris.size > 8) throw DeliveryError("添付は会話ごとに 8 件までです。")
        val session = active.thread.id
        val project = active.thread.projectId
        for (uri in uris) {
            val file = uploadAttachment(uri, project)
            if (!archive.permits(project)) throw RequestError(403)
            val row = current.value?.takeIf { it.thread.id == session && it.thread.projectId == project && !it.loading }
            if (row != null) {
                compose(row.draft.copy(files = row.draft.files + file))
            } else {
                // A tab change must not redirect an upload into the newly selected conversation.
                val draft = archive.draft(active.thread)
                archive.saveDraft(active.thread, draft.copy(files = draft.files + file))
            }
        }
    }

    suspend fun uploadAttachment(uri: Uri, project: String?): Attachment {
        val path = if (project != null) "/api/projects/" + segment(project) + "/files/upload" else "/api/user/attachments"
        val query = if (project == null) emptyMap() else mapOf("overwrite" to "false")
        val result = client.upload(path, uri, "file", query = query).obj().checked()
        val key = result.requiredStr("path")
        val name = result.stringOrNull("name") ?: key.substringAfterLast('/').substringAfterLast('\\')
        val bytes = (result.opt("size") as? Number ?: result.opt("size_bytes") as? Number)?.toLong()
        val file = Attachment(name, key, result.stringOrNull("mime_type"), bytes, project != null)
        file.dispatch(client.userId, project)
        return file
    }

    fun bind(agent: String?) {
        val selected = current.value ?: return
        if (selected.unsent) {
            // Held locally until the first send creates the session with it.
            val thread = selected.thread.copy(agentId = agent, implicit = false)
            change(thread.id) { it.copy(thread = thread) }
            scope.launch {
                runCatching { archive.saveUnsent(thread) }
                runCatching { rememberSelection(client) { it.copy(agentId = agent, hasAgent = true) } }
            }
            return
        }
        if (!outbox.ready.value || selected.thread.local || selected.state.awaiting ||
            outbox.pending.value.any { it.session == selected.thread.id }) return
        outbox.stage(listOf(Pending.binding(selected.thread, agent)))
        scope.launch {
            runCatching { rememberSelection(client) { it.copy(agentId = agent, hasAgent = true) } }
        }
    }

    suspend fun agents(): List<Agent> {
        val row = current.value ?: return emptyList()
        val target = row.thread
        val query = mutableMapOf<String, String>()
        if (!target.local) query["session_id"] = target.id
        target.projectId?.let { query["project_id"] = it }
        return Agent.read(client.get("/api/conversation-agents", query, cache = true).obj())
    }

    fun update(fields: JSONObject) = runInRoom { selected ->
        val before = selected.thread
        if (selected.state.awaiting) throw DeliveryError("応答が完了してから変更してください。")
        val updated = archive.mutate(before, fields).let { it.copy(mode = it.mode ?: before.mode) }
        val newDraft = if (before.projectId == updated.projectId) selected.draft
            else selected.draft.copy(files = emptyList(), includeProject = false)
        change(before.id) { it.copy(thread = updated, draft = newDraft) }
        archive.saveDraft(updated, newDraft)
        if (selected.unsent) archive.saveUnsent(updated) else archive.remember(updated)
        // An explicit character change is reused by the next new conversation.
        if (fields.has("character_name"))
            runCatching { rememberSelection(client) { it.copy(character = updated.character) } }
    }

    fun mute() = runInRoom { selected ->
        val result = client.send("PUT", threadPath(selected.thread.id) + "/notification-mute",
            JSONObject().put("muted", selected.muted != true)).obj().checked()
        change(selected.thread.id) { it.copy(muted = result.getBoolean("muted")) }
    }

    fun switchBranch(messageId: String, index: Int) = runInRoom { selected ->
        client.send("POST", threadPath(selected.thread.id) + "/messages/" + segment(messageId) + "/switch-branch",
            JSONObject().put("branch_index", index)).obj().checked()
        refreshRoom()
    }

    fun invite(users: List<String>) = runInRoom { selected ->
        client.send("POST", threadPath(selected.thread.id) + "/participants/users",
            JSONObject().put("user_ids", JSONArray(users))).obj().checked()
        refreshRoom()
    }

    fun updateWorkRule(updated: WorkRuleProposal) {
        val room = current.value ?: return
        val nextLines = room.lines.updateWorkRule(updated)
        if (nextLines === room.lines) return
        change(room.thread.id) { it.copy(lines = nextLines) }
        val thread = room.thread
        scope.launch {
            runCatching { archive.saveRows(thread, nextLines) }
        }
    }

    fun direct(enabled: Boolean) {
        val row = current.value ?: return
        if (!row.thread.local || row.state.awaiting || outbox.pending.value.any { it.session == row.thread.id || it.sourceSession == row.thread.id }) return
        // Keep the mode's draft slot until the first complete local exchange.
        change(row.thread.id) { it.copy(direct = enabled, error = null) }
        compose(row.draft)
    }

    private fun directSend(row: Room, content: String) {
        if (row.state.awaiting) return
        val session = row.thread.id
        if (!row.thread.local || row.draft.editId != null) {
            showError("この会話では直接接続を利用できません。")
            return
        }
        val token = id()
        val history = row.lines + Line(id(), "user", content, Instant.now().toString(), token, client.username, client.userId,
            attachments = row.draft.files)
        val pending = row.draft.copy(direct = DirectDraft(token, "前回の直接送信の結果を確認できません。再送前に確認してください。"))
        change(session) { it.copy(lines = history, draft = row.draft.cleared(), error = null,
            state = Inference(run = token, awaiting = true, status = "直接接続で応答を待機中")) }
        directJob = scope.launch(start = CoroutineStart.UNDISPATCHED) {
            val rows = try {
                archive.saveDraft(row.thread, pending)
                val character = if (row.thread.character.isBlank()) Character("", "アシスタント", "")
                else archive.index.value.characters.firstOrNull { it.slug == row.thread.character }
                    ?: throw DeliveryError("選択したキャラクターの情報を端末で取得できません。")
                val response = replyDirect(client, row.thread, character, history)
                if (current.value?.state?.run != token) return@launch
                // Commit the pair together. A failed prompt must never enter later history twice.
                (history + response).also { archive.saveRows(row.thread, it) }
            } catch (e: Exception) {
                val reason = if (e is CancellationException) "直接送信を中止しました。" else description(e)
                val failed = pending.copy(direct = DirectDraft(token, reason))
                if (current.value?.state?.run == token) {
                    change(session) { it.copy(lines = row.lines, state = it.state.retire(), error = reason, draft = failed) }
                    persistDirectDraft(row.thread, failed)
                }
                if (e is CancellationException) throw e
                return@launch
            }
            if (current.value?.state?.run != token) return@launch
            val cleared = pending.cleared()
            // The exchange is durable. Finish indexing before allowing another send or mode switch.
            withContext(NonCancellable) {
                persistDirectDraft(row.thread, cleared)
                try {
                    archive.remember(row.thread.copy(count = rows.size, updated = rows.last().time), rows)
                    if (row.unsent) archive.clearUnsent(session)
                } catch (e: Exception) {
                    if (e is CancellationException) throw e
                    change(session) { it.copy(error = "応答は保存済みです。履歴の一覧を更新できませんでした。") }
                }
                if (current.value?.state?.run == token) {
                    change(session) { it.copy(lines = rows, draft = cleared, state = it.state.retire(), unsent = false) }
                }
            }
        }
    }

    private fun persistDirectDraft(thread: Thread, draft: Composer) {
        scope.launch(start = CoroutineStart.UNDISPATCHED) {
            try { archive.saveDraft(thread, draft) } catch (e: Exception) {
                if (e is CancellationException) throw e
                change(thread.id) { it.copy(error = "直接接続の下書きを更新できません。端末の空き容量を確認してください。") }
            }
        }
    }
}

package com.aoitalk.mobile.chat

import android.net.Uri
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.ItemRow
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.WorkspaceHeaderActions
import com.aoitalk.mobile.character.CharacterMemoryScreen
import com.aoitalk.mobile.followProject
import com.aoitalk.mobile.stringOrNull
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.drop
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import org.json.JSONObject

@Composable
internal fun RoomScreen(
    client: MobileClient,
    chat: Conversations,
    room: Room,
    index: ChatIndex,
    onOpenDrawer: (Boolean) -> Unit = {},
    onNavigate: (String) -> Unit = {},
) {
    WorkspaceHeaderActions(items = emptyList(), hideHeader = true)
    val thread = room.thread
    val draft = room.draft
    val online by client.online.collectAsStateWithLifecycle()
    val workspaceProject by client.projectId.collectAsStateWithLifecycle()
    val queue by chat.outbox.pending.collectAsStateWithLifecycle()
    val ready by chat.outbox.ready.collectAsStateWithLifecycle()
    val storageError by chat.outbox.warning.collectAsStateWithLifecycle()
    val pending = queue.filter { it.session == thread.id }
    val editable = !room.state.awaiting && !room.loading && !room.busy && pending.isEmpty()
    val chosenMode by chat.mode.collectAsStateWithLifecycle()
    // キャラクターモードは会話だけを扱い、作業用の機能（ツール・コマンド・Project・担当エージェント・AoiDots）を出さない。
    val roomMode = index.modeOf(thread)
    val characterMode = roomMode == ChatMode.CHARACTER
    val modeCharacters = remember(index.characters, roomMode) { index.characters.forMode(roomMode) }
    val avatarSlug = room.avatarSlug()
    val personRecord = index.characters.find { it.slug == avatarSlug }
    val person = personRecord?.display ?: thread.character
    // Replies carry the character's management name or slug; show the profile name.
    val shownLines = remember(room.lines, index.characters) {
        room.lines.map { line ->
            val record = if (line.role == "assistant") index.characters.find {
                it.slug == line.author || it.name == line.author
            } else null
            if (record != null && record.display != line.author) line.copy(author = record.display) else line
        }
    }
    val appearance by LocalAppearance.current.state.collectAsStateWithLifecycle()
    var voiceState by remember { mutableStateOf("idle") }
    var voiceOpen by remember { mutableStateOf(false) }
    var avatar by remember { mutableStateOf<String?>(null) }
    val intent = remember(thread.id, thread.projectId, draft.text) { DraftIntent(thread, draft.text) }
    val project = thread.projectId?.let { "プロジェクト " + (index.projects[it] ?: it) } ?: "プロジェクトなし"
    var section by remember { mutableStateOf("") }
    
    // People store for group chat avatars and name styling (shared with WebSocket chat.person updates)
    val peopleState by chat.peopleStore.state.collectAsStateWithLifecycle()
    LaunchedEffect(thread.id, thread.group) {
        if (thread.group && !thread.local) chat.peopleStore.load(thread.id)
    }
    var deletedUndoId by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(deletedUndoId) {
        if (deletedUndoId != null) {
            kotlinx.coroutines.delay(5000L)
            deletedUndoId = null
        }
    }
    // The header and the open conversation keep the same project: an opened conversation moves the
    // header, and a choice in the header moves an empty conversation or starts a new one.
    val latest by rememberUpdatedState(room)
    LaunchedEffect(client, thread.id, thread.projectId, characterMode) {
        if (characterMode) return@LaunchedEffect
        // Attachments of a draft are stored in its project, so such a draft keeps it.
        val follows = latest.unsent && latest.draft.files.isEmpty()
        if (!follows) client.followProject(thread.projectId)
        client.projectId.drop(if (follows) 0 else 1).collect { picked ->
            if (picked == thread.projectId) return@collect
            snapshotFlow { latest.loading || latest.busy }.first { !it }
            if (latest.unsent) chat.update(JSONObject().put("project_id", picked.orEmpty()))
            else chat.ensureDraft(forceNew = true)
        }
    }
    val close = { section = "" }
    var selected by remember { mutableStateOf<Line?>(null) }
    var pickTarget by remember { mutableStateOf<String?>(null) }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri: Uri? ->
        if (uri != null && pickTarget == thread.id) chat.attach(uri)
        pickTarget = null
    }
    val context = LocalContext.current
    val localTts = remember(context) { com.aoitalk.mobile.tts.LocalTtsManager.get(context) }
    val localTtsState by localTts.state.collectAsStateWithLifecycle()
    var lastStreamRun by remember(thread.id) { mutableStateOf<String?>(null) }
    var lastStreamText by remember(thread.id) { mutableStateOf("") }
    DisposableEffect(thread.id) {
        onDispose { localTts.stop() }
    }
    LaunchedEffect(
        thread.id,
        room.state.run,
        room.state.stream,
        room.state.awaiting,
        localTtsState.installed,
        localTtsState.settings.autoRead,
    ) {
        if (!localTtsState.installed || !localTtsState.settings.autoRead) {
            lastStreamRun = null
            lastStreamText = ""
            return@LaunchedEffect
        }
        val currentRun = room.state.run ?: if (room.state.awaiting) "stream-${thread.id}" else null
        if (room.state.awaiting && currentRun != null) {
            lastStreamRun = currentRun
            lastStreamText = room.state.stream
            if (room.state.stream.isNotEmpty()) {
                localTts.onStreamUpdate(currentRun, room.state.stream, avatarSlug)
            }
        } else if (!room.state.awaiting && lastStreamRun != null) {
            val finishedRun = lastStreamRun!!
            val finalText = lastStreamText.ifBlank {
                shownLines.lastOrNull { it.role == "assistant" }?.text.orEmpty()
            }
            if (finalText.isNotEmpty()) {
                localTts.onStreamEnd(finishedRun, finalText, avatarSlug)
            }
            lastStreamRun = null
            lastStreamText = ""
        }
    }
    val remote = !thread.local
    if (remote && !room.loading && thread.group) com.aoitalk.mobile.notifications.RoomNotifications(client, thread)
    var talking by remember(thread.id) { mutableStateOf(false) }
    var agents by remember(thread.id, thread.projectId) { mutableStateOf<List<Agent>?>(null) }
    var agentsError by remember(thread.id, thread.projectId) { mutableStateOf<String?>(null) }
    var agentsLoading by remember(thread.id, thread.projectId) { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    fun loadAgents() {
        if (agentsLoading) return
        agentsLoading = true
        agentsError = null
        scope.launch {
            try { agents = chat.agents() }
            catch (e: Exception) {
                if (e is CancellationException) throw e
                agentsError = "Agent 一覧を取得できません。"
            } finally { agentsLoading = false }
        }
    }
    LaunchedEffect(thread.id, thread.projectId, thread.agentId, online) {
        if ((remote || room.unsent) && online && thread.agentId != null && agents == null && !characterMode) loadAgents()
    }
    val agentName = agents?.firstOrNull { it.id == thread.agentId }?.label
    val sending = ready && !room.loading && !room.busy && thread.ownerId.isNotBlank() && !appearance.busy
    // A long wait must read as progress, not as a frozen "sending" state.
    var nowMillis by remember { mutableLongStateOf(System.currentTimeMillis()) }
    LaunchedEffect(room.state.awaiting) {
        while (room.state.awaiting) {
            nowMillis = System.currentTimeMillis()
            delay(1_000)
        }
    }
    val statusLabel = if (room.state.awaiting && room.state.startedAt > 0) {
        val seconds = ((nowMillis - room.state.startedAt) / 1000).coerceAtLeast(0)
        room.state.status + "（" + seconds + "秒）"
    } else room.state.status
    val mayUseMemory = remote && thread.ownerId == client.userId && thread.appId == null
    // Pages the sidebar opens for a conversation (group, context, direct).
    val screens = com.aoitalk.mobile.LocalFilesState.current
    LaunchedEffect(screens?.roomRequest, thread.id, room.loading) {
        val request = screens?.roomRequest ?: return@LaunchedEffect
        if (request.first != null && request.first != thread.id) return@LaunchedEffect
        if (room.loading) return@LaunchedEffect
        screens.roomRequest = null
        section = request.second
    }
    val companionSlug = remember(index.characters) { companionVoiceSlug(index.characters) }
    // One selector covers agent and character: picking 鳴花ヒメ also opens her room.
    fun pick(id: String) {
        if (id != COMPANION_ROOM) chat.chooseCharacter(id)
        if (id == COMPANION_ROOM || id == companionSlug &&
            findCharacter(index.characters, id)?.type == ROLEPLAY) chat.openCompanion()
    }
    fun requestPick(id: String) {
        val next = findCharacter(index.characters, id)?.let { ChatMode.ofKind(it.type) }
        if (next != null && next != roomMode && (draft.text.isNotBlank() || draft.files.isNotEmpty())) {
            section = "character:$id"
        } else pick(id)
    }
    if (section == "appearance") {
        Column(Modifier.fillMaxSize()) {
            Row(Modifier.fillMaxWidth().padding(start = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                Heading("チャットの設定", Modifier.weight(1f))
                TextButton(close) { Text("会話に戻る") }
            }
            ChatAppearanceScreen(client, close)
        }
        return
    }
    if (section == "rig" && personRecord?.id != null) {
        CharacterRigScreen(client, personRecord.id, personRecord.slug, close)
        return
    }
    if (section == "outfit" && mayUseMemory) {
        SceneStatePage(client, thread.id, close)
        return
    }
    if (section == "characterContext" && mayUseMemory) {
        ContextPage(client, thread.id, draft.text, close)
        return
    }
    if (section == "characterMemory" && mayUseMemory) {
        CharacterMemoryScreen(client, thread.id, thread.character.takeUnless { thread.group },
            onMessage = { session, message -> close(); chat.open(session, message) }, close = close)
        return
    }
    fun confirmText() {
        if (!room.direct && !thread.isPeopleChat() && draft.model == null && !draft.deepResearch &&
            composerCommand(draft.text) == null) {
            section = "models"
            return
        }
        if (draft.text.isNotBlank() && appearance.settings?.intent == true && !room.direct && !characterMode &&
            composerCommand(draft.text) != ComposerCommand.MASKING) {
            if (online) section = "intent"
            else chat.showError("意図の確認には接続が必要です。本文は端末に保持しています。")
        } else chat.send()
    }
    fun submit() {
        if (thread.local && !room.unsent && !room.direct && room.lines.isNotEmpty() && pending.isEmpty()) section = "publish"
        else confirmText()
    }
    LaunchedEffect(thread.id, room.state.awaiting, room.socket, online) {
        while (online && room.state.awaiting && !room.socket && remote) {
            delay(5_000)
            chat.refreshRoom()
        }
    }
    BackHandler(section.isNotBlank()) { close() }
    Box(Modifier.fillMaxSize()) {
    Column(Modifier.fillMaxSize()) {
        Surface(color = MaterialTheme.colorScheme.surface) {
        Column {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            // No back button and no pencil: the conversation list is the
            // sidebar, and the title itself is the rename entry point.
            IconButton({ onOpenDrawer(false) }, Modifier.semantics { contentDescription = "会話一覧を開く" }) {
                ChatGlyph("menu")
            }
            Text(thread.label, Modifier.weight(1f).combinedClickable(
                enabled = editable,
                onClickLabel = "会話名を編集", onClick = { section = "title" },
                onLongClickLabel = "会話名を編集", onLongClick = { section = "title" },
            ).padding(vertical = 10.dp), style = MaterialTheme.typography.titleMedium,
                maxLines = 1, overflow = TextOverflow.Ellipsis)
            if (opensInRoom(thread, index.characters)) {
                TextButton(chat::openCompanion, enabled = !room.loading) { Text("部屋") }
            }
            IconButton({ chat.ensureDraft(forceNew = true) },
                Modifier.semantics { contentDescription = "新しい会話" }) {
                ChatGlyph("plus")
            }
            if (!characterMode && localChat.current.desk != null) IconButton({ onNavigate("dots") }, Modifier.semantics { contentDescription = "AoiDots" }) {
                CompositionLocalProvider(LocalContentColor provides deskBlue()) { com.aoitalk.mobile.Mark("dots") }
            }
            IconButton({ onNavigate("sync") },
                Modifier.semantics { contentDescription = if (online) "同期状況" else "オフライン" }) {
                com.aoitalk.mobile.Mark(if (online) "cloud" else "offline")
            }
            Actions(enabled = !room.busy, compact = true) { hide ->
                MenuAction("会話名を変更", hide, editable) { section = "title" }
                if (!room.unsent && !room.direct && !characterMode)
                    MenuAction("所属プロジェクト　" + project.removePrefix("プロジェクト "), hide, editable) { section = "project" }
                if ((remote || room.unsent) && !room.direct && !thread.group && !characterMode) {
                    val assignment = when {
                        thread.implicit -> "既定"
                        thread.explicitAgent != null -> "指定中・" + (agentName ?: thread.explicitAgent)
                        else -> "なし"
                    }
                    MenuAction("担当エージェント　$assignment", hide, editable) { section = "agent" }
                }
                // Only this conversation's own items. ID, fork, context
                // and direct connection are on the sidebar's long-press; new
                // group, search and settings are in the sidebar; sync is the icon.
                if (remote && room.muted != null) MenuAction(
                    if (room.muted) "✓ 通知をミュート中" else "通知をミュート", hide, online && !room.busy,
                ) { chat.mute() }
                if (remote && thread.group) MenuAction("ユーザーを招待", hide, online && editable) { section = "invite" }
                if (room.direct) MenuAction("サーバー経由に戻す", hide, editable) { chat.direct(false) }
                if (mayUseMemory) MenuAction(if (characterMode) "記憶と状態" else "キャラクターの記憶", hide, online) {
                    section = "characterMemory"
                }
                // Outfit and scene belong to a character; an agent conversation has neither.
                if (mayUseMemory && characterMode) MenuAction("衣装と状態", hide, online) { section = "outfit" }
                if (mayUseMemory && characterMode) MenuAction("文脈の管理", hide, online && editable) { section = "characterContext" }
                if (personRecord?.id != null) MenuAction("アバターと再生設定", hide) { section = "rig" }
            }
        }
        Row(
            Modifier.fillMaxWidth().padding(start = 12.dp, end = 12.dp, top = 0.dp, bottom = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            ChatModePicker(roomMode, enabled = room.canSwitchMode, change = chat::switchMode)
            // エージェントモードではキャラクター選択行を出さない。キャラクターモード側のみ表示する。
            if (characterMode && thread.group) Text(
                thread.groupCharacters.joinToString("、") { slug -> findCharacter(index.characters, slug)?.name ?: slug },
                Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium, maxLines = 2, overflow = TextOverflow.Ellipsis)
            else if (characterMode) {
                val speaker = if (personRecord?.type != ROLEPLAY) "" else person
                ChoiceSelector(
                    speaker.ifBlank { "キャラクターを選択" }, "キャラクターを選択。現在は" + speaker.ifBlank { "未選択" },
                    editable, Modifier.weight(1f, fill = false),
                    choices = remember(index.characters) { characterChoices(index.characters) },
                    selectedId = thread.character,
                    client = client,
                    showLeadingAvatar = true,
                    panelTitle = "キャラクターを選択",
                    searchPlaceholder = "キャラクターを検索",
                    notice = when (index.catalog) {
                        Catalog.LOADING -> "キャラクターを読み込み中…"
                        Catalog.FAILED -> "キャラクター一覧を取得できません。"
                        else -> null
                    },
                    noticeRetry = if (index.catalog == Catalog.FAILED) ({ chat.archive.loadCharacters(force = true) }) else null,
                    onOpen = { chat.archive.loadCharacters() },
                ) { requestPick(it) }
            }
            if (section == "agent") {
                ChoiceSelector(
                    "担当エージェント", "担当エージェント",
                    editable, dialogDismiss = close,
                    choices = listOf(Choice("", "担当なし")) + agents.orEmpty()
                        .map { Choice(it.id, it.label, detail = "版 " + it.version) },
                    selectedId = if (thread.implicit) null else thread.explicitAgent.orEmpty(),
                    loading = agentsLoading && agents == null,
                    error = agentsError,
                    panelTitle = "担当エージェントを選択",
                    onOpen = { if (agents == null) loadAgents() },
                    onRetry = ::loadAgents,
                ) { chat.bind(it.takeIf(String::isNotBlank)) }
            }
        }
        }
        }
        if (room.loading || room.busy || room.uploadPercent != null)
            com.aoitalk.mobile.TransferStatus(room.uploadPercent)
        if (!room.direct) Notice(draft.model?.runtimeError)
        Notice(room.error, if (remote) ({ chat.open(thread.id) }) else ({ chat.showError(null) }),
            if (remote) "再取得" else "閉じる")
        Notice(room.notice ?: if (room.offline) "オフライン" else null, error = false)
        Notice(storageError, { chat.outbox.retryStorage() })
        if (characterMode && room.unsent && modeCharacters.isEmpty() && index.catalog == Catalog.LOADED) Notice(
            "ロールプレイ用キャラクターなし",
            error = false)
        // 保存分の一覧が使える間は帯を出さない（切断は上の表示で分かり、選択を開くと取り直す）。
        if (characterMode && modeCharacters.isEmpty() && index.catalog == Catalog.FAILED)
            Notice("キャラクター一覧を取得できません。", { chat.archive.loadCharacters(force = true) })
        Notice(index.error?.takeUnless { index.offline }, { chat.archive.refresh(force = true) })
        PermissionStrip(room.permissions, room.socket, chat::permission)
        val streams = if (room.state.stream.isBlank()) emptyMap() else mapOf((room.state.run ?: "current") to room.state.stream)
        ConversationStage(client, room, personRecord?.id, appearance.settings, voiceState,
            Modifier.weight(1f).fillMaxWidth(), onAvatar = { avatar = it }) {
            val canRetryFailed = !room.loading && !room.busy && !room.state.awaiting &&
                pending.none { it.state in setOf(Delivery.QUEUED, Delivery.SENDING, Delivery.UNCERTAIN) }
            val peopleChat = thread.isPeopleChat()
            Feed(
                Modifier.fillMaxSize(), shownLines, pending.filter {
                    it.op !in setOf(Action.IMPORT, Action.VERIFY_IMPORT, Action.PROMOTE) || it.error != null
                }, chat.outbox, client.username, person, streams,
                if (room.loading) "会話を読み込み中" else statusLabel, room.focusMessage,
                group = thread.group, peopleChat = peopleChat, threadId = thread.id, client = client,
                local = thread.local, projectId = thread.projectId,
                remote = remote,
                onRetryFailed = { chat.retryFailed(it.id) },
                retryEnabled = canRetryFailed,
                reactions = chat.reactions,
                peopleState = peopleState,
                onDeleteMessage = { id ->
                    chat.deleteMessage(id)
                    deletedUndoId = id
                },
                actions = { line ->
                    if (!characterMode && line.workRuleProposals.isNotEmpty()) {
                        Column(
                            Modifier.fillMaxWidth().padding(top = 6.dp),
                            verticalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            line.workRuleProposals.forEach { proposal ->
                                key(proposal.proposalId) {
                                    WorkRuleCard(
                                        proposal = proposal,
                                        client = client,
                                        online = online,
                                        onUpdated = chat::updateWorkRule,
                                    )
                                }
                            }
                        }
                    }
                    if (!room.loading && line.branches > 1 && remote) {
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.End) {
                            if (line.branches > 1) {
                                IconButton({ chat.switchBranch(line.id, line.branchIndex - 1) },
                                    enabled = online && editable && line.branchIndex > 0,
                                    modifier = Modifier.semantics { contentDescription = "前の分岐" }) { Text("‹") }
                                TextButton({ selected = line; section = "branch" }, enabled = online && editable) {
                                    Text((line.branchIndex + 1).toString() + " / " + line.branches)
                                }
                                IconButton({ chat.switchBranch(line.id, line.branchIndex + 1) },
                                    enabled = online && editable && line.branchIndex + 1 < line.branches,
                                    modifier = Modifier.semantics { contentDescription = "次の分岐" }) { Text("›") }
                            }
                        }
                    }
                },
                messageTools = { line, hide ->
                    if (!room.loading) {
                        if (localTtsState.installed && line.role == "assistant" && line.text.isNotBlank()) {
                            val readingThis = localTtsState.activeMessageId == line.id &&
                                (localTtsState.speaking || localTtsState.synthesizing)
                            MenuAction(if (readingThis) "ローカル読み上げを停止" else "ローカル読み上げ", hide) {
                                localTts.speakMessage(line.id, line.text, avatarSlug)
                            }
                        }
                        if (remote && isOwnMessage(line, client.userId, peopleChat)) {
                            MenuAction("編集して別の応答を生成", hide, editable && draft.text.isBlank()) {
                                chat.compose(draft.copy(text = line.text, editId = line.id))
                            }
                        }
                        MenuAction("ここまでを分岐", hide, editable) { chat.archive.fork(thread.id, line.id) }
                        if (line.branches > 1 && remote) {
                            MenuAction("別の分岐を表示", hide, online && editable) { selected = line; section = "branch" }
                        }
                        if (line.role == "assistant" && remote) {
                            MenuAction("記憶の参照内容", hide, online) { selected = line; section = "memory" }
                        }
                    }
                },
            )
        }
        if (room.state.awaiting || room.generationSteps.isNotEmpty()) {
            val hasStream = room.state.stream.isNotBlank()
            Surface(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp),
                color = MaterialTheme.colorScheme.surfaceContainerLow,
                shape = MaterialTheme.shapes.small,
            ) {
                AnswerSteps(
                    steps = room.generationSteps,
                    startedAt = room.generationStartedAt,
                    running = room.state.awaiting,
                    folded = hasStream || !room.state.awaiting,
                    endedAt = room.generationEndedAt,
                    phase = room.generationPhase,
                    detail = room.state.status,
                    modifier = Modifier.padding(horizontal = 10.dp, vertical = 4.dp),
                )
            }
        }
        val undoId = deletedUndoId
        if (undoId != null) {
            Surface(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp),
                color = MaterialTheme.colorScheme.inverseSurface,
                contentColor = MaterialTheme.colorScheme.inverseOnSurface,
                shape = MaterialTheme.shapes.small,
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("削除しました", style = MaterialTheme.typography.bodyMedium, modifier = Modifier.weight(1f))
                    TextButton(onClick = {
                        deletedUndoId = null
                        chat.restoreMessage(undoId)
                    }) {
                        Text("元に戻す", color = MaterialTheme.colorScheme.inversePrimary)
                    }
                }
            }
        }
        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
        Surface(Modifier.fillMaxWidth(), color = MaterialTheme.colorScheme.surface) {
            Column(Modifier.fillMaxWidth()) {
                if (draft.editId != null) {
                    Notice("編集して新しい分岐へ",
                        { chat.compose(draft.copy(editId = null)) }, "解除", false)
                }
                if (draft.files.isNotEmpty()) HorizontalChoices {
                    draft.files.forEachIndexed { i, file ->
                        DraftAttachment(client, file, thread.projectId, remove = {
                            chat.compose(draft.copy(files = draft.files.filterIndexed { j, _ -> i != j }))
                        })
                    }
                }
                if (!room.direct && voiceOpen) {
                    VoicePanel(client, room, allowInput = online && sending && remote && pending.isEmpty(),
                        onText = { text -> chat.send(text) }, report = chat::showError,
                        avatar = avatar, onState = { voiceState = it }, close = { voiceOpen = false })
                }
                if (localTtsState.installed) {
                    com.aoitalk.mobile.tts.LocalTtsChatBar(characterSlug = avatarSlug)
                }
                if (mayUseMemory && characterMode && online) {
                    if (thread.group) SpeakerBar(client, chat, room, editable && sending) { talking = it }
                    SuggestionBar(client, room, editable && !talking) { text ->
                        chat.compose(draft.copy(text = listOf(draft.text, text).filter(String::isNotBlank).joinToString("\n")))
                    }
                }
                RoomComposer(client, room, online, sending && !talking, editable, chat::compose,
                    attach = chat::attach, open = { section = it }, voice = { voiceOpen = true }, stop = chat::stop, send = ::submit,
                    characterMode = characterMode)
            }
        }
    }
    val modelsOpen = section == "models"
    LaunchedEffect(modelsOpen) {
        if (modelsOpen) chat.archive.loadChoices(force = true) {}
    }
    PickerSheet(
        visible = modelsOpen,
        onDismiss = close,
        sheetHeight = { modelSheetHeightDp(it.value).dp },
    ) {
        ResponseModels(
            values = index.models,
            selected = draft.model,
            close = close,
            catalog = index.modelsCatalog,
            error = index.modelsError,
            onRetry = { chat.archive.loadChoices(force = true) {} },
            modifier = Modifier.weight(1f),
        ) { choice ->
            val previous = draft.model
            val keep = previous != null && previous.provider == choice.provider && previous.model == choice.model
            val effort = draft.effort?.takeIf { keep && it in choice.efforts } ?: choice.preferred
            chat.selectModel(draft.copy(model = choice, effort = effort))
        }
    }
    }
    if (section.startsWith("character:")) {
        val id = section.removePrefix("character:")
        val next = findCharacter(index.characters, id)?.let { ChatMode.ofKind(it.type) }
        if (next != null) Ask("送信していない下書きがあります",
            next.label + "の会話に切り替えますか？", "切り替える", close) { pick(id) }
        else close()
    }
    when (section) {
        "attach" -> Ask("ファイルをアップロードしますか？",
            "選択したファイルを" + (if (thread.projectId != null) "「$project」の共有領域" else "サーバーのファイル領域") +
                "に保存します。添付を外しても保存したファイルは残ります。", "ファイルを選択", close) {
            pickTarget = thread.id
            picker.launch(arrayOf("*/*"))
        }
        "publish" -> Ask("これまでの会話を同期しますか？",
            "端末内の会話をサーバーに同期してから新しいメッセージを送ります。", "同期して送信", close) { confirmText() }
        "intent" -> IntentPanel(client, intent, close) { choice -> chat.send(intent = choice) }
        "title" -> Rename("名前を編集", thread.title, close, allowBlank = room.unsent) {
            chat.update(JSONObject().put("title", it))
        }
        "project" -> Panel("所属プロジェクト", close) {
            projectChoices(index).forEach { choice ->
                ItemRow(choice.label, choice.section, "選択中".takeIf { choice.id == thread.projectId.orEmpty() }) {
                    close()
                    if (choice.id != thread.projectId.orEmpty()) chat.update(JSONObject().put("project_id", choice.id))
                }
            }
        }
        "group" -> Participants(client, workspaceProject,
            index.characters.forMode(chosenMode), close) { chars, users, agents ->
            chat.archive.group(chars, users, agents, workspaceProject)
        }
        "invite" -> Participants(client, thread.projectId, null, close) { _, users, _ -> chat.invite(users) }
        "branch" -> selected?.let { line -> DataPanel("分岐を選択", close, {
            client.get(threadPath(thread.id) + "/messages/" + com.aoitalk.mobile.segment(line.id) + "/branches").obj()
        }) { value ->
            value.children("branches").forEach { row ->
                val idx = row.optInt("branch_index", -1)
                OutlinedButton({ close(); chat.switchBranch(line.id, idx) }, enabled = idx >= 0 && idx != line.branchIndex) {
                    Text((idx + 1).toString() + "　" + row.textValue("content").take(180))
                }
            }
        } }
        "memory" -> selected?.let { line -> DataPanel("この発言に使った記憶", close, {
            client.get(threadPath(thread.id) + "/memory-selection", mapOf("message_id" to line.id)).obj()
        }) { response ->
            val items = response.optJSONObject("observation")?.children("items").orEmpty()
            if (items.isEmpty()) Note("この発言の記録を取得できませんでした。")
            items.filter { it.opt("selected") == true }.forEach { item ->
                Note(item.textValue("title") + " · " + item.textValue("source"))
                SelectionContainer { Text(item.textValue("excerpt")) }
                item.stringOrNull("selection_reason")?.let { Note(it) }
            }
        } }
        "context" -> DataPanel("会話の文脈", close, { client.get(threadPath(thread.id) + "/context-snapshot").obj() }) { data ->
            val snapshot = data.optJSONObject("snapshot")
            if (snapshot == null) Note("利用できる文脈の記録はありません。") else {
                val detail = snapshot.optJSONObject("main") ?: snapshot.optJSONObject("effective")?.optJSONObject("main") ?: snapshot
                listOf("model" to "モデル", "provider" to "提供元", "input_tokens" to "入力トークン",
                    "context_window_tokens" to "文脈の上限", "remaining_tokens" to "残り").forEach { (key, label) ->
                    if (!detail.isNull(key)) Text(label + "　" + detail.get(key))
                }
                detail.children("categories").ifEmpty { detail.children("components") }.forEach { field ->
                    val name = field.stringOrNull("label") ?: field.stringOrNull("name") ?: field.textValue("category")
                    Note(name + "　" + (field.opt("input_tokens") ?: field.opt("tokens") ?: "未計測"))
                }
            }
        }
        "direct" -> DirectPanel(client, close) { chat.direct(it) }
    }
}

@Composable
internal fun DataPanel(
    title: String, close: () -> Unit, fetch: suspend () -> JSONObject, render: @Composable ColumnScope.(JSONObject) -> Unit,
) {
    var value by remember { mutableStateOf<JSONObject?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var retry by remember { mutableIntStateOf(0) }
    LaunchedEffect(retry) {
        try { value = fetch().checked() } catch (e: Exception) {
            if (e is CancellationException) throw e
            error = description(e)
        }
    }
    Panel(title, close) {
        if (value == null && error == null) LinearProgressIndicator(Modifier.fillMaxWidth())
        Notice(error, { error = null; retry++ })
        value?.let { render(it) }
    }
}

internal fun projectChoices(index: ChatIndex): List<Choice> =
    listOf(Choice("", "プロジェクトなし")) + index.projects.map { (id, name) ->
        Choice(id, "プロジェクト $name", section = index.projectSpaces[id])
    }.sortedWith(compareBy({ it.section }, { it.label.lowercase() }))

@Composable
private fun DirectPanel(client: MobileClient, close: () -> Unit, enable: (Boolean) -> Unit) {
    val scope = rememberCoroutineScope()
    var url by remember { mutableStateOf("") }
    var token by remember { mutableStateOf("") }
    var model by remember { mutableStateOf("") }
    var tasks by remember { mutableStateOf(false) }
    var active by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf<String?>(null) }
    var accepted by remember(url, model, tasks) { mutableStateOf(false) }
    LaunchedEffect(client) {
        try { DirectReply.load(client)?.let {
            url = it.url; model = it.model; tasks = it.includeTasks; active = true
        } } catch (e: Exception) {
            if (e is CancellationException) throw e
            error = description(e)
        } finally { busy = false }
    }
    fun apply(remove: Boolean) {
        if (busy) return
        busy = true
        scope.launch {
            try {
                if (remove) DirectReply.clear(client)
                else DirectReply.store(client, Endpoint(url.trim(), model.trim(), tasks), token.trim())
                enable(!remove)
                token = ""
                close()
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                error = description(e)
            } finally { busy = false }
        }
    }
    Panel("端末から直接接続", close, buttons = {
        if (active) TextButton({ apply(true) }, enabled = !busy) { Text("設定を削除") }
        Button({ apply(false) }, enabled = !busy && accepted && url.isNotBlank() && model.isNotBlank()) { Text("使用する") }
    }) {
        OutlinedTextField(url, { url = it; token = "" }, enabled = !busy, singleLine = true,
            label = { Text("OpenAI 互換の送信先 URL（HTTPS）") })
        OutlinedTextField(model, { model = it }, enabled = !busy, singleLine = true, label = { Text("モデル") })
        OutlinedTextField(token, { token = it }, enabled = !busy, singleLine = true, label = { Text("API キー") },
            visualTransformation = PasswordVisualTransformation())
        Row(verticalAlignment = Alignment.CenterVertically) {
            Checkbox(tasks, { tasks = it }, enabled = !busy)
            Text("選択範囲にある端末タスクの情報を含める")
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Checkbox(accepted, { accepted = it }, enabled = !busy)
            Text("キャラクターの紹介と直近40発言の外部送信に同意")
        }
        Notice(error)
    }
}

@Composable
internal fun ChatModePicker(mode: ChatMode, enabled: Boolean, change: (ChatMode) -> Unit) {
    var expanded by remember { mutableStateOf(false) }
    Box {
        FilledTonalButton(
            onClick = { expanded = true },
            enabled = enabled,
            shape = RoundedCornerShape(10.dp),
            contentPadding = PaddingValues(horizontal = 10.dp),
            modifier = Modifier
                .height(40.dp)
                .semantics { contentDescription = "モードを切り替え。現在は" + mode.label },
        ) { Text(mode.label + " ▾", style = MaterialTheme.typography.labelLarge) }
        DropdownMenu(expanded, { expanded = false }) {
            ChatMode.entries.forEach { option ->
                DropdownMenuItem(
                    text = { Text(option.label) },
                    trailingIcon = { if (mode == option) Text("✓") },
                    onClick = { expanded = false; change(option) },
                )
            }
        }
    }
}

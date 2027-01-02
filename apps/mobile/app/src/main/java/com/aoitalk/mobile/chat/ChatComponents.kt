package com.aoitalk.mobile.chat

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.key.*
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelStore
import androidx.lifecycle.ViewModelStoreOwner
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.compose.viewModel
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.LocalFilesState
import com.aoitalk.mobile.WorkspaceHeaderActions
import com.aoitalk.mobile.rememberTabListState
import com.aoitalk.mobile.state
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.distinctUntilChanged
import java.time.Duration
import java.time.Instant

internal class ChatModel(client: MobileClient) : ViewModel() {
    val appearance = ChatAppearanceStore(client, viewModelScope)
    val chat = Conversations(client, viewModelScope)
    var desk by mutableStateOf<Desk?>(null)
}

internal val localChat = staticCompositionLocalOf<ChatModel> { error("ChatSync must enclose ChatScreen") }

/** No ViewModel or session-specific subscriptions survive logout or switching accounts. */
@Composable
fun ChatSync(client: MobileClient, work: Boolean, content: @Composable () -> Unit) {
    key(client) {
        val owner = remember { object : ViewModelStoreOwner { override val viewModelStore = ViewModelStore() } }
        val model = viewModel<ChatModel>(viewModelStoreOwner = owner) { ChatModel(client) }
        DisposableEffect(owner) { onDispose { owner.viewModelStore.clear() } }
        // Revoking work access must retire the socket and queue without resetting ordinary chats.
        if (work) {
            val scope = rememberCoroutineScope()
            val active = remember { Desk(client, scope) }
            LifecycleResumeEffect(active) {
                active.foreground(true)
                onPauseOrDispose { active.foreground(false) }
            }
            DisposableEffect(active) {
                model.desk = active
                onDispose {
                    model.desk = null
                    client.setDotsPending(false)
                }
            }
        }
        CompositionLocalProvider(localChat provides model, LocalAppearance provides model.appearance) { content() }
    }
}

/** Opens an ordinary conversation or the resident AoiDots conversation. */
@Composable
fun ChatScreen(
    client: MobileClient, dots: Boolean, initialId: String?,
    onOpenDrawer: (Boolean) -> Unit = {}, onNavigate: (String) -> Unit = {},
) {
    val model = localChat.current
    if (dots) {
        model.desk?.let { DeskScreen(it, client, onNavigate, initialId) }
        return
    }
    val chat = model.chat
    LifecycleResumeEffect(chat) {
        chat.foreground(true)
        onPauseOrDispose { chat.foreground(false) }
    }
    val index by chat.archive.index.collectAsStateWithLifecycle()
    val room by chat.room.collectAsStateWithLifecycle()
    var attempted by remember { mutableStateOf<String?>(null) }
    // Coming back from the background (a new sign-in check or a restored
    // process) reopens the conversation that was on screen. A fresh launch
    // has no saved screen and starts on the new-conversation draft.
    val screens = LocalFilesState.current
    LaunchedEffect(initialId, index.ready, room == null) {
        if (!index.ready) return@LaunchedEffect
        if (!initialId.isNullOrBlank() && attempted != initialId &&
            room?.thread?.id != initialId) {
            attempted = initialId
            chat.open(initialId)
        } else if (room == null) {
            val last = screens?.lastChat
            if (last != null && attempted != last &&
                (index.threads.isEmpty() || index.threads.any { it.id == last })) {
                attempted = last
                chat.open(last)
            } else chat.ensureDraft()
        }
    }
    LaunchedEffect(room?.thread?.id, room?.unsent) {
        val current = room ?: return@LaunchedEffect
        screens?.lastChat = current.thread.id.takeUnless { current.unsent }
    }
    val active = room
    val companion by chat.companion.collectAsStateWithLifecycle()
    // A sidebar page of the conversation replaces the companion room.
    LaunchedEffect(screens?.roomRequest) { if (screens?.roomRequest != null) chat.closeCompanion() }
    if (active == null) {
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            CircularProgressIndicator()
        }
    } else if (companion) {
        WorkspaceHeaderActions(items = emptyList(), hideHeader = true, immersive = true)
        key(chat.roomEpoch) {
            CompanionChat(client, chat, active, index, onOpenDrawer)
        }
    } else key(active.thread.id) {
        RoomScreen(client, chat, active, index, onOpenDrawer, onNavigate)
    }
}

@Composable
internal fun Note(text: String, modifier: Modifier = Modifier) {
    Text(text, modifier, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
}

@Composable
internal fun Notice(text: String?, retry: (() -> Unit)? = null, action: String = "再試行", error: Boolean = true) {
    if (text.isNullOrBlank()) return
    val colors = MaterialTheme.colorScheme
    Row(
        Modifier.fillMaxWidth().background(if (error) colors.errorContainer else colors.secondaryContainer)
            .padding(horizontal = 12.dp).semantics { liveRegion = LiveRegionMode.Polite },
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(text, Modifier.weight(1f).padding(vertical = 9.dp),
            color = if (error) colors.onErrorContainer else colors.onSecondaryContainer,
            style = MaterialTheme.typography.bodySmall)
        if (retry != null) TextButton(retry) { Text(action) }
    }
}

@Composable
internal fun HorizontalChoices(content: @Composable RowScope.() -> Unit) {
    Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(horizontal = 10.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp),
        content = content)
}

@Composable
internal fun Heading(text: String, modifier: Modifier = Modifier) {
    Text(text, modifier.semantics { heading() }, fontWeight = FontWeight.SemiBold,
        style = MaterialTheme.typography.titleMedium)
}

/** Keep dismissal reachable while long permission previews, choices or the keyboard fill the screen. */
@Composable
internal fun Panel(
    title: String,
    close: () -> Unit,
    buttons: @Composable RowScope.() -> Unit = {},
    content: @Composable ColumnScope.() -> Unit,
) {
    // Opens in place of the screen (with a back button), not as a popup.
    com.aoitalk.mobile.InPlace(title, close, buttons = buttons, content = content)
}

@Composable
internal fun Ask(title: String, explanation: String, label: String, close: () -> Unit, action: () -> Unit) {
    AlertDialog(onDismissRequest = close, title = { Text(title) },
        text = { Text(explanation, Modifier.verticalScroll(rememberScrollState())) },
        dismissButton = { TextButton(close) { Text("キャンセル") } },
        confirmButton = { Button({ close(); action() }) { Text(label) } })
}

@Composable
internal fun Rename(title: String, current: String, close: () -> Unit,
                    allowBlank: Boolean = false, save: (String) -> Unit) {
    var draft by remember { mutableStateOf(current) }
    Panel(title, close, buttons = {
        Button({ save(draft.trim()); close() },
            enabled = (allowBlank || draft.isNotBlank()) && draft.length <= 180) { Text("保存") }
    }) {
        OutlinedTextField(draft, { draft = it }, Modifier.fillMaxWidth(), singleLine = true,
            label = { Text("会話名") }, isError = draft.length > 180)
    }
}

@Composable
internal fun Actions(label: String = "操作", enabled: Boolean = true, compact: Boolean = false,
                     content: @Composable ColumnScope.(close: () -> Unit) -> Unit) {
    var expanded by remember { mutableStateOf(false) }
    Box {
        if (compact) {
            IconButton({ expanded = true }, enabled = enabled,
                modifier = Modifier.size(44.dp).semantics { contentDescription = label }) {
                ChatGlyph("more")
            }
        } else TextButton({ expanded = true }, enabled = enabled) { Text(label) }
        DropdownMenu(expanded, { expanded = false }) { content { expanded = false } }
    }
}

@Composable
internal fun MenuAction(label: String, close: () -> Unit, enabled: Boolean = true, action: () -> Unit) {
    DropdownMenuItem(text = { Text(label) }, onClick = { close(); action() }, enabled = enabled)
}

@Composable
internal fun Editor(
    text: String,
    edit: (String) -> Unit,
    enabled: Boolean,
    placeholder: String,
    action: String = "送信",
    readOnly: Boolean = false,
    beforeSend: @Composable () -> Unit = {},
    client: MobileClient? = null,
    online: Boolean = true,
    sessionId: String? = null,
    filled: Boolean = false,
    above: @Composable () -> Unit = {},
    beforeText: @Composable () -> Unit = {},
    attach: (List<android.net.Uri>) -> Unit,
    send: () -> Unit,
) {
    DeskComposer(
        text = text,
        edit = edit,
        ready = enabled && !readOnly && (text.isNotBlank() || filled),
        placeholder = placeholder,
        label = action,
        readOnly = readOnly,
        send = send,
        beforeSend = beforeSend,
        client = client,
        online = online,
        sessionId = sessionId,
        above = above,
        beforeText = beforeText,
        attach = attach,
    )
}

@Composable
internal fun PermissionStrip(
    requests: List<ApprovalRequest>, connected: Boolean,
    answer: (ApprovalRequest, Boolean, Boolean, String?) -> Unit,
) {
    if (requests.isEmpty()) return
    var now by remember { mutableStateOf(Instant.now()) }
    LaunchedEffect(requests) {
        now = Instant.now()
        for (end in requests.mapNotNull { it.expires }.sorted()) {
            delay((end.toEpochMilli() - System.currentTimeMillis() + 1).coerceAtLeast(0))
            now = Instant.now()
        }
    }
    val live = requests.filter { it.active(now) }
    var opened by remember { mutableStateOf<ApprovalRequest?>(null) }
    if (live.isEmpty()) return
    Notice("許可待ち " + live.size + " 件 · " + live.first().caption,
        retry = { opened = live.first() }, action = "内容を確認", error = false)
    val pending = opened?.takeIf { it in live } ?: return
    key(pending) {
        var text by remember { mutableStateOf(pending.candidate.orEmpty()) }
        fun submit(approved: Boolean, remember: Boolean) {
            answer(pending, approved, remember, text)
            opened = null
        }
        Panel(pending.caption, { opened = null }, buttons = {
            TextButton({ submit(false, false) }, enabled = connected) { Text("拒否") }
            Button({ submit(true, false) }, enabled = connected && (pending.candidate == null || text.isNotBlank())) {
                Text(if (pending.candidate != null) "確認して送信" else "今回だけ許可")
            }
        }) {
            SelectionContainer { Text(pending.description) }
            if (pending.detail.isNotBlank()) SelectionContainer { Note(pending.detail) }
            if (pending.candidate != null) {
                OutlinedTextField(text, { text = it }, Modifier.fillMaxWidth(), label = { Text("外部に送る内容") })
            }
            if (pending.canRemember) {
                OutlinedButton({ submit(true, true) }, enabled = connected) { Text("この会話中は許可") }
            }
            if (!connected) Note("サーバーとの接続を確認しています。")
        }
    }
}

@Composable
internal fun Feed(
    modifier: Modifier, lines: List<Line>, pending: List<Pending>, queue: ChatOutbox,
    sender: String, assistant: String, streams: Map<String, String>, status: String?,
    focus: String? = null, onRestore: ((Pending) -> Unit)? = null,
    group: Boolean = false,
    peopleChat: Boolean = false,
    threadId: String? = null,
    local: Boolean = false,
    projectId: String? = null,
    reactions: MessageReactions,
    messageTools: (@Composable (Line, () -> Unit) -> Unit)? = null,
    onOpen: (String) -> Unit = {},
    onRetryFailed: ((Line) -> Unit)? = null,
    retryEnabled: Boolean = true,
    client: MobileClient? = null,
    online: Boolean = true,
    remote: Boolean = true,
    onWorkRuleUpdated: (WorkRuleProposal) -> Unit = {},
    actions: @Composable (Line) -> Unit = {},
    peopleState: PeopleState = PeopleState(),
    onDeleteMessage: ((String) -> Unit)? = null,
) {
    val screens = LocalFilesState.current?.takeIf { threadId != null }
    val list = rememberTabListState(screens?.chatScroll, threadId, focus)
    val desk = messageTools == null
    val origins = remember(lines, desk) { if (desk) deskOrigins(lines) else emptyMap() }
    var requested by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(requested) {
        val id = requested ?: return@LaunchedEffect
        val index = origins[id] ?: return@LaunchedEffect
        list.scrollToItem(index, -(list.layoutInfo.viewportSize.height / 4))
        delay(1500)
        requested = null
    }
    val actor = client?.userId
    val accepted = remember(lines, actor, peopleChat) {
        lines.mapNotNull { it.clientId.takeIf { _ -> isOwnMessage(it, actor, peopleChat) } }.toSet()
    }
    val remaining = pending.filterNot { it.request in accepted }
    
    // Compute which messages should show author/avatar in group chats
    // Skip consecutive messages from same person unless: different person, date change, or 7+ min gap
    val showAuthorAvatar = remember(lines, peopleState, peopleChat, group, actor) {
        if (!peopleChat && !group) mutableMapOf<String, Boolean>()
        else {
            val map = mutableMapOf<String, Boolean>()
            var lastPersonId: String? = null
            var lastTime: Instant? = null
            var lastDate: String? = null
            for (line in lines) {
                val personId = line.senderId ?: line.author ?: line.id
                val time = timeOf(line.time)
                val date = time?.toString()?.substringBefore("T") ?: ""
                val samePerson = personId == lastPersonId
                val sameDate = date == lastDate
                val timeGapMs = if (lastTime != null && time != null) Duration.between(lastTime, time).toMillis() else 0L
                val show = lastPersonId == null || !samePerson || !sameDate || timeGapMs < 0L || timeGapMs >= 420_000L
                map[line.key] = show
                lastPersonId = personId
                lastTime = time
                lastDate = date
            }
            map
        }
    }
    
    val followState: MutableState<Boolean> = screens?.following?.state(threadId to focus) { mutableStateOf(focus == null) }
        ?: androidx.compose.runtime.saveable.rememberSaveable(focus) { mutableStateOf(focus == null) }
    var following by followState
    var focused by remember(focus) { mutableStateOf(false) }
    var removal by remember { mutableStateOf<Pending?>(null) }
    LaunchedEffect(list) {
        snapshotFlow { list.isScrollInProgress to list.canScrollForward }.collect { (scrolling, below) ->
            if (scrolling) following = !below
        }
    }
    val last = lines.lastOrNull()
    val lastReactions = if (last != null && threadId != null && !local) reactions.visible(threadId, last) else null
    LaunchedEffect(last?.key, lastReactions, remaining.lastOrNull()?.request, streams.keys, focus) {
        val index = lines.indexOfFirst { it.id == focus }
        if (index >= 0 && !focused) {
            focused = true
            following = false
            list.scrollToItem(index)
        } else if (following || remaining.any { it.state == Delivery.QUEUED }) {
            list.scrollToItem(lines.size + remaining.size + streams.size)
        }
    }
    LaunchedEffect(list, focus) {
        snapshotFlow {
            val info = list.layoutInfo
            val lastItem = info.visibleItemsInfo.lastOrNull()
            val stick = following && !list.isScrollInProgress && (focus == null || focused)
            if (stick && list.canScrollForward && info.totalItemsCount > 0) {
                listOf(info.totalItemsCount, lastItem?.index, lastItem?.offset, lastItem?.size, info.viewportSize.height)
            } else null
        }.distinctUntilChanged().collect { target ->
            if (target != null) {
                val total = list.layoutInfo.totalItemsCount
                if (total > 0) list.scrollToItem(total - 1)
            }
        }
    }
    Box(modifier) {
        LazyColumn(Modifier.fillMaxSize(), state = list,
            contentPadding = PaddingValues(horizontal = if (desk) 12.dp else 14.dp, vertical = 8.dp)) {
            items(lines.size, key = { lines[it].key }) { i ->
                val row = lines[i]
                val previous = lines.getOrNull(i - 1)
                val separate = previous == null || previous.role != row.role || previous.senderId != row.senderId ||
                    previous.author != row.author || previous.model != row.model || row.kind != "message" || row.id == focus
                val own = isOwnMessage(row, actor, peopleChat)
                val otherPerson = row.role == "user" && !own
                val author = row.author ?: when {
                    own -> sender
                    otherPerson -> "他のユーザー"
                    row.role == "assistant" -> assistant
                    else -> "システム"
                }
                MessageActions(row, threadId.takeUnless { local }, actor, reactions, messageTools, own = own, onDelete = { if (row.canDelete && threadId != null && !local && remote) onDeleteMessage?.invoke(row.id) }) { open ->
                    if (messageTools != null) {
                        val canRetry = row.failed && row.role == "assistant" && onRetryFailed != null &&
                            retryTargetUserMessage(lines, row.id, actor, peopleChat) != null
                        ConversationTurn(
                            row, author, own, separate, row.id == focus, open,
                            group = group, speed = replySpeed(row, previous),
                            onRetry = if (canRetry) ({ onRetryFailed(row) }) else null,
                            retryEnabled = retryEnabled,
                            showAvatar = showAuthorAvatar[row.key] == true,
                            person = peopleState.people.find { it.id == (row.senderId ?: row.author) },
                            isGroupChat = group || peopleChat,
                            attachments = { MessageAttachments(client, row, threadId.takeUnless { local }, projectId) }
                        )
                    } else if (own) {
                        if (row.isDeskDispatch) DeskDispatchRow(
                            row, onOpen, client = client, online = online, onWorkRuleUpdated = onWorkRuleUpdated,
                        )
                        else {
                            if (row.text.isNotBlank()) DeskUserRow(row.text, row.time, requested != null && requested == row.clientId)
                            if (row.cards.isNotEmpty()) DeskCards(
                                row.cards, onOpen, client = client, online = online, onWorkRuleUpdated = onWorkRuleUpdated,
                            )
                        }
                        if (row.attachments.isNotEmpty()) Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.End) {
                            MessageAttachments(client, row, threadId)
                        }
                    } else {
                        val request = row.replyTo?.let { origins[it] }?.takeIf { it < i }
                        DeskReply(row, request?.let { lines[it].text }, jump = {
                            following = false
                            requested = row.replyTo
                        }, onOpen, client = client, threadId = threadId, online = online, onWorkRuleUpdated = onWorkRuleUpdated)
                    }
                }
                actions(row)
            }
            items(remaining, key = { "request:" + it.request }) { row ->
                Column(Modifier.fillMaxWidth().padding(vertical = 8.dp)) {
                    if (row.op == Action.DOTS) {
                        if (row.content.isNotBlank()) DeskUserRow(row.content, row.time, pending = true)
                        Column(Modifier.align(Alignment.End), horizontalAlignment = Alignment.End) {
                            MessageAttachments(client, row.line(), null)
                        }
                    }
                    else if (row.op == Action.DISPATCH) {
                        val line = row.line()
                        ConversationTurn(
                            line, sender, own = true, separate = true, focused = false, group = group,
                            attachments = { MessageAttachments(client, line, null, projectId) }
                        )
                    }
                    val label = when (row.state) {
                        Delivery.QUEUED -> "送信待ち"
                        Delivery.SENDING -> "送信中"
                        Delivery.UNCERTAIN -> "受信結果を確認中"
                        Delivery.FAILED -> "送信に失敗しました"
                        Delivery.DRAFT -> if (row.error != null) "下書き" else "前の会話からの未送信案"
                    }
                    val slow = row.state == Delivery.SENDING &&
                        (timeOf(row.time)?.let { Instant.now().epochSecond - it.epochSecond } ?: 0) > 60
                    Note(
                        (if (row.op in setOf(Action.DISPATCH, Action.DOTS)) label else row.content + " · " + label) +
                            if (slow) "（遅延中）" else "",
                        Modifier.align(if (row.op == Action.DISPATCH) Alignment.End else Alignment.Start),
                    )
                    row.error?.let {
                        Text(it, color = MaterialTheme.colorScheme.error,
                            modifier = Modifier.align(if (row.op == Action.DISPATCH) Alignment.End else Alignment.Start))
                    }
                    if (row.state != Delivery.SENDING) {
                        Row(Modifier.align(if (row.op == Action.DISPATCH) Alignment.End else Alignment.Start)) {
                            if (row.state == Delivery.DRAFT && onRestore != null) {
                                TextButton({ onRestore(row) }) { Text("下書きに戻す") }
                            } else if (row.state in setOf(Delivery.FAILED, Delivery.UNCERTAIN)) {
                                TextButton({ queue.retry(row.request) }) { Text("同じ内容で再試行") }
                            }
                            if (row.op !in setOf(Action.IMPORT, Action.VERIFY_IMPORT)) TextButton({ removal = row }) { Text("端末から取り消す") }
                        }
                    }
                }
            }
            items(streams.entries.toList(), key = { "stream:" + it.key }) { row ->
                val streamTime = remember(row.key) { Instant.now().toString() }
                if (desk) DeskReply(Line(row.key, "assistant", row.value, streamTime), null, {}, onOpen)
                else Column(Modifier.fillMaxWidth().padding(vertical = 12.dp)) {
                    Note(assistant + "　" + messageTime(streamTime))
                    Text(row.value, style = MaterialTheme.typography.bodyLarge)
                }
            }
            item {
                if (!status.isNullOrBlank()) Note(status, Modifier.padding(vertical = 8.dp))
            }
        }
        if (!following && list.canScrollForward) {
            FilledTonalButton({ following = true; focused = true },
                Modifier.align(Alignment.BottomEnd).padding(end = 12.dp, bottom = 8.dp)) { Text("最新へ") }
        }
    }
    LaunchedEffect(following) {
        if (following) list.scrollToItem(lines.size + remaining.size + streams.size)
    }
    removal?.let { item ->
        Ask("端末の送信待ちを取り消しますか？",
            if (item.op == Action.PROMOTE) "この端末の会話の同期と、後続の送信待ちを取り消します。"
            else "サーバーで受理された内容は取り消されません。", "取り消す", { removal = null }) {
            queue.discard(item.request)
        }
    }
}

internal fun copy(context: Context, text: String) {
    val clipboard = context.getSystemService(ClipboardManager::class.java) ?: return
    clipboard.setPrimaryClip(ClipData.newPlainText("AoiTalk", text))
}

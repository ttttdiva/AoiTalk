package com.aoitalk.mobile.work

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import com.aoitalk.mobile.chat.Note
import com.aoitalk.mobile.chat.ExplorerAttachment
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalClipboard
import androidx.compose.ui.platform.ClipEntry
import android.content.ClipData
import android.graphics.ImageDecoder
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.draw.clip
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.nio.ByteBuffer
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import kotlin.math.abs
import com.aoitalk.mobile.chat.Delivery
import com.aoitalk.mobile.chat.Notice
import com.aoitalk.mobile.chat.conversationMarkup
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.animation.core.animateFloatAsState
import kotlinx.coroutines.flow.drop
import kotlinx.coroutines.launch
import org.json.JSONObject

@Composable
internal fun WorkScreen(store: WorkStore, id: String, messageId: String?, open: (String) -> Unit, back: () -> Unit) {
    key(store, id, messageId) {
        val snapshot = store.state.collectAsStateWithLifecycle()
        val detail by remember(snapshot) { derivedStateOf { snapshot.value.detail } }
        val anchorNotice by remember(snapshot) { derivedStateOf { snapshot.value.anchorNotice } }
        val online by store.online.collectAsStateWithLifecycle()
        val warning by store.outbox.warning.collectAsStateWithLifecycle()
        val room = detail?.takeIf { store.isOpen(id, messageId) }
        DisposableEffect(Unit) {
            store.open(id, messageId)
            onDispose { if (store.isOpen(id, messageId)) store.close() }
        }
        // The header shows the project of the opened work; another choice there leaves it.
        val client = LocalWorkHost.current?.client
        val leave by rememberUpdatedState(back)
        LaunchedEffect(client, room != null, room?.projectId) {
            if (client == null || room == null) return@LaunchedEffect
            client.followProject(room.projectId)
            client.projectId.drop(1).collect { if (it != room.projectId) leave() }
        }
        var details by remember { mutableStateOf(false) }
        var graph by remember { mutableStateOf(false) }
        if (graph && room != null) WorkGraph(store, room.id) { graph = false }
        BoxWithConstraints(Modifier.fillMaxSize()) {
            val wide = maxWidth >= 760.dp
            Row {
                if (wide) {
                    Column(Modifier.width(316.dp)) { WorkList(store, open, room?.id ?: id) }
                    VerticalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                }
                Column(Modifier.weight(1f).padding(horizontal = 10.dp)) {
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        IconButton(back, Modifier.semantics { contentDescription = "戻る" }) { Mark("back") }
                        Row(Modifier.weight(1f).clickable(enabled = room != null,
                            onClickLabel = "決まったこと・担当・作った物") { details = true }.heightIn(min = 52.dp),
                            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            Text(room?.title ?: "チャット", Modifier.weight(1f), fontWeight = FontWeight.SemiBold,
                                maxLines = 1, overflow = TextOverflow.Ellipsis)
                            if (room != null) {
                                Status(room.status, room.asksOpen.size)
                                Faces(room.members, room.status)
                            }
                        }
                        if (room != null) TextButton({ graph = true }, enabled = online,
                            modifier = Modifier.semantics { contentDescription = "担当のグラフ" }) { Text("グラフ") }
                    }
                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                    WorkNotice(store, inRoom = true)
                    Notice(warning, store.outbox::retryStorage)
                    anchorNotice?.let { Note(it) }
                    if (room != null) RoomBody(store, room, messageId.takeIf { anchorNotice == null }, open, details) { details = it }
                    else if (!online) GuestEmpty("この端末に保存された発言はありません")
                    else if (snapshot.value.roomError == null) LinearProgressIndicator(Modifier.fillMaxWidth())
                }
            }
        }
    }
}

internal fun readingLabel(reads: List<Pair<String, String>>, people: List<ChatMember>): String {
    val members = people.associateBy { it.id }
    val groups = linkedMapOf<String, MutableList<String>>()
    for ((id, state) in reads) {
        val member = members[id]
        if (state == "now" && member?.handle == "担当") return "担当を選んでいます"
        val label = when {
            state == "later" -> "次の作業時"
            member?.hears == "asks" -> "確認時"
            member?.state == "running" && member.hears == "after" -> "返信後"
            else -> "すぐに確認"
        }
        val name = member?.let { it.label.ifBlank { it.handle } } ?: "以前の担当"
        groups.getOrPut(label) { mutableListOf() }.add(name.replace(Regex("^ClaudeCode(?=\\d*$)"), "Claude Code"))
    }
    return groups.entries.joinToString("・") { (label, names) ->
        if (label == "次の作業時" && names.size > 1) "ほか${names.size}人"
        else names.joinToString("、") + " " + label
    }
}

internal fun pendingLabel(reads: List<Pair<String, String>>, people: List<ChatMember>, held: Boolean): String {
    if (held) return "未読"
    val resting = people.filter { it.state == "stopped" || it.state == "waiting" }.map { it.id }
    val live = reads.filter { (id, state) -> state == "now" && id !in resting }
    return readingLabel(live, people).ifEmpty { "未読" }
}

internal fun lastUnread(messages: List<ChatMessage>) =
    messages.lastOrNull { it.by == "owner" && it.reads.any { read -> read.state == "now" } }

internal fun mergePages(before: List<ChatMessage>, page: List<ChatMessage>, after: List<ChatMessage>): List<ChatMessage> {
    val current = page.mapTo(hashSetOf()) { it.id }
    return (before.filterNot { it.id in current } + page + after.filterNot { it.id in current }).distinctBy { it.id }
}

internal fun unlinkedResult(made: List<Made>, messages: List<ChatMessage>): Made? {
    if (made.isEmpty()) return null
    val attached = messages.flatMapTo(hashSetOf()) { it.made }
    val remaining = made.filter { it.messageId == null && it.id !in attached }
    return remaining.firstOrNull { it.kind == "diff" } ?: remaining.firstOrNull()
}

internal fun ChatMessages.hasNextPage(reachedEnd: Boolean, last: String?, latest: String?) =
    moreAfter && (!reachedEnd || latest != null && latest != last)

@Composable
private fun ColumnScope.RoomBody(store: WorkStore, room: ChatDetail, anchor: String?, open: (String) -> Unit,
                                 details: Boolean, showDetails: (Boolean) -> Unit) {
    val state by store.state.collectAsStateWithLifecycle()
    val pending by store.outbox.pending.collectAsStateWithLifecycle()
    val online by store.online.collectAsStateWithLifecycle()
    val page = state.page ?: return
    val client = LocalWorkHost.current?.client
    val draft = rememberDraft(room.id)
    val scope = rememberCoroutineScope()
    val scroll = rememberLazyListState()
    var side by remember { mutableStateOf<SideTarget?>(null) }
    var focusedMember by rememberSaveable { mutableStateOf<String?>(null) }
    var before by remember(anchor) { mutableStateOf(emptyList<ChatMessage>()) }
    var after by remember(anchor) { mutableStateOf(emptyList<ChatMessage>()) }
    var older by remember(anchor) { mutableStateOf<Boolean?>(null) }
    var reachedEnd by remember(anchor) { mutableStateOf(false) }
    val action = rememberAction(room.id)
    var previousPage by remember(anchor) { mutableStateOf(page) }
    LaunchedEffect(anchor, page) {
        val first = page.messages.firstOrNull()?.id
        val shifted = previousPage.messages.indexOfFirst { it.id == first }
        if (page.moreBefore && shifted > 0 && anchor == null) {
            before = (before + previousPage.messages.take(shifted)).distinctBy { it.id }
        }
        previousPage = page
    }
    val messages = remember(before, page, after) {
        if (before.isEmpty() && after.isEmpty()) page.messages else mergePages(before, page.messages, after)
    }
    val paused = state.today?.paused ?: room.paused
    val unreadMessage = remember(messages) { lastUnread(messages) }
    val heard = rememberHeard(messages, unreadMessage, room.membersFull)
    val receipt = remember(unreadMessage, room.membersFull, paused, room.asksOpen) {
        unreadMessage?.let { pendingLabel(it.reads.map { read -> read.memberId to read.state }, room.membersFull, paused || room.asksOpen.isNotEmpty()) }
    }
    val unsent = remember(pending, messages) {
        pending.filter { item -> item.session == room.id && messages.none { it.clientMessageId == item.request } }
    }
    WorkRejectedDraft(store, draft, unsent, action)
    val asks = remember(room.asksOpen, messages) {
        room.asksOpen.filter { ask -> ask.folder != null || messages.none { it.askId == ask.id } }
    }
    val last = messages.lastOrNull()?.id
    val hasMore = page.hasNextPage(reachedEnd, last, room.lastMessageId)
    var follow by remember(anchor) { mutableStateOf(anchor == null) }
    var positioned by remember(anchor) { mutableStateOf(false) }
    var markerLoaded by remember { mutableStateOf(!room.unread) }
    var boundary by rememberSaveable { mutableStateOf<String?>(null) }
    val rows = remember(messages, boundary) { timelineRows(messages, boundary) }
    val unread = rememberSaveable { room.unread }
    val readKey = "work.read.${room.id}"
    LaunchedEffect(room.id, anchor) {
        if (unread) boundary = runCatching { client?.readLocal(readKey)?.optString("last") }.getOrNull()
        markerLoaded = true
        store.changes.collect { event ->
            if (event.chatId == room.id && event.type == "chat.gone") {
                before = before.filterNot { it.id == event.messageId }
                after = after.filterNot { it.id == event.messageId }
            }
        }
    }
    val endIndex = rows.size + state.streams.size + unsent.size + asks.size + (if (hasMore) 2 else 1)
    suspend fun bottom() {
        scroll.scrollToItem(endIndex)
        follow = true
    }
    LaunchedEffect(Unit) {
        snapshotFlow { scroll.isScrollInProgress to scroll.canScrollForward }.collect { (moving, forward) ->
            if (moving) follow = !forward
        }
    }
    LaunchedEffect(anchor, last, endIndex, state.streams, markerLoaded, room.made.firstOrNull()?.id, room.status) {
        if (!markerLoaded) return@LaunchedEffect
        val index = if (anchor != null) messages.indexOfFirst { it.id == anchor }
            else messages.indexOfFirst { it.id == boundary }.let { if (it in 0 until messages.lastIndex) it + 1 else -1 }
        if (!positioned && index >= 0) {
            follow = false
            scroll.scrollToItem(rows.indexOfFirst { index in it } + 1)
            positioned = true
        } else if (follow) {
            bottom()
            positioned = true
        }
    }
    val atEnd by remember { derivedStateOf { !scroll.canScrollForward && scroll.layoutInfo.totalItemsCount > 0 } }
    LaunchedEffect(atEnd, last, room.lastMessageId, hasMore, online, room.unread, markerLoaded) {
        if (markerLoaded && atEnd && !hasMore && last != null && (room.lastMessageId == null || room.lastMessageId == last)) {
            runCatching { client?.writeLocal(readKey, JSONObject().put("last", last)) }
            if (online && room.unread) runCatching { store.api.patch(room.id, ChatPatch(read = true)); store.refresh() }
        }
    }
    ActionStatus(action)
    fun reply(message: ChatMessage) {
        draft.reply = ReplyTo(JSONObject().put("id", message.id).put("handle",
            room.membersFull.find { it.id == message.by }?.displayName ?: message.handle.ifBlank { "あなた" }).put("text", message.text.take(200)))
        draft.target = message.by
    }
    fun load(previous: Boolean) = action.run {
        val part = store.api.messages(room.id, before = if (previous) messages.firstOrNull()?.id else null,
            after = if (previous) null else messages.lastOrNull()?.id)
        if (previous) {
            follow = false
            older = part.moreBefore
            before = part.messages + before
        } else {
            reachedEnd = !part.moreAfter
            after = after + part.messages
        }
    }
    // Refreshes keep the original excerpt around a deep link. Catch up from its
    // actual tail once the reader has reached the end, including on reconnect.
    LaunchedEffect(reachedEnd, hasMore, room.lastMessageId, online) {
        if (online && reachedEnd && hasMore) load(false)
    }
    Box(Modifier.weight(1f)) {
        LazyColumn(Modifier.fillMaxSize(), state = scroll) {
            item(key = "older") {
                if (older ?: page.moreBefore) TextButton({ load(true) }, enabled = online && !action.busy) { Text("前の発言を読む") }
                if (messages.isEmpty() && asks.isEmpty() && unsent.isEmpty()) GuestEmpty("発言はまだありません")
            }
            items(rows, key = { messages[it.first].id }, contentType = { messages[it.first].kind }) { range ->
                val index = range.first
                val first = messages[index]
                val message = if (first.kind == "ask") messages[range.last] else first
                val previous = messages.getOrNull(index - 1)
                val day = workDay(message.at)
                val newDay = previous == null || day != workDay(previous.at)
                if (newDay && day.isNotEmpty()) Row(Modifier.padding(vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    HorizontalDivider(Modifier.weight(1f))
                    Text(day, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    HorizontalDivider(Modifier.weight(1f))
                }
                val firstUnread = unread && boundary != null && previous?.id == boundary
                if (firstUnread) Text("ここから未読", color = MaterialTheme.colorScheme.primary)
                val ask = room.asksOpen.find { it.id == first.askId }
                if (ask?.folder != null) {
                    if (range.last != messages.lastIndex) TextButton({
                        scope.launch { scroll.scrollToItem(rows.size + (if (hasMore) 2 else 1) + asks.indexOf(ask)) }
                    }) { Text("フォルダの選び直しへ") }
                } else if (ask != null) Question(store, ask, open)
                else if (message.kind == "record" || (message.kind == "note" && (message.runId != null || range.last > index)))
                    WorkNotices(store, room, messages.subList(index, range.last + 1))
                else MessageRow(store, room, message, when (message.id) {
                    heard -> "読みました"
                    unreadMessage?.id -> receipt
                    else -> null
                },
                    !firstUnread && !newDay && previous.by == message.by &&
                    message.kind in speechKinds && previous.kind in speechKinds,
                    { reply(message) }, { side = it }, open, { focusedMember = it; showDetails(true) },
                    { action.run { store.api.decide(room.id, DecisionIn(message.text, message.refs)); store.refresh() } },
                    { action.run { store.api.withdraw(room.id, message.id); store.refresh() } },
                    enabled = online && !action.busy)
            }
            if (hasMore) item { TextButton({ load(false) }, enabled = online && !action.busy) { Text("次の発言を読む") } }
            items(asks, key = { "ask:${it.id}" }) { Question(store, it, open) }
            items(state.streams.toList(), key = { "stream:${it.first}" }) { (_, line) ->
                Text(line.text, style = MaterialTheme.typography.bodyMedium)
            }
            items(unsent, key = { "pending:${it.request}" }) { item ->
                item.body.getString("text").takeIf { it.isNotBlank() }?.let { Text(it) }
                item.body.optJSONArray("attachments")?.objects()?.forEach {
                    val file = AoidotsAttachment(it)
                    ExplorerAttachment(client, file.path, file.name, file.mimeType)
                }
                item.body.optJSONArray("refs")?.objects()?.forEach { Note(it.getString("label")) }
                Note(item.error?.let(::safeNotice) ?: when (item.state) {
                    Delivery.SENDING -> "送信中"
                    else -> if (online) "送信待ち" else "つながったら送ります"
                })
                if (item.state in listOf(Delivery.FAILED, Delivery.UNCERTAIN)) Row {
                    TextButton({ store.outbox.retry(item.request) }) { Text("再送") }
                    if (item.state == Delivery.FAILED) TextButton({ store.outbox.discard(item.request) }) { Text("取り消す") }
                }
            }
            item(key = "end") {
                if (!hasMore) WorkProgress(store, room, online, paused && room.status == "queued")
                if (!hasMore && room.status == "done") unlinkedResult(room.made, messages)?.let { result ->
                    MadeChip(store.api, result) { side = SideTarget(made = result) }
                    if (room.made.size > 1) TextButton({ showDetails(true) }) {
                        Text("作った物をすべて見る（${room.made.size}件）")
                    }
                }
                Spacer(Modifier.height(6.dp))
            }
        }
        if (!atEnd && !follow && !hasMore && scroll.canScrollForward) FilledTonalButton({ scope.launch { bottom() } }, Modifier.align(Alignment.BottomCenter)) {
            val visible = scroll.layoutInfo.visibleItemsInfo.lastOrNull()?.index ?: 0
            val count = (rows.size - visible).coerceAtLeast(0)
            Text(if (count > 0) "新しい発言 $count" else "末尾へ")
        }
    }
    WorkComposer(store, room, draft) {
        if (store.send(room.id, draft.say())) {
            draft.clear()
            follow = true
            if (anchor != null && page.moreAfter) open("work/${room.id}") else scope.launch { bottom() }
        }
    }
    if (details) Details(store, room, focusedMember, { focusedMember = null; showDetails(false) }, open) { side = SideTarget(made = it) }
    side?.let { target ->
        Side(store, target, { side = null }, { ref, prefix ->
            if (draft.refs.size >= 20) action.message = "指せるのは20件までです"
            else {
                draft.refs += ref
                draft.append((if (draft.field.text.isEmpty()) "" else "\n") + prefix)
                side = null
            }
        }, open)
    }
}

internal val ChatMember.displayName get() = if (handle == "担当" || handle.isBlank()) "担当を選んでいます" else label.ifBlank { handle }

/** Notices address members by handle. On the screen everyone goes by the same name. */
internal fun named(text: String, people: List<ChatMember>): String {
    val names = people.filter { it.handle != "担当" && it.handle.isNotBlank() }.associate { it.handle to it.displayName }
    return Regex("[^\\s、。]+").replace(text) { names[it.value] ?: it.value }
}

@Composable
private fun rememberHeard(messages: List<ChatMessage>, unread: ChatMessage?, people: List<ChatMember>): String? {
    var previous by remember { mutableStateOf<String?>(null) }
    var readers by remember { mutableStateOf(emptySet<String>()) }
    var heard by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(messages, people) {
        if (previous != null && previous != unread?.id && readers.isNotEmpty()) {
            val line = messages.find { it.id == previous }
            if (line != null && line.reads.any { it.state == "heard" && it.memberId in readers }) heard = line.id
        }
        previous = unread?.id
        readers = people.filter { member ->
            member.state == "running" && member.hears == "now" &&
                unread?.reads?.any { it.memberId == member.id && it.state == "now" } == true
        }.mapTo(mutableSetOf()) { it.id }
    }
    LaunchedEffect(heard) {
        if (heard != null) {
            kotlinx.coroutines.delay(1800)
            heard = null
        }
    }
    return heard
}

private val speechKinds = setOf("say", "made")

@Composable
private fun MessageRow(store: WorkStore, room: ChatDetail, message: ChatMessage, receipt: String?, grouped: Boolean, reply: () -> Unit,
                       show: (SideTarget) -> Unit, open: (String) -> Unit, member: (String) -> Unit, decide: () -> Unit,
                       withdraw: () -> Unit, enabled: Boolean) {
    val author = room.membersFull.find { it.id == message.by }
    val own = message.by == "owner"
    val name = if (own) "あなた" else author?.displayName ?: message.handle.ifBlank { "お知らせ" }
    var menu by remember { mutableStateOf(false) }
    var expanded by rememberSaveable { mutableStateOf(false) }
    val clipboard = LocalClipboard.current
    val scope = rememberCoroutineScope()
    val colors = MaterialTheme.colorScheme
    val body = remember(message.text, message.kind, colors, room.membersFull) {
        val text = if (message.kind == "note") named(safeNotice(message.text), room.membersFull) else message.text
        val parsed = conversationMarkup(text, colors.primary, colors.surfaceVariant)
        if ('@' !in parsed && '＠' !in parsed) return@remember parsed
        androidx.compose.ui.text.buildAnnotatedString {
            append(parsed)
            for (name in room.membersFull.map { it.handle } + "全員") {
                for (mark in listOf("@", "＠")) {
                    val token = mark + name
                    var at = parsed.text.indexOf(token, ignoreCase = true)
                    while (at >= 0) {
                        addStyle(androidx.compose.ui.text.SpanStyle(color = colors.primary, fontWeight = FontWeight.SemiBold), at, at + token.length)
                        at = parsed.text.indexOf(token, at + token.length, ignoreCase = true)
                    }
                }
            }
        }
    }
    val latestReply by rememberUpdatedState(reply)
    val haptic = LocalHapticFeedback.current
    var drag by remember { mutableFloatStateOf(0f) }
    val offset by animateFloatAsState(drag, label = "返信")
    val motion = LocalWorkMotion.current
    Row(Modifier.fillMaxWidth().graphicsLayer { translationX = if (motion && drag == 0f) offset else drag }
        .pointerInput(message.id) {
        val threshold = 64.dp.toPx()
        detectHorizontalDragGestures(onDragCancel = { drag = 0f }, onDragEnd = {
            if (abs(drag) >= threshold) latestReply()
            drag = 0f
        }) { _, delta ->
            val next = (drag + delta).coerceIn(-threshold * 1.3f, threshold * 1.3f)
            if (abs(drag) < threshold && abs(next) >= threshold) haptic.performHapticFeedback(HapticFeedbackType.GestureThresholdActivate)
            drag = next
        }
    }.combinedClickable(onLongClickLabel = "発言の操作", onLongClick = { menu = true }, onClickLabel = "発言の操作", onClick = { menu = true })
        .padding(top = if (grouped) 2.dp else 12.dp, bottom = 4.dp), horizontalArrangement = Arrangement.spacedBy(8.dp, if (own) Alignment.End else Alignment.Start)) {
        val faceSize = if (androidx.compose.ui.platform.LocalDensity.current.fontScale > 1.4f) 40.dp else 32.dp
        if (!own) when {
            grouped -> Spacer(Modifier.width(faceSize))
            author != null -> Face(name, memberMark(author.state, author.error), Modifier.size(faceSize), message.logo.ifBlank { author.logo })
            else -> Box(Modifier.size(faceSize).background(colors.surfaceVariant, CircleShape), contentAlignment = Alignment.Center) {
                Text(name.take(1), style = MaterialTheme.typography.labelMedium)
            }
        }
        Column(if (own) Modifier.fillMaxWidth(.88f) else Modifier.weight(1f),
            horizontalAlignment = if (own) Alignment.End else Alignment.Start) {
            if (own) Text(workTime(message.at), style = MaterialTheme.typography.bodySmall, color = colors.onSurfaceVariant)
            else if (!grouped) Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(name, if (author == null) Modifier else Modifier.clickable(onClickLabel = "担当がしたこと") { member(author.id) },
                    style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold)
                Text(listOfNotNull(message.model.takeIf { author?.kind == "aoidots" }, workTime(message.at)).joinToString("　"),
                    style = MaterialTheme.typography.bodySmall, color = colors.onSurfaceVariant)
            }
            val bubble = if (own) Modifier.background(colors.primaryContainer, RoundedCornerShape(12.dp, 12.dp, 4.dp, 12.dp))
                .padding(horizontal = 14.dp, vertical = 8.dp) else Modifier.fillMaxWidth()
            Column(bubble) {
                message.replyTo?.let { replyTo ->
                    Text("${room.membersFull.find { it.handle == replyTo.handle }?.displayName ?: replyTo.handle}　${replyTo.text}", Modifier.fillMaxWidth().clickable { open("work/${room.id}/${replyTo.id}") },
                        maxLines = 2, overflow = TextOverflow.Ellipsis, color = colors.primary, style = MaterialTheme.typography.bodySmall)
                }
                if (message.kind == "decision") Text("決まったこと", color = colors.primary)
                if (body.isNotBlank()) Text(body, style = MaterialTheme.typography.bodyMedium, maxLines = if (!expanded && body.length > 700) 10 else Int.MAX_VALUE,
                    overflow = TextOverflow.Ellipsis)
                if (body.length > 700) TextButton({ expanded = !expanded }) { Text(if (expanded) "畳む" else "続きを読む") }
                message.refs.forEach { ref -> RefChip(ref) { show(SideTarget(ref)) } }
                message.attachments.forEach { file ->
                    ExplorerAttachment(LocalWorkHost.current?.client, file.path, file.name, file.mimeType)
                }
                message.made.forEach { id ->
                    val newest = room.made.find { it.id == id }
                    val made by produceState(newest, store.api, id, newest) {
                        // The room holds only the newest version of each thing.
                        value = newest ?: try {
                            store.api.versions(id).made.find { it.id == id }
                        } catch (e: kotlinx.coroutines.CancellationException) {
                            throw e
                        } catch (_: Exception) {
                            null
                        }
                    }
                    MadeChip(store.api, made) { show(SideTarget(made = made, id = id)) }
                }
            }
            if (receipt != null) Note(receipt)
            if (menu) DropdownMenu(true, { menu = false }) {
                fun run(block: () -> Unit) { menu = false; block() }
                DropdownMenuItem({ Text("返信") }, { run(reply) })
                DropdownMenuItem({ Text("直す・聞く") }, { run {
                    show(SideTarget(Ref(JSONObject().put("kind", "message").put("message_id", message.id)
                        .put("chat_id", room.id).put("label", "$name　" + message.text.take(45)).put("quote", message.text.take(8000)))))
                } })
                DropdownMenuItem({ Text("コピー") }, { run { scope.launch { clipboard.setClipEntry(ClipEntry(ClipData.newPlainText("発言", message.text))) } } })
                if (message.text.isNotBlank() && message.text.length <= 4000 && message.kind != "decision")
                    DropdownMenuItem({ Text("決まったことにする") }, { run(decide) }, enabled = enabled)
                if (message.canWithdraw) DropdownMenuItem({ Text("取り消す") }, { run(withdraw) }, enabled = enabled)
            }
        }
    }
}

@Composable
internal fun MadeChip(api: WorkApi, item: Made?, show: () -> Unit) {
    val image by produceState<ImageBitmap?>(null, api, item?.id) {
        if (item?.kind != "image" || (item.size ?: 0) > 8_388_608L) return@produceState
        value = withContext(Dispatchers.IO) {
            try {
                val bytes = api.content(item.id, maxBytes = 8_388_608)
                ImageDecoder.decodeBitmap(ImageDecoder.createSource(ByteBuffer.wrap(bytes))) { decoder, info, _ ->
                    decoder.setTargetSampleSize((maxOf(info.size.width, info.size.height) / 128).coerceAtLeast(1))
                }.asImageBitmap()
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (_: Exception) {
                null // The full viewer still offers retry and reports errors.
            }
        }
    }
    OutlinedCard(show, shape = MaterialTheme.shapes.medium, modifier = Modifier.padding(vertical = 4.dp)) {
        Row(Modifier.heightIn(min = 48.dp).padding(horizontal = 12.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            image?.let { Image(it, null, Modifier.size(44.dp).clip(MaterialTheme.shapes.small)) }
                ?: Mark(when (item?.kind) {
                    "diff", "screen", "image" -> item.kind
                    "file" -> "filer"
                    else -> "docs"
                })
            Text(item?.title ?: "作った物", Modifier.weight(1f, fill = false), style = MaterialTheme.typography.labelLarge,
                maxLines = 2, overflow = TextOverflow.Ellipsis)
            if (item?.kind == "diff") {
                Text("+${item.added ?: 0}", style = MaterialTheme.typography.labelMedium, color = MaterialTheme.aoiColors.success)
                Text("−${item.removed ?: 0}", style = MaterialTheme.typography.labelMedium, color = MaterialTheme.aoiColors.danger)
            }
        }
    }
}

@Composable
internal fun Question(store: WorkStore, ask: Ask, open: (String) -> Unit) {
    val action = rememberAction(ask.id, ask.version)
    val online by store.online.collectAsStateWithLifecycle()
    var answered by remember(ask.id, ask.version) { mutableStateOf(false) }
    val draft = rememberDraft("ask.${ask.id}.${ask.version}")
    fun answer(choice: String?, body: String = draft.field.text) = action.run {
        try {
            val result = store.api.answer(ask.id, AskAnswer(ask.version, choice, body))
            draft.clear()
            answered = true
            store.receive(JSONObject().put("type", "chat.ask").put("ask", result.json))
        } finally { store.refresh() }
    }
    Column(Modifier.fillMaxWidth().padding(vertical = 10.dp)) {
        Text(safeNotice(ask.question), fontWeight = FontWeight.SemiBold)
        if (ask.about.isNotEmpty()) Note(safeNotice(ask.about))
        ActionStatus(action)
        val enabled = online && !answered && !action.busy
        if (ask.folder != null) {
            FolderAnswer(store, enabled) { answer(null, it) }
            return@Column
        }
        ask.url?.let { OpenLink(it, open) }
        ask.choices.forEach { choice ->
            OutlinedButton({ answer(choice.id) }, enabled = enabled) { Text(choice.label) }
            if (choice.detail.isNotEmpty()) Note(choice.detail)
        }
        if (ask.kind != "permission" && ask.url?.startsWith("/#/operations") != true) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                OutlinedTextField(draft.field, { if (it.text.length <= 20_000) draft.field = it }, Modifier.weight(1f),
                    label = { Text("質問への返事") }, maxLines = 4, enabled = draft.ready && !action.busy && !answered)
                TextButton({ answer(null, draft.field.text) }, enabled = enabled && draft.ready && draft.field.text.isNotBlank()) {
                    Text("答える")
                }
            }
        }
    }
}

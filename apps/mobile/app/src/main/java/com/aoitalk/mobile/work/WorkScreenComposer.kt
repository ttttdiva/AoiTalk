package com.aoitalk.mobile.work

import android.Manifest
import android.content.Context
import android.graphics.Bitmap
import androidx.core.graphics.createBitmap
import android.net.Uri
import android.view.PixelCopy
import android.view.Window
import androidx.activity.compose.LocalActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.input.InputTransformation
import androidx.compose.foundation.text.input.TextFieldLineLimits
import androidx.compose.foundation.text.input.maxLength
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.input.key.*
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.core.content.FileProvider
import androidx.core.net.toUri
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.lifecycleScope
import com.aoitalk.mobile.*
import com.aoitalk.mobile.chat.ChatGlyph
import com.aoitalk.mobile.chat.MentionKind
import com.aoitalk.mobile.chat.MentionSuggestList
import com.aoitalk.mobile.chat.rememberMentionPicker
import com.aoitalk.mobile.chat.insertMention
import com.aoitalk.mobile.chat.DraftAttachment
import com.aoitalk.mobile.chat.receiveChatImages
import com.aoitalk.mobile.chat.rememberChatInput
import com.aoitalk.mobile.chat.Delivery
import com.aoitalk.mobile.chat.Pending
import com.aoitalk.mobile.chat.Speech
import com.aoitalk.mobile.chat.checked
import com.aoitalk.mobile.docs.SharedClip
import com.aoitalk.mobile.docs.findDocs
import java.io.File
import java.io.IOException
import java.util.UUID
import kotlin.coroutines.resume
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONObject

internal fun tokenAt(text: String, cursor: Int): Int? {
    val prefix = text.take(cursor)
    val mark = prefix.indexOfLast { it == '@' || it == '＠' }
    if (mark < 0 || prefix.substring(mark + 1).any { it.isWhitespace() }) return null
    return mark.takeUnless { mark > 0 && prefix[mark - 1] in "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_@./:+-" }
}

internal class WorkDraft(val id: String = "") {
    var field by mutableStateOf(TextFieldValue())
    var files by mutableStateOf(emptyList<AoidotsAttachment>())
    var refs by mutableStateOf(emptyList<Ref>())
    var reply by mutableStateOf<ReplyTo?>(null)
    var target by mutableStateOf<String?>(null)
    var folder by mutableStateOf("")
    var assignee by mutableStateOf<String?>(null)
    var model by mutableStateOf<String?>(null)
    var ready by mutableStateOf(false)
    var error by mutableStateOf<String?>(null)
    var request by mutableStateOf(UUID.randomUUID().toString())

    fun append(text: String) {
        val next = field.text + text
        field = TextFieldValue(next, TextRange(next.length))
    }
    fun clear() {
        field = TextFieldValue()
        files = emptyList()
        refs = emptyList()
        folder = ""
        assignee = null
        model = null
        target = null
        reply = null
        request = UUID.randomUUID().toString()
    }
    fun say() = ChatSay(field.text, request, replyTo = reply?.id, refs = refs, attachments = files)
    fun snapshot() = say().json().put("reply", reply?.json).put("target", target)
        .put("folder", folder).put("assignee", assignee).put("model", model)
    fun restore(data: JSONObject) {
        append(data.optString("text"))
        request = data.opt("client_message_id") as? String ?: request
        files = data.optJSONArray("attachments")?.objects()?.map(::AoidotsAttachment).orEmpty()
        refs = data.optJSONArray("refs")?.objects()?.map(::Ref).orEmpty()
        reply = data.optJSONObject("reply")?.let(::ReplyTo)
        target = data.opt("target") as? String
        folder = data.optString("folder")
        assignee = data.opt("assignee") as? String
        model = data.opt("model") as? String
    }
}

private val draftLock = Mutex()

@Composable
internal fun WorkRejectedDraft(store: WorkStore, draft: WorkDraft, unsent: List<Pending>, action: Action) {
    val client = LocalWorkHost.current?.client ?: return
    val rejected = unsent.firstOrNull { it.state == Delivery.DRAFT } ?: return
    val free = draft.ready && draft.field.text.isEmpty() && draft.files.isEmpty() &&
        draft.refs.isEmpty() && draft.reply == null
    LaunchedEffect(draft, rejected.request, free) {
        if (!free || rejected !in store.outbox.pending.value) return@LaunchedEffect
        val data = rejected.body
        // Editing a refused request starts a new send with a new idempotency key.
        data.put("client_message_id", UUID.randomUUID().toString())
        data.stringOrNull("reply_to")?.let { id ->
            val parent = store.state.value.page?.messages?.find { it.id == id }
            data.put("reply", JSONObject().put("id", id).put("handle", parent?.handle.orEmpty())
                .put("text", parent?.text.orEmpty()))
        }
        draft.restore(data)
        action.message = rejected.error
        withContext(NonCancellable) {
            try {
                draftLock.withLock { client.writeLocal("work.draft.${rejected.session}", draft.snapshot()) }
                store.outbox.discard(rejected.request)
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                draft.error = "下書き　" + failureMessage(e)
            }
        }
    }
}

@Composable
internal fun rememberDraft(id: String): WorkDraft {
    val host = LocalWorkHost.current
    val draft = remember(host?.client, host?.store, id) { host?.store?.uploading(id)?.first ?: WorkDraft(id) }
    val key = "work.draft.$id"
    var retry by remember(id) { mutableIntStateOf(0) }
    LaunchedEffect(draft, retry) {
        try {
            draft.error = null
            if (!draft.ready) draftLock.withLock { host?.client?.readLocal(key)?.let(draft::restore) }
            draft.ready = true
            if (host != null) snapshotFlow { draft.snapshot().toString() }.collect { raw ->
                draftLock.withLock { host.client.writeLocal(key, JSONObject(raw)) }
            }
        } catch (e: CancellationException) { throw e }
        catch (e: Exception) { draft.error = "下書き　" + failureMessage(e) }
    }
    val saveScope = (LocalActivity.current as? LifecycleOwner)?.lifecycleScope
    DisposableEffect(draft) {
        onDispose {
            if (draft.ready && host != null && host.store?.uploading(id) == null) {
                val data = draft.snapshot()
                saveScope?.launch { draftLock.withLock { runCatching { host.client.writeLocal(key, data) } } }
            }
        }
    }
    com.aoitalk.mobile.chat.Notice(draft.error, { retry++ })
    return draft
}

private suspend fun upload(client: MobileClient, uri: Uri): AoidotsAttachment {
    val data = client.upload("/api/user/attachments", uri, "file").obj().checked()
    if (data.isNull("name")) data.put("name", data.getString("path").substringAfterLast('/'))
    return AoidotsAttachment(data)
}

private fun Context.chatImage() = File(cacheDir, "chat_images").also { it.mkdirs() }
    .resolve("${UUID.randomUUID()}.jpg")

private fun Context.share(file: File) = FileProvider.getUriForFile(this, "$packageName.updates", file)

// Copy this activity's surface without the attachment sheet or any other app.
private suspend fun Window.capture(file: File): Pair<Int, Int> {
    val bitmap = createBitmap(decorView.width, decorView.height)
    val result = suspendCancellableCoroutine<Int> { continuation ->
        PixelCopy.request(this, bitmap, { continuation.resume(it) }, decorView.handler)
    }
    try {
        if (result != PixelCopy.SUCCESS) throw IOException()
        withContext(Dispatchers.IO) {
            file.outputStream().use { if (!bitmap.compress(Bitmap.CompressFormat.JPEG, 95, it)) throw IOException() }
        }
        return bitmap.width to bitmap.height
    } finally { bitmap.recycle() }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun ReferencePicker(client: MobileClient, project: String?, docs: Boolean, close: () -> Unit, add: (Ref) -> Unit) {
    var query by rememberSaveable { mutableStateOf("") }
    val access by client.permissionRevision.collectAsStateWithLifecycle()
    val online by client.online.collectAsStateWithLifecycle()
    val term = query.trim()
    val title = if (docs) "Docs" else "タスク"
    var personal by rememberSaveable(project, docs) { mutableStateOf(false) }
    val library = if (personal) null else project
    ModalBottomSheet(close, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)) {
        Column(Modifier.fillMaxWidth().imePadding().padding(horizontal = 16.dp)) {
            OutlinedTextField(query, { query = it }, Modifier.fillMaxWidth(), singleLine = true, label = { Text("${title}を検索") })
            if (docs && project != null) {
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    FilterChip(!personal, { personal = false }, { Text("プロジェクト") })
                    FilterChip(personal, { personal = true }, { Text("個人のDocs") })
                }
            }
            if (docs && term.isEmpty()) return@Column
            Load(client, library, access, online, term, fetch = {
                if (term.isNotEmpty()) delay(230)
                if (docs) {
                    val result = client.findDocs(term, library, 200)
                    result.items to result.offline
                } else {
                    val filters = buildMap {
                        project?.let { put("project_id", it) }
                        if (term.isNotEmpty()) put("search", term)
                    }
                    try {
                        val reply = client.taskSummaries(filters, cache = true)
                        reply.array().objects() to reply.offline
                    } catch (e: IOException) {
                        val snapshot = (client as? AuthenticatedClient)?.offlineTaskList(filters - "search", term)
                        (snapshot ?: throw e) to true
                    }
                }
            }) { (rows, cached) ->
                OfflineHint(cached)
                LazyColumn(Modifier.heightIn(min = 160.dp)) {
                    if (rows.isEmpty()) item { Notice("一致する項目がありません") }
                    items(rows) { row ->
                        val content = row.stringOrNull("description_excerpt") ?: row.stringOrNull("description")
                        ItemRow(row.text("title"), row.stringOrNull("parent_title") ?: content) {
                            add(workRef(if (docs) "doc" else "task", row.getString("id"), row.text("title"), content))
                            close()
                        }
                    }
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun WorkComposer(store: WorkStore, room: ChatDetail?, draft: WorkDraft, busy: Boolean = false,
                          project: String? = room?.projectId, today: Boolean = false, send: () -> Unit) {
    val host = LocalWorkHost.current
    val client = host?.client
    val online by store.online.collectAsStateWithLifecycle()
    if (!online && room == null && client != null) {
        val reconnect = rememberAction(client)
        com.aoitalk.mobile.chat.Notice(
            if (reconnect.busy) "接続を確認しています" else "オフライン",
            { reconnect.run { client.get("/api/capabilities", cache = false) } }, "再接続", error = false)
    }
    val ready by store.outbox.ready.collectAsStateWithLifecycle()
    val screenAction = rememberAction(draft)
    val action = store.uploading(draft.id)?.second ?: screenAction
    fun attachFiles(work: suspend () -> Unit) {
        store.upload(draft, action) {
            try {
                work()
            } finally {
                if (draft.ready && client != null) draftLock.withLock {
                    client.writeLocal("work.draft.${draft.id}", draft.snapshot())
                }
            }
        }
    }
    val context = LocalContext.current
    val haptic = LocalHapticFeedback.current
    val window = LocalActivity.current?.window
    var photo by rememberSaveable { mutableStateOf<String?>(null) }
    var menu by remember { mutableStateOf(false) }
    var reference by remember { mutableStateOf<Boolean?>(null) }
    val enabled = draft.ready && !busy && !action.busy && photo == null
    val camera = rememberLauncherForActivityResult(ActivityResultContracts.TakePicture()) { taken ->
        val file = photo?.let(::File)
        photo = null
        if (file != null) {
            if (!taken || client == null) file.delete()
            else attachFiles {
                try {
                    snapshotFlow { draft.ready }.first { it }
                    val attachment = upload(client, context.share(file))
                    draft.files += attachment
                } finally { file.delete() }
            }
        }
    }
    fun addFiles(uris: List<Uri>) {
        if (client != null && uris.isNotEmpty()) attachFiles {
            snapshotFlow { draft.ready }.first { it }
            if (uris.size + draft.files.size > 12) action.message = "添付は12件までです。"
            else for (uri in uris) {
                val attachment = upload(client, uri)
                draft.files += attachment
            }
        }
    }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments(), ::addFiles)
    var recording by remember { mutableStateOf<Job?>(null) }
    fun cancelRecording() {
        recording?.cancel()
        action.message = null
    }
    LifecycleResumeEffect(draft) {
        onPauseOrDispose { if (recording != null) cancelRecording() }
    }
    val voice = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (!granted) action.message = "音声入力にはマイクの許可が必要です。"
        else if (client != null) action.run {
            recording = currentCoroutineContext().job
            try {
                val caps = client.get("/api/mobile-voice/capabilities").obj()
                if (!caps.optBoolean("input_enabled")) { action.message = "音声入力を利用できません"; return@run }
                action.message = "聴き取り中"
                val audio = Speech.record(context, caps.getInt("max_recording_seconds"))
                if (audio == null) { action.message = "声を聞き取れませんでした"; return@run }
                action.message = "文字に変換中"
                val data = JSONObject().put("conversation_session_id", room?.id).put("project_id", project)
                    .put("audio_base64", audio).put("mime_type", "audio/wav")
                val text = client.send("POST", "/api/mobile-voice/transcriptions", data).obj().getString("text").trim()
                currentCoroutineContext().ensureActive()
                if (text.isEmpty()) { action.message = "声を聞き取れませんでした"; return@run }
                draft.append(text)
                action.message = null
            } finally { recording = null }
        }
    }
    val voiceLabel = if (host?.voiceSample == null) "音声入力" else "音声入力の見本"
    fun dictate() {
        val sample = host?.voiceSample
        if (sample != null) draft.append(sample)
        else voice.launch(Manifest.permission.RECORD_AUDIO)
    }
    ActionStatus(action)
    val field = draft.field
    val members = room?.membersFull.orEmpty()
    val mark = if (field.selection.collapsed) tokenAt(field.text, field.selection.start) else null
    var dismissed by remember { mutableStateOf<TextFieldValue?>(null) }
    var highlight by remember(field) { mutableIntStateOf(0) }
    val names = remember(room) {
        val order = room?.members.orEmpty().map { it.handle }
        (members.sortedWith(compareByDescending<ChatMember> { it.state == "running" }
            .thenBy { order.indexOf(it.handle) }).map { it.handle } + "全員").distinct()
    }
    val references = rememberMentionPicker(client, field, project, room?.id, online,
        enabled && field != dismissed && (client != null || mark != null && room != null),
        dismiss = { dismissed = field }, memberStart = mark, hasMembers = room != null,
        completeCommand = { command ->
            val next = command + " " + field.text.trimStart().dropWhile { !it.isWhitespace() }.trimStart()
            draft.field = TextFieldValue(next, TextRange(command.length + 1))
        }) { trigger, item ->
        val ref = when (item.type) {
            MentionKind.TASK -> workRef("task", item.id, item.name, null)
            MentionKind.DOCS -> workRef("doc", item.id, item.name, null)
            MentionKind.FILE -> Ref(JSONObject().put("kind", "file").put("path", item.id).put("label", item.name.take(300)))
            else -> null
        }
        if (ref == null) {
            val (next, cursor) = insertMention(field.text, trigger, item)
            draft.field = TextFieldValue(next, TextRange(cursor))
        } else if (draft.refs.size >= 20) action.message = "参照 20/20件"
        else {
            draft.refs += ref
            draft.field = TextFieldValue(field.text.removeRange(trigger.start, trigger.end), TextRange(trigger.start))
        }
    }
    MentionSuggestList(references)
    val suggestions = if (mark != null && references.members && field.composition == null)
        names.filter { it.startsWith(field.text.substring(mark + 1, field.selection.start), true) } else emptyList()
    fun complete(name: String) {
        if (mark == null) return
        val value = field.text.replaceRange(mark, field.selection.end, "@$name ")
        draft.field = TextFieldValue(value, TextRange(mark + name.length + 2))
    }
    if (mark != null && room != null && field.composition == null && references.members) {
        val query = field.text.substring(mark + 1, field.selection.start)
        var choices by remember(room.id) { mutableStateOf<ChatChoices?>(null) }
        val load = rememberAction(room.id, online)
        LaunchedEffect(load, load.revision) {
            if (online) load.run { choices = store.api.choices() }
        }
        com.aoitalk.mobile.chat.Notice(load.message, { load.refresh() })
        val strip = rememberLazyListState()
        LaunchedEffect(highlight) { if (highlight in suggestions.indices) strip.scrollToItem(highlight) }
        LazyRow(state = strip) {
            itemsIndexed(suggestions) { i, name ->
                FilterChip(i == highlight, { complete(name) }, { Text("@$name") }, enabled = enabled)
            }
            items(choices?.members.orEmpty().filter { !it.disabled && it.handle !in names && it.handle.startsWith(query, true) }) { choice ->
                TextButton({ action.run {
                    val added = store.api.invite(room.id, MemberIn(choice.id))
                    complete(added.handle)
                    store.refresh()
                } }, enabled = enabled && online && choice.off == null) { Text(choice.label + "　" + (choice.off ?: "招く")) }
            }
        }
    }
    draft.reply?.let { reply ->
        InputChip(true, { draft.reply = null; draft.target = null },
            { Text("返信　${reply.handle}　${reply.text}", maxLines = 1, overflow = TextOverflow.Ellipsis) },
            enabled = enabled, trailingIcon = {
                Box(Modifier.semantics { contentDescription = "返信を解除" }) { Mark("close") }
            })
    }
    Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(6.dp),
        verticalAlignment = Alignment.CenterVertically) {
        draft.refs.forEach { ref ->
            val picture = draft.files.find { it.path == ref.picture }
            fun remove() {
                draft.refs -= ref
                ref.picture?.let { path -> draft.files = draft.files.filterNot { it.path == path } }
            }
            DraftAttachment(client, picture?.name ?: ref.label, picture?.path, picture?.mimeType, enabled, ::remove) {
                InputChip(true, ::remove, { Text(ref.label.take(32) + " ×") }, enabled = enabled)
            }
        }
        draft.files.filterNot { file -> draft.refs.any { it.picture == file.path } }.forEach { file ->
            val remove = { draft.files -= file }
            DraftAttachment(client, file.name, file.path, file.mimeType, enabled, remove) {
                InputChip(true, remove, { Text(file.name + " ×") }, enabled = enabled)
            }
        }
    }
    val hasContent = field.text.isNotBlank() || draft.files.isNotEmpty() || draft.refs.isNotEmpty()
    if (room != null && (hasContent || draft.reply != null)) {
        val makers = draft.refs.mapNotNull { ref -> room.made.find { it.id == ref.madeId }?.memberId }
        val reading = Rules.readers("owner", field.text, members.map(::Who), replyTo = draft.target, makers = makers)
        Column(Modifier.heightIn(max = 80.dp).verticalScroll(rememberScrollState())) {
            if (reading.unknown.isNotEmpty()) Text("参加していない名前　" + reading.unknown.joinToString("、"), color = MaterialTheme.colorScheme.error)
            Text(readingLabel(reading.now.map { it to "now" } + reading.later.map { it to "later" }, members),
                style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
    val canSend = enabled && (if (room == null) online else ready) && hasContent
    fun submit() {
        if (canSend &&
            (draft.field.text.isNotBlank() || draft.files.isNotEmpty() || draft.refs.isNotEmpty())) {
            haptic.performHapticFeedback(HapticFeedbackType.Confirm)
            send()
        }
    }
    if (client != null && menu) ModalBottomSheet({ menu = false },
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)) {
        Column(Modifier.verticalScroll(rememberScrollState()).padding(horizontal = 16.dp)) {
            val attach = online && draft.files.size < 12
            val link = draft.refs.size < 20
            if (!online) Notice("オフライン")
            if (draft.files.size >= 12) Notice("添付 12/12件")
            if (!link) Notice("参照 20/20件")
            @Composable
            fun RowScope.Option(title: String, available: Boolean = true, run: () -> Unit) {
                TextButton({
                    menu = false
                    try { run() } catch (_: android.content.ActivityNotFoundException) {
                        action.message = "${title}に対応するアプリがありません。"
                    } catch (_: SecurityException) { action.message = "${title}を利用できません。" }
                }, Modifier.weight(1f).heightIn(min = 48.dp), enabled = available) { Text(title) }
            }
            Row {
                Option("写真", attach) { picker.launch(arrayOf("image/*")) }
                Option("撮影", attach) {
                    val file = context.chatImage()
                    val uri = context.share(file)
                    photo = file.path
                    try { camera.launch(uri) }
                    catch (e: Exception) { photo = null; file.delete(); throw e }
                }
                Option("ファイル", attach) { picker.launch(arrayOf("*/*")) }
            }
            Row {
                Option("画面", attach && link && window != null) {
                    attachFiles {
                        val file = context.chatImage()
                        try {
                            val (w, h) = requireNotNull(window).capture(file)
                            val attachment = upload(client, context.share(file))
                            val label = room?.title ?: if (today) "今日" else "チャット一覧"
                            val ref = Ref(JSONObject().put("kind", "screen").put("own", true)
                                .put("label", "画面　" + label.take(280)).put("quote", label.take(8000))
                                .put("route", room?.let { "work/${it.id}" } ?: if (today) "today" else "work")
                                .put("component", if (today) "TodayScreen" else if (room == null) "WorkList" else "WorkScreen")
                                .put("window", org.json.JSONArray(listOf(w, h))).put("picture", attachment.path))
                            draft.files += attachment
                            draft.refs += ref
                        } finally { file.delete() }
                    }
                }
                Option("Docs", link) { reference = true }
                Option("タスク", link) { reference = false }
            }
            Row { Option(voiceLabel, online) { dictate() } }
            if (members.isNotEmpty()) HorizontalDivider()
            members.forEach { member ->
                ItemRow("@${member.handle}", member.purpose) {
                    menu = false
                    draft.append((if (field.text.isEmpty()) "" else " ") + "@${member.handle} ")
                }
            }
        }
    }
    if (client != null) reference?.let { docs ->
        ReferencePicker(client, project, docs, { reference = null }) { draft.refs += it }
    }
    val colors = MaterialTheme.colorScheme
    val inputLabel = when {
        room == null -> "新しく頼む"
        room.asksOpen.isNotEmpty() -> "別のことを伝える"
        else -> "続けて頼む"
    }
    Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.Bottom) {
        if (client != null) IconButton({ menu = true },
            Modifier.semantics { contentDescription = "添付・音声・宛先" }, enabled) { ChatGlyph("plus") }
        BasicTextField(rememberChatInput(field) { draft.field = it }, Modifier.weight(1f)
            .receiveChatImages(enabled && online && client != null, ::addFiles)
            .semantics { contentDescription = inputLabel }
            .onPreviewKeyEvent { event ->
                if (event.type != KeyEventType.KeyDown || field.composition != null) return@onPreviewKeyEvent false
                when {
                    (event.isCtrlPressed || event.isMetaPressed) && event.key in listOf(Key.Enter, Key.NumPadEnter) -> {
                        if (event.nativeKeyEvent.repeatCount == 0) submit()
                        true
                    }
                    event.isCtrlPressed || event.isMetaPressed || event.isShiftPressed || event.isAltPressed -> false
                    references.key(event) -> true
                    suggestions.isEmpty() -> false
                    event.key == Key.DirectionDown -> { highlight = (highlight + 1) % suggestions.size; true }
                    event.key == Key.DirectionUp -> { highlight = (highlight + suggestions.lastIndex) % suggestions.size; true }
                    event.key == Key.Tab || event.key == Key.Enter -> {
                        if (event.nativeKeyEvent.repeatCount == 0) complete(suggestions[highlight.coerceAtMost(suggestions.lastIndex)])
                        true
                    }
                    else -> false
                }
            }, enabled = enabled, lineLimits = TextFieldLineLimits.MultiLine(maxHeightInLines = 5),
            inputTransformation = InputTransformation.maxLength(100000),
            textStyle = MaterialTheme.typography.bodyMedium.copy(color = colors.onSurface),
            cursorBrush = SolidColor(colors.primary),
            decorator = { input ->
                Box(Modifier.fillMaxWidth().padding(vertical = 4.dp).heightIn(min = 36.dp)
                    .background(colors.surfaceContainer, MaterialTheme.shapes.medium)
                    .border(1.dp, colors.outline, MaterialTheme.shapes.medium)
                    .padding(horizontal = 12.dp, vertical = 7.dp), contentAlignment = Alignment.CenterStart) {
                    if (field.text.isEmpty()) Text(inputLabel, style = MaterialTheme.typography.bodyMedium,
                        color = colors.onSurfaceVariant, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    input()
                }
            })
        if (recording != null) {
            IconButton(::cancelRecording, Modifier.semantics { contentDescription = "音声入力を中止" }) { ChatGlyph("stop") }
        } else if (client != null && !hasContent) {
            IconButton(::dictate, Modifier.semantics { contentDescription = voiceLabel }, enabled && online) {
                Mark("mic")
            }
        } else FilledIconButton(::submit,
            Modifier.semantics { contentDescription = if (online) "送信" else if (room == null) "接続後に送信できます" else "接続時に送信" },
            canSend, colors = IconButtonDefaults.filledIconButtonColors(
                containerColor = MaterialTheme.aoiColors.actionContainer, contentColor = MaterialTheme.aoiColors.onActionContainer
            )) { ChatGlyph("send") }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun NewWork(store: WorkStore, close: () -> Unit, open: (String) -> Unit) {
    val action = rememberAction(store)
    val host = LocalWorkHost.current
    // New work belongs to the project shown in the header.
    val project = host?.client?.projectId?.collectAsStateWithLifecycle()?.value
    var details by rememberSaveable { mutableStateOf<Boolean?>(null) }
    ModalBottomSheet({ if (!action.busy) close() }) {
        Column(Modifier.imePadding().verticalScroll(rememberScrollState()).padding(16.dp)) {
            val draft = rememberDraft("new.")
            val showDetails = details ?: (draft.folder.isNotEmpty() ||
                draft.assignee != null || draft.model != null)
            WorkComposer(store, null, draft, action.busy, project) {
                action.run {
                    val request = ChatStart(draft.field.text, draft.request, projectId = project,
                        folder = draft.folder.takeIf { it.isNotBlank() }, refs = draft.refs, attachments = draft.files,
                        assignee = draft.assignee, model = draft.model)
                    val folder = request.folder?.let { store.api.checkFolder(it) }
                    val created = store.api.start(request.copy(folder = folder))
                    draft.clear()
                    store.refresh()
                    close()
                    open("work/${created.id}")
                }
            }
            ActionStatus(action)
            TextButton({ details = !showDetails }, enabled = draft.ready && !action.busy) {
                Text(if (showDetails) "詳細を閉じる" else "詳しく")
            }
            if (showDetails && !action.busy) {
                FolderField(store, draft.folder) { draft.folder = it }
                WorkerPicker(store, draft.assignee, draft.model) { worker, selected ->
                    draft.assignee = worker
                    draft.model = selected
                }
            }
        }
    }
}

@Composable
internal fun workShare(store: WorkStore?, client: MobileClient, clip: SharedClip?, consume: (SharedClip) -> Unit,
                       close: () -> Unit, open: (String) -> Unit): Boolean {
    if (store == null || clip == null) return false
    var normal by remember(clip) { mutableStateOf(false) }
    if (normal) return false
    val state by store.state.collectAsStateWithLifecycle()
    val online by store.online.collectAsStateWithLifecycle()
    val ready by store.outbox.ready.collectAsStateWithLifecycle()
    val action = rememberAction(clip)
    val request = remember(clip) { UUID.randomUUID().toString() }
    var selected by remember(clip) { mutableStateOf<ChatRow?>(null) }
    AlertDialog(onDismissRequest = { if (!action.busy) normal = true }, title = { Text("共有先") }, text = {
        Column {
            ActionStatus(action)
            if (clip.skipped > 0 || clip.uris.size > 12) Text("添付できない項目があります。")
            else LazyColumn(Modifier.heightIn(max = 320.dp)) {
                if (clip.uris.isNotEmpty()) item {
                    Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        clip.uris.forEach { uri -> key(uri) { DraftAttachment(uri.toUri()) } }
                    }
                }
                items(state.list?.chats.orEmpty(), key = { it.id }) { row ->
                    ItemRow(row.title, row.line, if (selected?.id == row.id) "選択中" else null) { selected = row }
                }
            }
        }
    }, dismissButton = { TextButton({ normal = true }, enabled = !action.busy) { Text("クリップ") } },
        confirmButton = { TextButton({
            val row = selected ?: return@TextButton
            action.run {
                val files = clip.uris.map { upload(client, it.toUri()) }
                if (store.send(row.id, ChatSay(clip.text, request, attachments = files))) {
                    consume(clip)
                    close()
                    open("work/${row.id}")
                } else action.message = "送信箱を確認できません"
            }
        }, enabled = !action.busy && ready && selected != null && (online || clip.uris.isEmpty())) { Text("送信") } })
    return true
}

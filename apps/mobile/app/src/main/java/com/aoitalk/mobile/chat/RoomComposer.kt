package com.aoitalk.mobile.chat

import com.aoitalk.mobile.Reveal
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.input.TextFieldLineLimits
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.input.key.*
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.aoiColors
import kotlinx.coroutines.CancellationException

@Composable
internal fun ChatGlyph(kind: String, glyphSize: Dp = 21.dp) {
    val ink = LocalContentColor.current
    Canvas(Modifier.size(glyphSize)) {
        val d = size.minDimension / 24f
        fun line(x: Int, y: Int, endX: Int, endY: Int) {
            drawLine(ink, Offset(x * d, y * d), Offset(endX * d, endY * d), 2 * d, StrokeCap.Round)
        }
        when (kind) {
            "back" -> { line(4,12,20,12); line(4,12,11,5); line(4,12,11,19) }
            "edit" -> {
                line(4,16,16,4); line(16,4,20,8); line(20,8,8,20); line(8,20,3,21); line(3,21,4,16)
                line(13,7,17,11)
            }
            "microphone", "recording" -> {
                drawRoundRect(ink, Offset(9*d, 2*d), Size(6*d, 12*d),
                    androidx.compose.ui.geometry.CornerRadius(3*d), style = Stroke(2*d))
                drawArc(ink, 0f, 180f, false, Offset(5*d,4*d), Size(14*d,14*d), style = Stroke(2*d))
                line(12,18,12,22)
                line(9,22,15,22)
                if (kind == "recording") drawCircle(ink, 2.6f*d, Offset(20*d, 4*d))
            }
            "voice", "muted" -> {
                drawArc(ink, 180f, 180f, false, Offset(3*d,3*d), Size(18*d,18*d), style = Stroke(2*d))
                drawRect(ink, Offset(2*d,12*d), Size(5*d,8*d))
                drawRect(ink, Offset(17*d,12*d), Size(5*d,8*d))
                if (kind == "muted") line(2,2,22,22)
            }
            "plus" -> { line(4,12,20,12); line(12,4,12,20) }
            "send" -> { line(12,4,12,20); line(12,4,5,11); line(12,4,19,11) }
            "stop" -> drawRect(ink, Offset(6*d,6*d), Size(12*d,12*d))
            "more" -> listOf(5,12,19).forEach { drawCircle(ink, 1.8f*d, Offset(12*d,it*d)) }
            "close" -> { line(6,6,18,18); line(18,6,6,18) }
            "menu" -> { line(4,6,20,6); line(4,12,20,12); line(4,18,20,18) }
            "body" -> {
                drawCircle(ink, 3.4f*d, Offset(12*d,5*d), style = Stroke(2*d))
                line(12,9,12,15); line(5,11,19,11); line(12,15,8,21); line(12,15,16,21)
            }
            "search" -> {
                drawCircle(ink, 6*d, Offset(10*d,10*d), style = Stroke(2*d))
                line(15,15,20,20)
            }
        }
    }
}

@Composable
internal fun CommandSuggestList(
    matches: List<CommandHint>,
    highlighted: Int,
    failed: Boolean,
    list: LazyListState,
    onAccept: (CommandHint) -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    LazyColumn(Modifier.fillMaxWidth().heightIn(max = 144.dp), state = list) {
        itemsIndexed(matches, key = { _, hint -> hint.token }) { index, hint ->
            Row(
                Modifier.fillMaxWidth()
                    .background(if (index == highlighted) colors.secondaryContainer else colors.surface)
                    .clickable { onAccept(hint) }
                    .heightIn(min = 44.dp)
                    .padding(horizontal = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Text(
                    hint.token,
                    style = MaterialTheme.typography.labelLarge,
                    color = colors.primary,
                    maxLines = 1,
                    modifier = Modifier.widthIn(max = 130.dp),
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    hint.label,
                    style = MaterialTheme.typography.bodySmall,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
        if (failed) item { Note("追加のスキルを取得できませんでした。", Modifier.padding(8.dp)) }
    }
    HorizontalDivider(color = colors.outlineVariant.copy(alpha = 0.55f))
}

@Composable
internal fun RoomComposer(
    client: MobileClient, room: Room, online: Boolean, sending: Boolean, editable: Boolean,
    edit: (Composer) -> Unit, open: (String) -> Unit, voice: () -> Unit, stop: () -> Unit, send: () -> Unit,
    attach: (List<android.net.Uri>) -> Unit,
    characterMode: Boolean = false,
) {
    val draft = room.draft
    val thread = room.thread
    val direct = room.direct
    val readOnly = direct && room.state.awaiting
    val ready = room.canSubmit(sending)
    val focus = remember { FocusRequester() }
    val appearance = LocalAppearance.current
    val preferences by appearance.state.collectAsStateWithLifecycle()
    var field by remember { mutableStateOf(TextFieldValue(draft.text, TextRange(draft.text.length))) }
    // External edits and acknowledged sends replace the value. During typing retain
    // the Android IME composition, selection and cursor instead of forcing the end.
    val input = draft.inputValue(field)
    var allCommands by remember { mutableStateOf(false) }
    var slashDismissed by remember(draft.text) { mutableStateOf(false) }
    var mentionDismissed by remember(draft.text) { mutableStateOf(false) }

    val slashPrefix = if (!direct && !slashDismissed && input.selection.collapsed) {
        detectSlashPrefix(input.text, input.selection.end)
    } else null
    val slashExpanded = !direct && (slashPrefix != null || allCommands)
    val picker = rememberMentionPicker(client, input, thread.projectId, thread.id.takeUnless { thread.local }, online,
        !direct && !mentionDismissed && !slashExpanded, dismiss = { mentionDismissed = true }) { trigger, item ->
        val (nextText, nextCursor) = insertMention(input.text, trigger, item)
        field = TextFieldValue(nextText, TextRange(nextCursor))
        edit(draft.copy(text = nextText, mentions = retainedMentions(nextText, draft.mentions + item)))
        focus.requestFocus()
    }

    var skills by remember(client, thread.projectId) { mutableStateOf<List<CommandHint>?>(null) }
    var skillFailed by remember(client, thread.projectId) { mutableStateOf(false) }
    LaunchedEffect(client, thread.projectId, slashExpanded, online) {
        if (!slashExpanded || !online || skills != null) return@LaunchedEffect
        skillFailed = false
        try {
            val query = thread.projectId?.let { mapOf("project_id" to it) }.orEmpty()
            skills = skillHints(client.get("/api/skills", query).obj().checked().children("skills"))
        } catch (e: Exception) {
            if (e is CancellationException) throw e
            skillFailed = true
        }
    }
    val matches = remember(skills, slashExpanded, slashPrefix, allCommands) {
        if (!slashExpanded) emptyList() else (builtInHints + skills.orEmpty()).filter {
            allCommands || slashPrefix == null || it.token.startsWith(slashPrefix, ignoreCase = true)
        }.sortedByDescending { !allCommands && it.token.equals(slashPrefix, true) }
    }
    var highlighted by remember(matches) { mutableIntStateOf(0) }
    val list = rememberLazyListState()
    LaunchedEffect(highlighted, matches) {
        if (matches.isNotEmpty()) list.scrollToItem(highlighted.coerceIn(0, matches.lastIndex))
    }

    val colors = MaterialTheme.colorScheme
    fun inputText(text: String, cursor: Int = text.length, updatedDraft: Composer = draft) {
        val safeCursor = cursor.coerceIn(0, text.length)
        field = TextFieldValue(text, TextRange(safeCursor))
        edit(updatedDraft.copy(text = text, mentions = retainedMentions(text, updatedDraft.mentions)))
        allCommands = false
        focus.requestFocus()
    }
    fun acceptCommand(command: CommandHint) {
        val prefix = draft.text.trimStart()
        val existing = if (slashPrefix != null || composerCommand(prefix) != null)
            prefix.dropWhile { !it.isWhitespace() }.trimStart() else draft.text
        when (composerCommand(command.token)) {
            ComposerCommand.PROJECT -> {
                inputText(existing, existing.length, draft.copy(includeProject = !draft.includeProject))
            }
            ComposerCommand.RESEARCH -> {
                inputText(existing, existing.length, draft.copy(deepResearch = !draft.deepResearch))
            }
            else -> {
                val next = command.token + " " + existing
                inputText(next, command.token.length + 1)
            }
        }
    }
    fun dismiss() {
        allCommands = false
        if (slashPrefix != null) slashDismissed = true
    }
    BackHandler(slashExpanded) { dismiss() }
    val prefix = draft.text.trimStart()
    val selected = if (direct || slashPrefix != null) null else composerCommand(prefix)?.takeIf { it.kind != CommandKind.TOGGLE }
    Column(Modifier.fillMaxWidth().background(colors.surface)) {
        Reveal(slashExpanded && (matches.isNotEmpty() || skillFailed)) {
            CommandSuggestList(matches, highlighted, skillFailed, list, ::acceptCommand)
        }
        MentionSuggestList(picker)
        if (selected != null || (!direct && (draft.includeProject || draft.deepResearch))) {
            FlowRow(
                Modifier.fillMaxWidth().padding(horizontal = 8.dp),
                horizontalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                if (selected != null) {
                    TextButton(
                        { inputText(prefix.drop(selected.token.length).trimStart()) },
                        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 0.dp),
                        modifier = Modifier.semantics { contentDescription = "選択中のコマンドを解除" },
                    ) { Text(selected.label + "　×") }
                }
                if (!direct && draft.includeProject) {
                    TextButton(
                        { edit(draft.copy(includeProject = false)) },
                        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 0.dp),
                        modifier = Modifier.semantics { contentDescription = "プロジェクト参照を解除" },
                    ) { Text("プロジェクト参照　×") }
                }
                if (!direct && draft.deepResearch) {
                    TextButton(
                        { edit(draft.copy(deepResearch = false)) },
                        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 0.dp),
                        modifier = Modifier.semantics { contentDescription = "Deep Researchを解除" },
                    ) { Text("Deep Research　×") }
                }
            }
        }
        ComposerInput(input, { next ->
            field = next
            if (next.text != draft.text) {
                allCommands = false
                edit(draft.copy(text = next.text, mentions = retainedMentions(next.text, draft.mentions)))
            }
        }, direct, readOnly, Modifier.focusRequester(focus)
            .receiveChatImages(online && !room.busy && !room.loading && !readOnly, attach)
            .onPreviewKeyEvent { event ->
                if (event.type != KeyEventType.KeyDown || input.composition != null || event.isAltPressed)
                    return@onPreviewKeyEvent false
                when {
                    (event.key == Key.Enter || event.key == Key.NumPadEnter) && (event.isCtrlPressed || event.isMetaPressed) -> {
                        if (ready && event.nativeKeyEvent.repeatCount == 0) send()
                        true
                    }
                    event.isCtrlPressed || event.isMetaPressed || event.isShiftPressed -> false
                    slashExpanded && event.key == Key.Escape -> { dismiss(); true }
                    slashExpanded && matches.isNotEmpty() && event.key == Key.DirectionDown -> {
                        highlighted = (highlighted + 1) % matches.size; true
                    }
                    slashExpanded && matches.isNotEmpty() && event.key == Key.DirectionUp -> {
                        highlighted = (highlighted + matches.lastIndex) % matches.size; true
                    }
                    slashExpanded && matches.isNotEmpty() && (event.key == Key.Tab || event.key == Key.Enter) -> {
                        if (event.nativeKeyEvent.repeatCount == 0) acceptCommand(matches[highlighted.coerceIn(0, matches.lastIndex)])
                        true
                    }
                    else -> picker.key(event)
                }
            })
        ComposerActions(room, online, sending, edit, open, voice, stop, send) { hide ->
            MenuAction("ファイルを添付", hide, online && !readOnly && draft.files.size < 8) { open("attach") }
            if (!direct) {
                MenuAction("コマンドとスキル", hide) { slashDismissed = false; allCommands = true; focus.requestFocus() }
                MenuAction(
                    if (draft.deepResearch) "Deep Research を解除" else "Deep Research", hide
                ) { edit(draft.copy(deepResearch = !draft.deepResearch)) }
                if (thread.projectId != null) MenuAction(
                    if (draft.includeProject) "プロジェクト参照を解除" else "プロジェクトを参照", hide
                ) { edit(draft.copy(includeProject = !draft.includeProject)) }
            }
            if (!direct && !characterMode) {
                preferences.settings?.let { settings ->
                    DropdownMenuItem(
                        text = { Text("送信前に意図を確認") },
                        trailingIcon = { Switch(checked = settings.intent, onCheckedChange = null) },
                        enabled = !preferences.busy,
                        onClick = { hide(); appearance.save(settings.copy(intent = !settings.intent)) },
                    )
                }
            }
            if (thread.local) MenuAction("直接接続", hide, editable) { open("direct") }
            MenuAction("チャットの設定", hide) { open("appearance") }
        }
    }
}

internal fun Room.canSubmit(sending: Boolean): Boolean =
    sending && (draft.text.isNotBlank() || draft.files.isNotEmpty()) && !(direct && state.awaiting)

internal fun Composer.inputValue(field: TextFieldValue): TextFieldValue =
    if (text == field.text) field else TextFieldValue(text, TextRange(text.length))

internal fun Room.composerModelLabel(): String = when {
    direct -> "端末から直接"
    draft.model?.provider == LOCAL_LLM ->
        (draft.model.status?.let { "$it　" } ?: "") + draft.model.label
    else -> draft.model?.label?.substringAfter(" / ") ?: "モデルを選択"
}

@Composable
internal fun ComposerInput(
    value: TextFieldValue,
    onValueChange: (TextFieldValue) -> Unit,
    direct: Boolean,
    readOnly: Boolean,
    modifier: Modifier = Modifier,
) {
    val colors = MaterialTheme.colorScheme
    val placeholder = if (direct) "直接接続先にメッセージ" else "メッセージ"
    val style = MaterialTheme.typography.bodyMedium.copy(fontSize = 15.sp, lineHeight = 21.sp)
    BasicTextField(
        state = rememberChatInput(value, onValueChange),
        modifier = modifier.fillMaxWidth().semantics { contentDescription = placeholder },
        readOnly = readOnly,
        lineLimits = TextFieldLineLimits.MultiLine(maxHeightInLines = 5),
        textStyle = style.copy(color = colors.onSurface),
        cursorBrush = SolidColor(colors.primary),
        decorator = { field ->
            Box(
                Modifier.fillMaxWidth().heightIn(min = 36.dp)
                    .padding(start = 14.dp, end = 14.dp, top = 8.dp, bottom = 4.dp),
                contentAlignment = Alignment.CenterStart,
            ) {
                if (value.text.isEmpty()) {
                    Text(placeholder, color = colors.onSurfaceVariant, style = style,
                        maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
                field()
            }
        },
    )
}

@Composable
internal fun ComposerChip(
    label: String,
    action: String,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    showCaret: Boolean = true,
    onClick: () -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    Surface(
        onClick = onClick,
        enabled = enabled,
        modifier = modifier.minimumInteractiveComponentSize().height(40.dp)
            .semantics { contentDescription = "$action。現在は$label" },
        shape = RoundedCornerShape(10.dp),
        color = colors.surfaceContainerHigh,
        border = BorderStroke(1.dp, colors.outlineVariant),
    ) {
        Row(
            Modifier.padding(horizontal = 8.dp),
            horizontalArrangement = Arrangement.spacedBy(4.dp, Alignment.CenterHorizontally),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                label,
                Modifier.weight(1f, fill = false),
                color = if (enabled) colors.onSurface else colors.onSurfaceVariant,
                style = MaterialTheme.typography.labelMedium,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            if (showCaret) {
                Text("▾", style = MaterialTheme.typography.labelSmall, color = colors.onSurfaceVariant)
            }
        }
    }
}

@Composable
internal fun ComposerActions(
    room: Room, online: Boolean, sending: Boolean,
    edit: (Composer) -> Unit, open: (String) -> Unit, voice: () -> Unit, stop: () -> Unit, send: () -> Unit,
    tools: @Composable (hide: () -> Unit) -> Unit,
) {
    val draft = room.draft
    val colors = MaterialTheme.colorScheme
    val aoi = MaterialTheme.aoiColors
    var menu by remember { mutableStateOf(false) }
    Row(
        Modifier.fillMaxWidth().padding(horizontal = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Box {
            IconButton({ menu = true }, enabled = !room.busy,
                modifier = Modifier.semantics { contentDescription = "ツールとコマンドを開く" }) {
                ChatGlyph("plus", 21.dp)
            }
            DropdownMenu(menu, { menu = false }) { tools { menu = false } }
        }
        if (!room.direct && !room.thread.local) {
            IconButton(voice, enabled = online && sending && !room.state.awaiting,
                modifier = Modifier.semantics { contentDescription = "音声会話" }) {
                ChatGlyph("voice", 20.dp)
            }
        }
        // Model and effort sit side by side at the start. A short model name keeps
        // them adjacent; a long one shrinks only the model chip. Send stays at the end.
        Row(
            Modifier.weight(1f),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Box(Modifier.weight(1f, fill = false)) {
                ComposerChip(
                    room.composerModelLabel(),
                    if (room.direct) "直接接続" else "モデルを選択",
                ) { open(if (room.direct) "direct" else "models") }
            }
            if (!room.direct && !draft.model?.efforts.isNullOrEmpty()) {
                Box {
                    var picking by remember(draft.model) { mutableStateOf(false) }
                    ComposerChip(effortLabel(draft.effort), "推論の強さを選択", Modifier.widthIn(max = 96.dp)) {
                        picking = true
                    }
                    DropdownMenu(picking, { picking = false }) {
                        draft.model.efforts.forEach { effort ->
                            DropdownMenuItem(
                                text = { Text(effortLabel(effort)) },
                                trailingIcon = { if (draft.effort == effort) Text("✓") },
                                onClick = { picking = false; edit(draft.copy(effort = effort)) },
                            )
                        }
                    }
                }
            }
        }
        if (room.state.awaiting) FilledIconButton(stop, enabled = !room.busy,
            modifier = Modifier.semantics { contentDescription = "応答を停止" },
            colors = IconButtonDefaults.filledIconButtonColors(
                containerColor = colors.errorContainer, contentColor = colors.onErrorContainer,
            )) { ChatGlyph("stop", 18.dp) }
        else FilledIconButton(send, enabled = room.canSubmit(sending),
            modifier = Modifier.semantics { contentDescription = "送信" },
            colors = IconButtonDefaults.filledIconButtonColors(
                containerColor = aoi.actionContainer,
                contentColor = aoi.onActionContainer,
                disabledContainerColor = colors.surfaceContainerHighest,
                disabledContentColor = colors.onSurfaceVariant.copy(alpha = 0.55f),
            )) { ChatGlyph("send", 20.dp) }
    }
}

// Effort names stay as the provider sends them (low/medium/high/xhigh…). Only the
// unset state is localized.
internal fun effortLabel(value: String?): String = when (value) {
    null, "default" -> "既定"
    else -> value
}

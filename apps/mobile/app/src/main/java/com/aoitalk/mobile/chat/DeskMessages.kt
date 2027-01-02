package com.aoitalk.mobile.chat

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.input.TextFieldLineLimits
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.key.*
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.aoitalk.mobile.Mark
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.Reveal
import com.aoitalk.mobile.aoiColors
import kotlinx.coroutines.CancellationException

@Composable
internal fun deskBlue(): Color = MaterialTheme.aoiColors.deskAccent

internal fun deskOrigins(lines: List<Line>): Map<String, Int> = buildMap {
    lines.forEachIndexed { index, line ->
        if (line.role == "user" && !line.clientId.isNullOrBlank()) put(line.clientId, index)
    }
}

internal fun deskExcerpt(raw: String): String {
    val text = raw.trim().replace(Regex("\\s+"), " ")
    return if (text.codePointCount(0, text.length) > 22) text.substring(0, text.offsetByCodePoints(0, 22)) + "…" else text
}

private fun clock(raw: String) = messageTime(raw)

@Composable
internal fun DeskPill(label: String, color: Color = MaterialTheme.colorScheme.onSurfaceVariant) {
    Text(label, modifier = Modifier.border(1.dp, color.copy(alpha = .55f), RoundedCornerShape(50))
        .padding(horizontal = 6.dp, vertical = 1.dp), style = MaterialTheme.typography.labelSmall, color = color)
}

@Composable
internal fun DeskUserRow(text: String, time: String = "", highlight: Boolean = false, pending: Boolean = false) {
    val colors = MaterialTheme.colorScheme
    Column(Modifier.fillMaxWidth().padding(vertical = 7.dp), horizontalAlignment = Alignment.End,
        verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(listOf("あなた", clock(time)).filter { it.isNotEmpty() }.joinToString("　"),
            style = MaterialTheme.typography.labelSmall, color = colors.onSurfaceVariant)
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
            Spacer(Modifier.fillMaxWidth(.15f))
            Surface(Modifier.weight(1f, fill = false),
                shape = RoundedCornerShape(10.dp, 10.dp, 3.dp, 10.dp),
                color = if (highlight) colors.secondaryContainer else colors.surfaceVariant.copy(alpha = .56f),
                border = androidx.compose.foundation.BorderStroke(1.dp, if (highlight) colors.primary else colors.outlineVariant)) {
                SelectableMessage(enabled = pending) {
                    Text(text, Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                        style = MaterialTheme.typography.bodyMedium.copy(lineHeight = 21.sp))
                }
            }
        }
    }
}

@Composable
private fun DeskAvatar() {
    val color = deskBlue()
    Box(Modifier.size(32.dp).border(1.dp, color, RoundedCornerShape(8.dp)), contentAlignment = Alignment.Center) {
        CompositionLocalProvider(LocalContentColor provides color) { Mark("dots") }
    }
}

private val taskStatuses = mapOf("open" to "オープン", "todo" to "オープン", "in_progress" to "進行中",
    "blocked" to "保留要因あり", "on_hold" to "保留中", "review" to "レビュー中", "closed" to "完了",
    "cancelled" to "キャンセル")

/** Where a related card leads. A blank id never opens anything. */
internal fun deskCardRoute(card: DeskCard): String? = when {
    card.id.isBlank() -> null
    card.type == "chat" || card.type == "card" -> "work/" + card.id
    card.type == "task" -> "tasks/" + card.id
    card.type == "doc" -> "docs/" + card.id
    else -> null
}

internal fun deskCardNote(card: DeskCard): String = when (card.type) {
    "task" -> listOfNotNull("タスク", card.status?.let { taskStatuses[it] ?: it }).joinToString("・")
    "doc" -> "Docs"
    else -> card.status?.let { com.aoitalk.mobile.work.statusLabel(it) } ?: "仕事のチャット"
}

@Composable
internal fun DeskCards(
    cards: List<DeskCard>,
    open: (String) -> Unit,
    modifier: Modifier = Modifier,
    client: MobileClient? = null,
    online: Boolean = true,
    onWorkRuleUpdated: (WorkRuleProposal) -> Unit = {},
) {
    val colors = MaterialTheme.colorScheme
    val jobs = com.aoitalk.mobile.work.LocalWorkHost.current?.store?.state?.collectAsState()?.value?.list?.chats.orEmpty()
    Column(modifier, verticalArrangement = Arrangement.spacedBy(6.dp)) {
        cards.forEach { card ->
            val job = jobs.find { (card.type == "chat" && it.id == card.id) || (card.type == "card" && it.cardId == card.id) }
            if (job != null) {
                com.aoitalk.mobile.work.WorkRow(job, open)
                return@forEach
            }
            if (card.type == "work_rule" && card.workRule != null) {
                key(card.workRule.proposalId) {
                    WorkRuleCard(
                        proposal = card.workRule,
                        client = client,
                        online = online,
                        onUpdated = onWorkRuleUpdated,
                    )
                }
            } else {
                val shape = RoundedCornerShape(8.dp)
                val kind = when (card.type) { "task" -> "タスク"; "doc" -> "Docs"; else -> "チャット" }
                Column(Modifier.fillMaxWidth().border(1.dp, colors.outlineVariant, shape)
                    .background(colors.surfaceVariant.copy(alpha = .35f), shape)
                    .clickable(role = Role.Button, onClick = { deskCardRoute(card)?.let(open) })
                    .heightIn(min = 48.dp).padding(horizontal = 12.dp, vertical = 8.dp),
                    verticalArrangement = Arrangement.Center) {
                    Text(card.title.ifBlank { kind }, style = MaterialTheme.typography.labelLarge,
                        maxLines = 2, overflow = TextOverflow.Ellipsis)
                    Text(deskCardNote(card), style = MaterialTheme.typography.labelSmall, color = colors.onSurfaceVariant,
                        maxLines = 2, overflow = TextOverflow.Ellipsis)
                }
            }
        }
    }
}

@Composable
internal fun DeskReply(
    row: Line, origin: String?, jump: () -> Unit, open: (String) -> Unit,
    client: MobileClient? = null, online: Boolean = true,
    threadId: String? = null,
    onWorkRuleUpdated: (WorkRuleProposal) -> Unit = {},
) {
    val colors = MaterialTheme.colorScheme
    val body = remember(row.text, colors.primary, colors.surfaceVariant) {
        conversationMarkup(row.text, colors.primary, colors.surfaceVariant)
    }
    Row(Modifier.fillMaxWidth().padding(vertical = 7.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        DeskAvatar()
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(row.author ?: if (row.role == "assistant") "AoiDots" else "システム",
                    color = deskBlue(), style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.Bold)
                if (origin == null) Note(clock(row.time))
            }
            if (origin != null) {
                Text("元の依頼を表示「" + deskExcerpt(origin) + "」", Modifier.fillMaxWidth()
                    .clickable(role = Role.Button, onClick = jump).heightIn(min = 40.dp)
                    .padding(horizontal = 10.dp, vertical = 10.dp), maxLines = 1, overflow = TextOverflow.Ellipsis,
                    style = MaterialTheme.typography.labelLarge, color = colors.primary)
                Note(clock(row.time))
            }
            if (row.failed) Text("応答に失敗しました", style = MaterialTheme.typography.labelMedium, color = colors.error)
            if (body.isNotBlank()) SelectableMessage(enabled = threadId == null) {
                Text(body, Modifier.fillMaxWidth().padding(vertical = 4.dp),
                    style = MaterialTheme.typography.bodyMedium.copy(fontSize = 15.sp, lineHeight = 22.sp))
            }
            MessageAttachments(client, row, threadId)
            if (row.cards.isNotEmpty()) DeskCards(
                row.cards, open, Modifier.padding(top = 4.dp),
                client = client, online = online, onWorkRuleUpdated = onWorkRuleUpdated,
            )
            row.model?.let { Note(it) }
        }
    }
}

internal val Line.isDeskDispatch get() = role == "user" && kind == "task_dispatch" && cards.isNotEmpty()

/** A request started from a Task shows the Task, not the instructions sent with it. */
@Composable
internal fun DeskDispatchRow(
    row: Line, open: (String) -> Unit,
    client: MobileClient? = null, online: Boolean = true,
    onWorkRuleUpdated: (WorkRuleProposal) -> Unit = {},
) {
    Column(Modifier.fillMaxWidth().padding(vertical = 7.dp), horizontalAlignment = Alignment.End,
        verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(listOf("あなた", clock(row.time)).filter { it.isNotEmpty() }.joinToString("　"),
            style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        DeskCards(
            row.cards, open, Modifier.fillMaxWidth(.85f),
            client = client, online = online, onWorkRuleUpdated = onWorkRuleUpdated,
        )
    }
}

/** 「自動」, or the model the owner picked for this conversation. */
@Composable
internal fun DeskModelPicker(models: DeskModels?, enabled: Boolean, load: () -> Unit, choose: (String?) -> Unit) {
    var expanded by remember { mutableStateOf(false) }
    val label = models?.label ?: "自動"
    Box {
        TextButton({ expanded = true; load() }, enabled = enabled,
            contentPadding = PaddingValues(horizontal = 8.dp),
            modifier = Modifier.heightIn(min = 48.dp).semantics { contentDescription = "窓口のモデル：$label" }) {
            Text(label, Modifier.widthIn(max = 92.dp), maxLines = 1, overflow = TextOverflow.Ellipsis,
                style = MaterialTheme.typography.labelMedium)
        }
        DropdownMenu(expanded, { expanded = false }) {
            val selected = models?.selected
            DropdownMenuItem({ Text((if (selected == null) "✓ " else "") + "自動") },
                { expanded = false; choose(null) })
            models?.models?.forEachIndexed { index, model ->
                DropdownMenuItem({ Text((if (selected == model.id) "✓ " else "") + "${index + 1}. " + model.label) },
                    { expanded = false; choose(model.id) }, enabled = !model.disabled)
            }
        }
    }
}

@Composable
internal fun DeskComposer(
    text: String, edit: (String) -> Unit, ready: Boolean, placeholder: String, label: String,
    readOnly: Boolean, send: () -> Unit, beforeSend: @Composable () -> Unit = {},
    client: MobileClient? = null, online: Boolean = true, sessionId: String? = null,
    above: @Composable () -> Unit = {}, beforeText: @Composable () -> Unit = {},
    attach: (List<android.net.Uri>) -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    val focus = remember { FocusRequester() }
    var field by remember { mutableStateOf(TextFieldValue(text, TextRange(text.length))) }
    val input = if (text == field.text) field else TextFieldValue(text, TextRange(text.length))
    var slashDismissed by remember(text) { mutableStateOf(false) }
    var mentionDismissed by remember(text) { mutableStateOf(false) }

    val slashPrefix = if (!readOnly && !slashDismissed && input.selection.collapsed) {
        detectSlashPrefix(input.text, input.selection.end)
    } else null
    val slashExpanded = slashPrefix != null


    var skills by remember(client) { mutableStateOf<List<CommandHint>?>(null) }
    var skillFailed by remember(client) { mutableStateOf(false) }
    LaunchedEffect(client, slashExpanded, online) {
        if (client == null || !slashExpanded || !online || skills != null) return@LaunchedEffect
        skillFailed = false
        try {
            skills = skillHints(
                client.get("/api/skills").obj().checked().children("skills"),
                extraTokens = deskExtraHints.mapTo(mutableSetOf()) { it.token },
            )
        } catch (e: Exception) {
            if (e is CancellationException) throw e
            skillFailed = true
        }
    }
    val matches = remember(skills, slashExpanded, slashPrefix) {
        if (!slashExpanded) emptyList()
        else (deskExtraHints + builtInHints + skills.orEmpty()).filter {
            it.token.startsWith(slashPrefix, ignoreCase = true)
        }.sortedByDescending { it.token.equals(slashPrefix, true) }
    }
    var highlighted by remember(matches) { mutableIntStateOf(0) }
    val slashList = rememberLazyListState()
    LaunchedEffect(highlighted, matches) {
        if (matches.isNotEmpty()) slashList.scrollToItem(highlighted.coerceIn(0, matches.lastIndex))
    }

    fun applyText(nextText: String, cursor: Int = nextText.length) {
        val safeCursor = cursor.coerceIn(0, nextText.length)
        field = TextFieldValue(nextText, TextRange(safeCursor))
        edit(nextText)
        focus.requestFocus()
    }
    fun acceptCommand(command: CommandHint) {
        val trimmed = text.trimStart()
        val existing = if (slashPrefix != null || trimmed.startsWith('/')) {
            trimmed.dropWhile { !it.isWhitespace() }.trimStart()
        } else text
        val next = command.token + " " + existing
        applyText(next, command.token.length + 1)
    }
    val picker = rememberMentionPicker(client, input, null, sessionId, online,
        !readOnly && client != null && !mentionDismissed && !slashExpanded, dismiss = { mentionDismissed = true }) { trigger, item ->
        val (nextText, nextCursor) = insertMention(input.text, trigger, item)
        applyText(nextText, nextCursor)
    }
    fun dismiss() { slashDismissed = true }
    BackHandler(slashExpanded) { dismiss() }

    val trimmed = text.trimStart()
    val leadingToken = trimmed.takeWhile { !it.isWhitespace() }
    val selectedHint = if (slashPrefix != null || leadingToken.isBlank() || leadingToken.lowercase() in referenceCommands) null else {
        (deskExtraHints + builtInHints).firstOrNull { it.token.equals(leadingToken, ignoreCase = true) }
    }

    Column(Modifier.fillMaxWidth().background(colors.surface)) {
        HorizontalDivider(color = colors.outlineVariant)
        Reveal(slashExpanded && (matches.isNotEmpty() || skillFailed)) {
            CommandSuggestList(matches, highlighted, skillFailed, slashList, ::acceptCommand)
        }
        MentionSuggestList(picker)
        if (selectedHint != null) {
            TextButton(
                { applyText(trimmed.drop(selectedHint.token.length).trimStart()) },
                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 0.dp),
                modifier = Modifier.semantics { contentDescription = "選択中のコマンドを解除" },
            ) { Text(selectedHint.label + "　×") }
        }
        above()
        Row(Modifier.fillMaxWidth().background(colors.surface).padding(start = 8.dp, end = 6.dp, top = 8.dp, bottom = 8.dp),
            horizontalArrangement = Arrangement.spacedBy(4.dp), verticalAlignment = Alignment.Bottom) {
            val shape = RoundedCornerShape(5.dp)
            beforeText()
            BasicTextField(rememberChatInput(input) { next ->
                field = next
                if (next.text != text) edit(next.text)
            }, Modifier.weight(1f).heightIn(min = 48.dp, max = 140.dp)
                .receiveChatImages(online && !readOnly, attach)
                .focusRequester(focus)
                .background(colors.background, shape).border(1.dp, colors.outline, shape)
                .semantics { contentDescription = "AoiDots へのメッセージ" }
                .onPreviewKeyEvent { event ->
                    if (event.type != KeyEventType.KeyDown || input.composition != null || event.isAltPressed)
                        return@onPreviewKeyEvent false
                    when {
                        ready && (event.key == Key.Enter || event.key == Key.NumPadEnter) && (event.isCtrlPressed || event.isMetaPressed) -> {
                            if (event.nativeKeyEvent.repeatCount == 0) send()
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
                }.padding(horizontal = 12.dp, vertical = 8.dp),
                readOnly = readOnly, lineLimits = TextFieldLineLimits.MultiLine(maxHeightInLines = 6),
                cursorBrush = SolidColor(colors.primary),
                textStyle = MaterialTheme.typography.bodyLarge.copy(color = colors.onSurface),
                decorator = { fieldContent ->
                    Box {
                        if (text.isEmpty()) Text(placeholder, color = colors.onSurfaceVariant, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        fieldContent()
                    }
                })
            beforeSend()
            FilledIconButton(send, enabled = ready, modifier = Modifier.semantics { contentDescription = label }) {
                val color = LocalContentColor.current
                Canvas(Modifier.size(22.dp)) {
                    val u = size.width / 24f
                    drawPath(Path().apply {
                        moveTo(2*u, 2*u); lineTo(23*u, 12*u); lineTo(2*u, 22*u)
                        lineTo(2*u, 14*u); lineTo(17*u, 12*u); lineTo(2*u, 10*u); close()
                    }, color)
                }
            }
        }
    }
}

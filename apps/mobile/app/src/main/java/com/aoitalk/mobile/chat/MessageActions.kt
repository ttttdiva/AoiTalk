package com.aoitalk.mobile.chat

import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.awaitLongPressOrCancellation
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
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.semantics.*
import androidx.compose.ui.unit.dp

/** Pending/streaming text still has native selection. Saved messages offer selection in the menu. */
@Composable
internal fun SelectableMessage(enabled: Boolean, content: @Composable () -> Unit) {
    if (enabled) SelectionContainer(content = content) else content()
}

// Leave short taps to the bubble, links and attachments. Consume the release after a hold.
private fun Modifier.messageHold(open: () -> Unit) = semantics {
    onLongClick("発言の操作を表示") { open(); true }
}.pointerInput(open) {
    awaitEachGesture {
        val down = awaitFirstDown(requireUnconsumed = false)
        if (awaitLongPressOrCancellation(down.id) != null) {
            open()
            do {
                val event = awaitPointerEvent(PointerEventPass.Initial)
                event.changes.forEach { it.consume() }
            } while (event.changes.any { it.pressed })
        }
    }
}

@Composable
internal fun MessageActions(
    row: Line, session: String?, userId: String?, reactions: MessageReactions,
    tools: (@Composable (Line, () -> Unit) -> Unit)?,
    own: Boolean = row.role == "user",
    onDelete: (() -> Unit)? = null,
    content: @Composable (open: () -> Unit) -> Unit,
) {
    var menu by remember { mutableStateOf(false) }
    var picker by remember { mutableStateOf(false) }
    var selecting by remember { mutableStateOf(false) }
    var undo by remember { mutableStateOf<Boolean>(false) }
    val context = LocalContext.current
    val haptic = LocalHapticFeedback.current
    val items = if (session != null) reactions.visible(session, row) else emptyList()
    val toggle: (String) -> Unit = { emoji ->
        menu = false
        picker = false
        if (session != null) reactions.toggle(session, row, emoji)
    }
    val canDelete = row.canDelete && session != null && onDelete != null
    Box(Modifier.fillMaxWidth(), contentAlignment = if (own) Alignment.TopEnd else Alignment.TopStart) {
        Column(Modifier.fillMaxWidth().messageHold {
            haptic.performHapticFeedback(HapticFeedbackType.LongPress)
            menu = true
        }) { content { menu = true } }
        DropdownMenu(menu, { menu = false }) {
            val close = { menu = false }
            if (session != null) {
                QuickReactions(toggle) { menu = false; picker = true }
                HorizontalDivider()
            }
            if (row.text.isNotBlank() && (tools != null || !row.isDeskDispatch)) {
                MenuAction("コピー", close) { copy(context, row.text) }
                MenuAction("テキストを選択", close) { selecting = true }
            }
            tools?.invoke(row, close)
            if (canDelete) {
                HorizontalDivider()
                MenuAction("削除", close, enabled = true) { onDelete?.invoke() }
            }
        }
    }
    if (items.isNotEmpty()) {
        ReactionChips(items, userId, own, tools == null, toggle)
    }
    if (picker) ReactionPicker(toggle) { picker = false }
    if (selecting) AlertDialog(
        onDismissRequest = { selecting = false },
        title = { Text("テキストを選択") },
        text = { SelectionContainer { Text(row.text, Modifier.verticalScroll(rememberScrollState())) } },
        confirmButton = { TextButton({ selecting = false }) { Text("閉じる") } },
    )
}

@Composable
private fun ReactionChips(
    reactions: List<MessageReaction>, userId: String?, own: Boolean, desk: Boolean, toggle: (String) -> Unit,
) {
    var details by remember { mutableStateOf<String?>(null) }
    val colors = MaterialTheme.colorScheme
    FlowRow(
        Modifier.fillMaxWidth().padding(start = if (desk && !own) 42.dp else 0.dp, bottom = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp, if (own) Alignment.End else Alignment.Start),
    ) {
        reactions.forEach { reaction ->
            val mine = userId != null && reaction.includes(userId)
            val emoji = reaction.emoji
            val shape = RoundedCornerShape(16.dp)
            Box(
                Modifier.heightIn(min = 44.dp).widthIn(min = 48.dp)
                    .semantics {
                        selected = mine
                        contentDescription = "$emoji、${reaction.users.size}人"
                    }
                    .combinedClickable(
                        onClickLabel = if (mine) "リアクションを外す" else "リアクションを付ける",
                        onClick = { toggle(emoji) },
                        onLongClickLabel = "リアクションした人を表示",
                        onLongClick = { details = emoji },
                    ),
                contentAlignment = Alignment.Center,
            ) {
                Surface(
                    shape = shape,
                    color = if (mine) colors.primaryContainer else colors.surfaceVariant,
                    contentColor = if (mine) colors.onPrimaryContainer else colors.onSurfaceVariant,
                    border = if (mine) androidx.compose.foundation.BorderStroke(1.dp, colors.primary) else null,
                ) {
                    Text("$emoji  ${reaction.users.size}", Modifier.padding(horizontal = 10.dp, vertical = 6.dp),
                        style = MaterialTheme.typography.bodyMedium)
                }
            }
        }
    }
    reactions.find { it.emoji == details }?.let { reaction ->
        AlertDialog(
            onDismissRequest = { details = null },
            title = { Text("${reaction.emoji}  ${reaction.users.size}人") },
            text = {
                LazyColumn {
                    items(reaction.users) { user ->
                        Text(user.name + if (user.id == userId) "（あなた）" else "",
                            Modifier.fillMaxWidth().padding(vertical = 8.dp))
                    }
                }
            },
            confirmButton = { TextButton({ details = null }) { Text("閉じる") } },
        )
    }
}

package com.aoitalk.mobile.chat

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.clickable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.LinkAnnotation
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextLinkStyles
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.withLink
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import java.time.Duration
import java.util.Locale

/** A lone user's name adds nothing to a one-to-one chat; groups keep it to tell speakers apart. */
internal fun showAuthorLabel(role: String, group: Boolean): Boolean = role != "user" || group

/**
 * Matches Web's isPeopleChat (group chat without AI character roles) and also
 * covers group rooms where another person joined.
 */
internal fun Thread.isPeopleChat(): Boolean = group && (groupCharacters.isEmpty() || sharedWithPeople)

/**
 * Single rule for whether a message belongs to the current signed-in user.
 * Matches Web Timeline.tsx: in a people chat, only messages from [actor]
 * (or legacy rows without sender_id) count as own.
 */
internal fun isOwnMessage(row: Line, actor: String?, peopleChat: Boolean): Boolean =
    row.role == "user" && (!peopleChat || row.senderId.isNullOrBlank() || (!actor.isNullOrBlank() && row.senderId == actor))

/**
 * Reply time since the request it answers, plus generation speed where the
 * server recorded it. Only plain replies that directly follow a user message
 * get a time; tok/s is shown only when generation_metrics has it.
 */
internal fun tokenCount(value: Long): String = when {
    value >= 100_000 -> "${(value + 500) / 1000}k"
    value >= 10_000 -> String.format(Locale.ROOT, "%.1fk", value / 1000.0)
    else -> String.format(Locale.ROOT, "%,d", value)
}

internal fun replySpeed(row: Line, previous: Line?): String? {
    if (row.role != "assistant" || row.kind != "message") return null
    val parts = mutableListOf<String>()
    if (previous?.role == "user") {
        val asked = timeOf(previous.time)
        val answered = timeOf(row.time)
        if (asked != null && answered != null) {
            val ms = Duration.between(asked, answered).toMillis()
            if (ms in 1..3_599_999) parts += if (ms < 60_000) String.format(Locale.ROOT, "%.1f秒", ms / 1000.0)
                else "${ms / 60_000}分${(ms % 60_000) / 1000}秒"
        }
    }
    row.inputTokens?.let { parts += "入力 " + tokenCount(it) }
    row.outputTokens?.let { output ->
        parts += "出力 " + tokenCount(output) +
            (if (row.reasoningIncluded == true) row.reasoningTokens?.let { "（推論 " + tokenCount(it) + "）" } ?: "" else "")
    }
    if (row.reasoningIncluded != true) row.reasoningTokens?.let { parts += "推論 " + tokenCount(it) }
    row.tokensPerSecond?.let { parts += String.format(Locale.ROOT, "%.1f tok/s", it) }
    return parts.joinToString(" · ").ifEmpty { null }
}

/**
 * Find the user message to resend when retrying a failed assistant turn.
 * Prefer the linked user turn, falling back to the nearest sendable one.
 */
internal fun retryTargetUserMessage(
    lines: List<Line>,
    failedMessageId: String,
    actor: String? = null,
    peopleChat: Boolean = false,
): Line? {
    val index = lines.indexOfFirst { it.id == failedMessageId }
    if (index < 0) return null
    val failed = lines[index]
    if (!failed.failed || failed.role != "assistant") return null
    fun sendable(line: Line) = isOwnMessage(line, actor, peopleChat) && (line.text.isNotBlank() || line.attachments.isNotEmpty())
    val preceding = lines.subList(0, index)
    failed.parent?.let { parentId ->
        preceding.lastOrNull { it.id == parentId && sendable(it) }?.let { return it }
    }
    return preceding.lastOrNull(::sendable)
}

@Composable
internal fun ConversationTurn(
    row: Line, author: String, own: Boolean, separate: Boolean, focused: Boolean,
    openMenu: (() -> Unit)? = null,
    group: Boolean = false,
    speed: String? = null,
    onRetry: (() -> Unit)? = null,
    retryEnabled: Boolean = true,
    attachments: @Composable () -> Unit,
    showAvatar: Boolean = false,
    person: Person? = null,
    isGroupChat: Boolean = false,
) {
    val otherPerson = row.role == "user" && !own
    val showAuthor = showAuthorLabel(row.role, group || otherPerson)
    val colors = MaterialTheme.colorScheme
    var expanded by remember(row.id) { mutableStateOf(false) }
    val body = remember(row.text, row.role, colors.primary, colors.surfaceVariant) {
        if (row.role == "user") AnnotatedString(row.text)
        else conversationMarkup(row.text, colors.primary, colors.surfaceVariant)
    }
    
    // Get avatar initial and color from person
    val displayPersonName = person?.name?.takeIf { it.isNotBlank() } ?: author
    val avatarInitial = displayPersonName.trim().firstOrNull()?.uppercase() ?: "?"
    val avatarColor: Int = person?.avatarColor() ?: Person(author, author, null, null, null).avatarColor()
    val nameColor = parseHexColor(person?.nameColor) ?: if (own) colors.onSurface else colors.tertiary
    val nameFont = nameFontFamily(person?.nameFont)
    val showGroupAvatar = showAvatar && isGroupChat
    val avatarShown = showGroupAvatar || (showAvatar && !own && !isGroupChat && group)

    Column(Modifier.fillMaxWidth().padding(top = if (separate || showGroupAvatar) 6.dp else 0.dp, bottom = 8.dp),
        horizontalAlignment = if (own) Alignment.End else Alignment.Start) {
        if (expanded || focused) Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                if (showAuthor || showGroupAvatar) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        if (avatarShown) {
                            PersonAvatar(initial = avatarInitial, color = avatarColor, size = 24.dp)
                            Spacer(Modifier.width(6.dp))
                        }
                        Text(displayPersonName, fontWeight = FontWeight.SemiBold, fontFamily = nameFont,
                            style = MaterialTheme.typography.labelLarge,
                            maxLines = 1, overflow = TextOverflow.Ellipsis, color = nameColor)
                    }
                }
                row.model?.let { Text(it, maxLines = 1, overflow = TextOverflow.Ellipsis,
                    style = MaterialTheme.typography.labelSmall, color = colors.onSurfaceVariant) }
            }
            if (row.kind == "report") Note("進捗報告　")
            Note(messageTime(row.time))
            speed?.let { Note("　" + it) }
            if (openMenu != null) IconButton(openMenu, Modifier.size(44.dp)
                .semantics { contentDescription = "発言の操作" }) { ChatGlyph("more") }
        } else {
            val name = displayPersonName.takeIf { showGroupAvatar || (showAuthor && separate && (otherPerson || row.author != null)) }
            val meta = listOfNotNull(
                messageTime(row.time).takeIf { it.isNotEmpty() },
                speed,
            ).joinToString("　")
            if (name != null || meta.isNotEmpty()) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = if (own) Arrangement.End else Arrangement.Start,
                    modifier = Modifier.padding(start = if (own) 0.dp else 2.dp,
                        end = if (own) 4.dp else 0.dp, bottom = 2.dp),
                ) {
                    if (avatarShown && !own) {
                        PersonAvatar(initial = avatarInitial, color = avatarColor, size = 22.dp)
                        Spacer(Modifier.width(6.dp))
                    }
                    val label = buildAnnotatedString {
                        if (name != null) {
                            withStyle(SpanStyle(color = nameColor, fontWeight = FontWeight.SemiBold, fontFamily = nameFont)) {
                                append(name)
                            }
                            if (meta.isNotEmpty()) append("　")
                        }
                        if (meta.isNotEmpty()) append(meta)
                    }
                    Text(label, style = MaterialTheme.typography.labelSmall,
                        color = colors.onSurfaceVariant, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    if (avatarShown && own) {
                        Spacer(Modifier.width(6.dp))
                        PersonAvatar(initial = avatarInitial, color = avatarColor, size = 22.dp)
                    }
                }
            }
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = if (own) Arrangement.End else Arrangement.Start,
            verticalAlignment = Alignment.CenterVertically) {
            if (own) Spacer(Modifier.fillMaxWidth(.12f))
            Surface(
                modifier = (if (own || otherPerson) Modifier.weight(1f, fill = false) else Modifier.fillMaxWidth())
                    .clickable(onClickLabel = "発言の操作を表示") { expanded = !expanded },
                shape = RoundedCornerShape(16.dp),
                color = when {
                    focused -> colors.secondaryContainer
                    own -> colors.primaryContainer
                    otherPerson -> colors.tertiaryContainer
                    else -> Color.Transparent
                },
                contentColor = when {
                    focused -> colors.onSecondaryContainer
                    own -> colors.onPrimaryContainer
                    otherPerson -> colors.onTertiaryContainer
                    else -> colors.onSurface
                },
            ) {
                Column(Modifier.padding(horizontal = if (own || otherPerson || focused) 12.dp else 2.dp,
                    vertical = if (own || otherPerson || focused) 8.dp else 0.dp)) {
                    if (row.failed) Text("応答に失敗しました", color = colors.error, style = MaterialTheme.typography.labelMedium)
                    if (body.isNotBlank()) SelectableMessage(enabled = openMenu == null) {
                        Text(body, style = MaterialTheme.typography.bodyMedium.copy(fontSize = 15.sp, lineHeight = 22.sp))
                    }
                    attachments()
                }
            }
            if (otherPerson) Spacer(Modifier.fillMaxWidth(.12f))
        }
        if (row.failed && row.role == "assistant" && onRetry != null) {
            TextButton(onRetry, enabled = retryEnabled) { Text("再試行") }
        }
    }
}

@Composable
internal fun PersonAvatar(
    initial: String,
    color: Int,
    size: androidx.compose.ui.unit.Dp = 32.dp,
) {
    Box(
        Modifier.size(size)
            .clip(CircleShape)
            .background(Color(color)),
        contentAlignment = Alignment.Center,
    ) {
        Text(initial, color = androidx.compose.ui.graphics.Color.White, fontWeight = FontWeight.Bold, fontSize = (size.value * 0.4).sp)
    }
}

private val markupPattern = Regex("""`([^`\n]+)`|\*\*([^*\n]+)\*\*|\[([^\]\n]{1,256})\]\((https?://[^\s)]{1,2048})\)""")

/** Format only completed, explicit Markdown. Do not resolve remote media or execute embedded HTML. */
internal fun conversationMarkup(source: String, primary: Color, surface: Color) = buildAnnotatedString {
    val code = SpanStyle(fontFamily = FontFamily.Monospace, background = surface)
    val bold = SpanStyle(fontWeight = FontWeight.Bold)
    val link = TextLinkStyles(style = SpanStyle(color = primary, textDecoration = TextDecoration.Underline))
    var fence: String? = null
    source.lineSequence().forEachIndexed { index, line ->
        if (index != 0) append('\n')
        val marker = line.trimStart().take(3)
        if (marker == "```" || marker == "~~~") {
            if (fence == null) fence = marker else if (marker == fence) fence = null
            withStyle(code) { append(line) }
        } else if (fence != null) withStyle(code) { append(line) }
        else {
            val level = line.takeWhile { it == '#' }.length
            val heading = level in 1..6 && line.getOrNull(level) == ' '
            val text = when {
                heading -> line.drop(level + 1)
                line.startsWith("- ") || line.startsWith("* ") -> "• " + line.drop(2)
                else -> line
            }
            if (heading) pushStyle(bold.copy(fontSize = (20 - level.coerceAtMost(4)).sp))
            var offset = 0
            markupPattern.findAll(text).forEach { item ->
                append(text.substring(offset, item.range.first))
                when {
                    item.groups[1] != null -> withStyle(code) { append(item.groupValues[1]) }
                    item.groups[2] != null -> withStyle(bold) { append(item.groupValues[2]) }
                    else -> withLink(LinkAnnotation.Url(item.groupValues[4], link)) { append(item.groupValues[3]) }
                }
                offset = item.range.last + 1
            }
            append(text.substring(offset))
            if (heading) pop()
        }
    }
}

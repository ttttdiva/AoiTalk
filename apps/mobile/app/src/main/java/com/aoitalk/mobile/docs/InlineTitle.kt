package com.aoitalk.mobile.docs

import androidx.compose.foundation.gestures.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.isAltPressed
import androidx.compose.ui.input.key.isCtrlPressed
import androidx.compose.ui.input.key.isMetaPressed
import androidx.compose.ui.input.key.isShiftPressed
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.input.pointer.*
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.OffsetMapping
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.input.TransformedText
import androidx.compose.ui.text.input.VisualTransformation
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.aoitalk.mobile.MobileClient
import kotlinx.coroutines.*
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

internal fun clampFieldValue(current: TextFieldValue, newText: String): TextFieldValue {
    val max = newText.length
    val start = current.selection.start.coerceIn(0, max)
    val end = current.selection.end.coerceIn(0, max)
    val comp = current.composition?.let { range ->
        val cs = range.start.coerceIn(0, max)
        val ce = range.end.coerceIn(cs, max)
        if (cs < ce) TextRange(cs, ce) else null
    }
    return current.copy(text = newText, selection = TextRange(start, end), composition = comp)
}

internal fun commitCompositionAndEnter(draft: InlineEdits.Draft, onEnter: (InlineEdits.Draft) -> Unit) {
    if (draft.fieldValue.composition != null) {
        draft.fieldValue = draft.fieldValue.copy(composition = null)
    }
    onEnter(draft)
}

internal fun extractHandoffTyped(anchorText: String, anchorCursor: Int, shadowText: String): String {
    val cursor = anchorCursor.coerceIn(0, anchorText.length)
    val prefix = anchorText.substring(0, cursor)
    val suffix = anchorText.substring(cursor)
    if (shadowText.startsWith(prefix) && shadowText.endsWith(suffix) &&
        shadowText.length >= prefix.length + suffix.length
    ) {
        return shadowText.substring(prefix.length, shadowText.length - suffix.length)
    }
    var p = 0
    val minLen = minOf(anchorText.length, shadowText.length)
    while (p < minLen && anchorText[p] == shadowText[p]) p++
    var s = 0
    while (s < minLen - p && anchorText[anchorText.length - 1 - s] == shadowText[shadowText.length - 1 - s]) s++
    val end = (shadowText.length - s).coerceAtLeast(p)
    return shadowText.substring(p, end)
}

internal fun dispatchInlineTitleKeyEvent(
    handoff: OutlineSession?,
    nodeId: String,
    draft: InlineEdits.Draft,
    handoffShadow: TextFieldValue?,
    noMod: Boolean,
    isTab: Boolean,
    isShiftPressed: Boolean,
    isEnter: Boolean,
    onEnter: ((InlineEdits.Draft) -> Unit)?,
    onIndent: ((InlineEdits.Draft) -> Unit)?,
    onOutdent: ((InlineEdits.Draft) -> Unit)?,
): Boolean {
    val currentHandoff = handoff?.takeIf { it.isRedirectingFrom(nodeId) }
    val currentValue = if (currentHandoff != null) (handoffShadow ?: draft.fieldValue) else draft.fieldValue
    if (currentValue.composition != null) return false
    return when {
        noMod && isTab -> {
            if (currentHandoff != null) {
                if (isShiftPressed) currentHandoff.outdentActive() else currentHandoff.indentActive()
                true
            } else {
                val handler = if (isShiftPressed) onOutdent else onIndent
                if (handler != null) {
                    handler(draft)
                    true
                } else false
            }
        }
        noMod && !isShiftPressed && isEnter -> {
            if (currentHandoff != null) {
                currentHandoff.onEnterActive(fromNodeId = nodeId, currentShadow = handoffShadow)
                true
            } else if (onEnter != null) {
                onEnter(draft)
                true
            } else false
        }
        else -> false
    }
}

internal fun dispatchInlineTitleValueChange(
    handoff: OutlineSession?,
    nodeId: String,
    draft: InlineEdits.Draft,
    next: TextFieldValue,
    offline: Boolean,
    setShadow: (TextFieldValue?) -> Unit,
    onEnter: ((InlineEdits.Draft) -> Unit)?,
) {
    val currentHandoff = handoff?.takeIf { it.isRedirectingFrom(nodeId) }
    if (currentHandoff != null) {
        val normalized = next.text.replace("\r\n", "\n").replace('\r', '\n')
        if (next.composition == null && '\n' in normalized) {
            val parts = normalized.split('\n')
            var accum = ""
            for (i in parts.indices) {
                accum += parts[i]
                val shadowNoNl = TextFieldValue(accum, TextRange(accum.length))
                setShadow(shadowNoNl)
                currentHandoff.forwardShadowText(nodeId, accum, offline)
                if (i < parts.lastIndex) {
                    currentHandoff.onEnterActive(fromNodeId = nodeId, currentShadow = shadowNoNl)
                }
            }
        } else {
            setShadow(next)
            currentHandoff.forwardShadowText(nodeId, next.text, offline)
        }
        return
    }
    if (onEnter != null && next.composition == null && ('\n' in next.text || '\r' in next.text)) {
        val normalized = next.text.replace("\r\n", "\n").replace('\r', '\n')
        if (normalized.count { it == '\n' } == 1 && normalized.replace("\n", "") == draft.value) {
            val nlPos = normalized.indexOf('\n')
            draft.fieldValue = TextFieldValue(draft.value, TextRange(nlPos))
            onEnter(draft)
            return
        }
    }
    draft.changeValue(next, offline)
}

internal fun dispatchInlineTitleImeEnter(
    handoff: OutlineSession?,
    nodeId: String,
    draft: InlineEdits.Draft,
    handoffShadow: TextFieldValue?,
    onEnter: ((InlineEdits.Draft) -> Unit)?,
    onDoneFallback: (() -> Unit)? = null,
) {
    val currentHandoff = handoff?.takeIf { it.isRedirectingFrom(nodeId) }
    if (currentHandoff != null) {
        currentHandoff.commitActiveCompositionAndEnter(fromNodeId = nodeId, currentShadow = handoffShadow)
    } else if (onEnter != null) {
        commitCompositionAndEnter(draft, onEnter)
    } else {
        onDoneFallback?.invoke()
    }
}

private class FixedDisplayTransformation(private val display: String) : VisualTransformation {
    override fun filter(text: AnnotatedString): TransformedText {
        val originalLen = text.length
        val displayLen = display.length
        return TransformedText(
            AnnotatedString(display),
            object : OffsetMapping {
                override fun originalToTransformed(offset: Int): Int = offset.coerceIn(0, displayLen)
                override fun transformedToOriginal(offset: Int): Int = offset.coerceIn(0, originalLen)
            },
        )
    }
}

internal class InlineEdits(val client: MobileClient, private val debounceScope: CoroutineScope? = null) : ViewModel() {
    private val drafts = mutableMapOf<String, Draft>()

    fun existing(id: String): Draft? = drafts[id]

    fun draft(node: Node): Draft {
        val old = drafts[node.id]
        if (old != null && (old.isLocalDraft || old.createQueued || old.pending ||
                old.base.localQueued || old.base.updated == node.updated ||
                (old.base.updated.orEmpty() > node.updated.orEmpty()))) return old
        return Draft(node).also { drafts[node.id] = it }
    }

    fun draftForNew(node: Node, initialText: String = "", cursorAtStart: Boolean = false): Draft {
        val cursor = if (cursorAtStart) 0 else initialText.length
        return Draft(node).apply {
            isLocalDraft = true
            fieldValue = TextFieldValue(initialText, TextRange(cursor))
        }.also { drafts[node.id] = it }
    }

    fun discard(id: String) {
        drafts.remove(id)?.cancelTimer()
    }

    inner class Draft(var base: Node) {
        var fieldValue by mutableStateOf(TextFieldValue(base.title, TextRange(base.title.length)))
        val value: String get() = fieldValue.text
        var problem by mutableStateOf<String?>(null)
        var queued by mutableStateOf(false)
        var isLocalDraft: Boolean = false
        var createQueued: Boolean = false
        var needsSortOrderResolution: Boolean = false
        var onNodeUpdated: ((Node) -> Unit)? = null
        var onFirstText: ((Draft) -> Unit)? = null
        private var timer: Job? = null
        private val saveMutex = Mutex()
        private var saving = false
        private var offline = false
        val pending get() = isLocalDraft || createQueued || saving || queued || value != base.title || problem != null

        fun cancelTimer() {
            timer?.cancel()
            timer = null
        }

        fun change(next: String, local: Boolean) {
            changeValue(TextFieldValue(next, TextRange(next.length)), local)
        }

        fun changeValue(next: TextFieldValue, local: Boolean) {
            val textChanged = next.text != fieldValue.text
            fieldValue = next
            offline = local
            if (!textChanged) return
            problem = null
            if (isLocalDraft) {
                if (!createQueued && titleValid(next.text)) {
                    onFirstText?.invoke(this)
                }
                return
            }
            timer?.cancel()
            timer = (debounceScope ?: viewModelScope).launch { delay(750); flush() }
        }

        suspend fun flushNow(): Boolean {
            timer?.cancel()
            timer = null
            if (isLocalDraft) return false
            return saveMutex.withLock {
                while (problem == null && value != base.title) {
                    val title = value
                    if (!titleValid(title)) {
                        problem = "空白以外の文字を含む1行で入力してください（2万文字まで）"
                        return@withLock false
                    }
                    saving = true
                    try {
                        val patch = editData(base, title, base.content.orEmpty(), base.description)
                        val useOffline = offline || base.localQueued
                        val sent = client.commit(Mutation("update", base.id, patch, base.updated), useOffline) { result ->
                            base = mergeNode(result, previous = base)
                        }
                        if (!sent) {
                            queued = true
                            base = Node(
                                org.json.JSONObject(base.raw.toString()).put("title", title),
                                localQueued = base.localQueued,
                            )
                        }
                        onNodeUpdated?.invoke(base)
                        if (value == title && base.title != title) {
                            fieldValue = clampFieldValue(fieldValue, base.title)
                        }
                    } catch (e: CancellationException) {
                        throw e
                    } catch (_: Exception) {
                        problem = "保存できませんでした。下書きを保持しています"
                        return@withLock false
                    } finally {
                        saving = false
                    }
                }
                problem == null
            }
        }

        fun flush() {
            if (isLocalDraft || saving || problem != null || value == base.title) return
            viewModelScope.launch { flushNow() }
        }

        fun retry() {
            problem = null
            if (isLocalDraft) onFirstText?.invoke(this) else flush()
        }
    }
}

// Observe before BasicTextField consumes taps. Leave cursor placement, IME and drags to Compose.
private fun Modifier.enterNode(id: String, open: () -> Unit) = semantics {
    customActions = listOf(CustomAccessibilityAction("ノードを開く") { open(); true })
}.pointerInput(id) {
    var last = -1L
    var point = Offset.Zero
    awaitEachGesture {
        val down = awaitFirstDown(false, PointerEventPass.Initial)
        var tap = true
        do {
            val event = awaitPointerEvent(PointerEventPass.Initial)
            val change = event.changes.first()
            if (event.changes.size != 1 || (change.position - down.position).getDistance() > viewConfiguration.touchSlop ||
                change.uptimeMillis - down.uptimeMillis >= viewConfiguration.longPressTimeoutMillis) tap = false
            if (!change.pressed) {
                if (tap && last >= 0 && down.uptimeMillis - last in
                    viewConfiguration.doubleTapMinTimeMillis..viewConfiguration.doubleTapTimeoutMillis &&
                    (point - down.position).getDistance() <= viewConfiguration.touchSlop * 4) {
                    change.consume()
                    last = -1
                    open()
                } else {
                    last = if (tap) change.uptimeMillis else -1
                    point = down.position
                }
            }
        } while (change.pressed)
    }
}

@Composable
internal fun InlineTitle(
    edits: InlineEdits,
    node: Node,
    offline: Boolean,
    style: TextStyle,
    focusRequester: FocusRequester? = null,
    handoff: OutlineSession? = null,
    onFocusChange: ((Boolean) -> Unit)? = null,
    onEnter: ((InlineEdits.Draft) -> Unit)? = null,
    onIndent: ((InlineEdits.Draft) -> Unit)? = null,
    onOutdent: ((InlineEdits.Draft) -> Unit)? = null,
    onBlurEmpty: (() -> Unit)? = null,
    onDraftBound: ((InlineEdits.Draft) -> Unit)? = null,
    open: (() -> Unit)? = null,
) {
    val draft = remember(edits, node.id, node.updated) { edits.draft(node) }
    SideEffect { onDraftBound?.invoke(draft) }
    val focus = LocalFocusManager.current
    var hadFocus by remember(node.id) { mutableStateOf(false) }
    val activeHandoff = handoff?.takeIf { it.isRedirectingFrom(node.id) }
    val redirecting = activeHandoff != null
    var handoffShadow by remember(node.id) { mutableStateOf<TextFieldValue?>(null) }
    LaunchedEffect(redirecting) {
        if (!redirecting) handoffShadow = null
    }
    DisposableEffect(draft) {
        onDispose {
            if (!draft.isLocalDraft) draft.flush()
        }
    }
    val gestures = if (open == null) Modifier else Modifier.enterNode(node.id) {
        draft.flush()
        focus.clearFocus()
        open()
    }
    val shownValue = if (redirecting) (handoffShadow ?: draft.fieldValue) else draft.fieldValue
    val keyMod = if (onEnter != null || onIndent != null || onOutdent != null || handoff != null) {
        Modifier.onPreviewKeyEvent { event ->
            if (event.type != KeyEventType.KeyDown) return@onPreviewKeyEvent false
            dispatchInlineTitleKeyEvent(
                handoff = handoff,
                nodeId = node.id,
                draft = draft,
                handoffShadow = handoffShadow,
                noMod = !event.isCtrlPressed && !event.isAltPressed && !event.isMetaPressed,
                isTab = event.key == Key.Tab,
                isShiftPressed = event.isShiftPressed,
                isEnter = event.key == Key.Enter || event.key == Key.NumPadEnter,
                onEnter = onEnter,
                onIndent = onIndent,
                onOutdent = onOutdent,
            )
        }
    } else Modifier
    val requesterMod = if (focusRequester != null) Modifier.focusRequester(focusRequester) else Modifier
    val visualTransformation = if (redirecting && handoffShadow != null) {
        remember(draft.fieldValue.text) { FixedDisplayTransformation(draft.fieldValue.text) }
    } else VisualTransformation.None
    BasicTextField(
        value = shownValue,
        onValueChange = { next ->
            dispatchInlineTitleValueChange(
                handoff = handoff,
                nodeId = node.id,
                draft = draft,
                next = next,
                offline = offline,
                setShadow = { handoffShadow = it },
                onEnter = onEnter,
            )
        },
        visualTransformation = visualTransformation,
        modifier = Modifier.fillMaxWidth()
            .then(requesterMod)
            .then(keyMod)
            .then(gestures)
            .onFocusChanged { state ->
                if (state.isFocused) {
                    hadFocus = true
                    onFocusChange?.invoke(true)
                } else if (hadFocus) {
                    hadFocus = false
                    handoffShadow = null
                    onFocusChange?.invoke(false)
                    if (draft.isLocalDraft && !draft.createQueued && draft.value.isBlank()) {
                        onBlurEmpty?.invoke()
                    } else {
                        draft.flush()
                    }
                }
            },
        textStyle = style.copy(color = MaterialTheme.colorScheme.onSurface),
        keyboardOptions = KeyboardOptions(imeAction = if (onEnter != null) ImeAction.Next else ImeAction.Done),
        keyboardActions = KeyboardActions(
            onNext = {
                dispatchInlineTitleImeEnter(
                    handoff = handoff,
                    nodeId = node.id,
                    draft = draft,
                    handoffShadow = handoffShadow,
                    onEnter = onEnter,
                )
            },
            onDone = {
                dispatchInlineTitleImeEnter(
                    handoff = handoff,
                    nodeId = node.id,
                    draft = draft,
                    handoffShadow = handoffShadow,
                    onEnter = onEnter,
                    onDoneFallback = { focus.clearFocus() },
                )
            },
        ),
        cursorBrush = SolidColor(MaterialTheme.colorScheme.primary),
    )
    draft.problem?.let {
        Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
        if (titleValid(draft.value)) TextButton({ draft.retry() }) { Text("再試行") }
    }
    if (draft.queued) Text("端末に保存済み", style = MaterialTheme.typography.bodySmall)
}

package com.aoitalk.mobile

import android.widget.Toast
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.input.TextFieldLineLimits
import androidx.compose.foundation.text.input.TextFieldState
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.autofill.ContentDataType
import androidx.compose.ui.autofill.FillableData
import androidx.compose.ui.autofill.createFromText
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDataType
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.fillableData
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.collectLatest

/** The only bar of an open file: back, the name, then icons. It replaces the workspace header. */
@Composable
internal fun FileBar(
    name: String, back: () -> Unit, rename: (() -> Unit)? = null, actions: @Composable RowScope.() -> Unit = {},
) {
    Row(Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surface).heightIn(min = 56.dp)
        .padding(horizontal = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        IconButton(back, Modifier.size(44.dp).semantics { contentDescription = "戻る" }) { Mark("back") }
        Text(name, Modifier.weight(1f)
            .then(if (rename != null) Modifier.clickable(onClickLabel = "名前を変更", onClick = rename) else Modifier)
            .padding(horizontal = 6.dp, vertical = 12.dp),
            maxLines = 1, overflow = TextOverflow.MiddleEllipsis, fontSize = 18.sp, fontWeight = FontWeight.SemiBold)
        actions()
    }
}

/** The same bar while the name itself is being edited. */
@Composable
internal fun FileNameBar(name: String, accepts: (String) -> Boolean, cancel: () -> Unit, submit: (String) -> Unit) {
    val colors = MaterialTheme.colorScheme
    val focus = remember { FocusRequester() }
    var value by remember(name) {
        val stem = name.lastIndexOf('.').takeIf { it > 0 } ?: name.length
        mutableStateOf(TextFieldValue(name, TextRange(0, stem)))
    }
    LaunchedEffect(focus) { focus.requestFocus() }
    val ready = accepts(value.text)
    Row(Modifier.fillMaxWidth().background(colors.surface).heightIn(min = 56.dp).padding(horizontal = 4.dp),
        verticalAlignment = Alignment.CenterVertically) {
        FileIcon("取消", FileIcons.Close, onClick = cancel)
        Column(Modifier.weight(1f).padding(horizontal = 6.dp)) {
            BasicTextField(value, { value = it }, Modifier.fillMaxWidth().focusRequester(focus)
                .semantics { contentDescription = "新しい名前" }, singleLine = true,
                textStyle = LocalTextStyle.current.copy(color = colors.onSurface, fontSize = 18.sp),
                cursorBrush = SolidColor(colors.primary),
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                keyboardActions = KeyboardActions(onDone = { if (ready) submit(value.text) }))
            Spacer(Modifier.height(4.dp))
            HorizontalDivider(thickness = 2.dp, color = colors.primary)
        }
        FileIcon("名前を確定", FileIcons.Check, ready) { submit(value.text) }
    }
}

/** Shown only when something needs a decision or went wrong. */
@Composable
internal fun FileStrip(text: String, actions: @Composable RowScope.() -> Unit = {}) {
    val colors = MaterialTheme.colorScheme
    Row(Modifier.fillMaxWidth().background(colors.errorContainer).padding(start = 16.dp, end = 4.dp)
        .heightIn(min = 48.dp).semantics { liveRegion = LiveRegionMode.Polite },
        verticalAlignment = Alignment.CenterVertically) {
        CompositionLocalProvider(LocalContentColor provides colors.onErrorContainer) {
            Text(text, Modifier.weight(1f).padding(vertical = 8.dp), style = MaterialTheme.typography.bodyMedium)
            actions()
        }
    }
}

@Composable
internal fun RowScope.StripAction(label: String, enabled: Boolean = true, run: () -> Unit) {
    TextButton(run, enabled = enabled, contentPadding = PaddingValues(horizontal = 10.dp),
        colors = ButtonDefaults.textButtonColors(contentColor = LocalContentColor.current)) {
        Text(label, fontWeight = FontWeight.SemiBold)
    }
}

/** Saving is automatic, so a slip is taken back here. The icons appear with the first edit. */
@OptIn(ExperimentalFoundationApi::class)
@Composable
internal fun UndoIcons(field: TextFieldState) {
    val undo = field.undoState
    if (!undo.canUndo && !undo.canRedo) return
    FileIcon("元に戻す", FileIcons.Undo, undo.canUndo) { undo.undo() }
    FileIcon("やり直す", FileIcons.Redo, undo.canRedo) { undo.redo() }
}

/** A state that is not a button by looks, but explains itself when it is touched. */
@Composable
internal fun StateIcon(label: String, content: @Composable () -> Unit) {
    val context = LocalContext.current
    IconButton({ Toast.makeText(context, label, Toast.LENGTH_SHORT).show() },
        Modifier.size(40.dp).semantics { contentDescription = label }) {
        CompositionLocalProvider(LocalContentColor provides MaterialTheme.colorScheme.onSurfaceVariant, content = content)
    }
}

private val nothingToFill = FillableData.createFromText("")

/** The text fills everything below the bar and scrolls with the cursor. */
@Composable
internal fun FileText(
    field: TextFieldState, scroll: ScrollState, readOnly: Boolean, modifier: Modifier = Modifier,
) {
    val colors = MaterialTheme.colorScheme
    val focus = remember { FocusRequester() }
    LaunchedEffect(field) { if (!readOnly && field.text.isEmpty()) focus.requestFocus() }
    BasicTextField(
        state = field,
        modifier = modifier.fillMaxSize().focusRequester(focus).semantics {
            contentDescription = "本文"
            // Autofill would copy the whole text to another process on every change, and a large file does not fit.
            contentDataType = ContentDataType.None
            nothingToFill?.let { fillableData = it }
        },
        readOnly = readOnly,
        textStyle = MaterialTheme.typography.bodyLarge.copy(color = colors.onSurface),
        lineLimits = TextFieldLineLimits.MultiLine(),
        cursorBrush = SolidColor(colors.primary),
        scrollState = scroll,
        decorator = { inner -> Box(Modifier.fillMaxSize().padding(horizontal = 16.dp, vertical = 8.dp)) { inner() } },
    )
}

/** Calls [keep] after each pause in typing, and [leave] when the screen or the whole app goes away. */
@Composable
internal fun AutoSave(field: TextFieldState, keep: suspend () -> Unit, leave: () -> Unit, wake: () -> Unit) {
    val owner = LocalLifecycleOwner.current
    val currentKeep by rememberUpdatedState(keep)
    val currentLeave by rememberUpdatedState(leave)
    val currentWake by rememberUpdatedState(wake)
    LaunchedEffect(field) {
        snapshotFlow { field.text }.collectLatest {
            delay(600)
            currentKeep()
        }
    }
    DisposableEffect(field, owner) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_PAUSE) currentLeave()
            if (event == Lifecycle.Event.ON_START) currentWake()
        }
        owner.lifecycle.addObserver(observer)
        onDispose {
            owner.lifecycle.removeObserver(observer)
            currentLeave()
        }
    }
}

/** A name for the second copy when the same file was changed in two places. */
internal fun bothName(name: String, now: java.time.LocalDateTime = java.time.LocalDateTime.now()): String {
    val stamp = now.format(java.time.format.DateTimeFormatter.ofPattern("MMdd-HHmm"))
    val dot = name.lastIndexOf('.')
    return if (dot <= 0) "$name (スマホ $stamp)" else name.substring(0, dot) + " (スマホ $stamp)" + name.substring(dot)
}

/** The strip above the text when a save did not simply work, and the text itself. */
@Composable
internal fun ColumnScope.FileDocumentView(files: FileOutbox, document: FileDocument, readOnly: Boolean, action: Action) {
    var replacing by remember(document) { mutableStateOf(false) }
    AutoSave(document.input, keep = { files.launch { files.keep(document) } },
        leave = { if (!document.gone && !document.closing) files.save(document) }, wake = { files.wake(document) })
    if (replacing) Confirm("ほかで加えられた変更を消して、この端末の内容にしますか？", "上書き", { replacing = false }) {
        action.run { files.overwrite(document) }
    }
    when (val reason = files.held[document.key]?.reason) {
        FileHold.Conflict -> FileStrip("ほかでも変更されています") {
            StripAction("両方残す", !action.busy) {
                action.run { files.keepBoth(document, bothName(document.path.substringAfterLast('/'))) }
            }
            StripAction("上書き", !action.busy) { replacing = true }
        }
        is FileHold.Refused -> FileStrip("保存できません。" + reason.message) {
            StripAction("再試行", !action.busy) { action.run { files.commit(document) } }
        }
        else -> Unit
    }
    FileText(document.input, document.scroll, readOnly || document.readOnly, Modifier.weight(1f))
}

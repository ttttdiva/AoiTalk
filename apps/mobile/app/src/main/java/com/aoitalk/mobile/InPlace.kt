package com.aoitalk.mobile

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog

/**
 * Sub-pages that used to be floating popups. A page opens in place of the
 * current screen's content (the header above and the bottom bar stay), with
 * a back button, instead of a dialog over it. Confirmations of irreversible
 * steps stay dialogs (see Ask and Confirm).
 */
internal class InPlaceHost {
    internal val entries = mutableStateListOf<InPlaceEntry>()
}

internal class InPlaceEntry {
    var title by mutableStateOf<String?>(null)
    var bar by mutableStateOf(true)
    var scroll by mutableStateOf(true)
    var close by mutableStateOf<() -> Unit>({})
    var buttons by mutableStateOf<(@Composable RowScope.() -> Unit)?>(null)
    var content by mutableStateOf<@Composable ColumnScope.() -> Unit>({})
    var locals by mutableStateOf<CompositionLocalContext?>(null)
}

internal val LocalInPlace = staticCompositionLocalOf<InPlaceHost?> { null }

/**
 * Show [content] as an in-place page. [bar] false is for content that draws
 * its own heading and close button. Without a host (sign-in and guest
 * screens) it falls back to the old dialog.
 */
@Composable
internal fun InPlace(
    title: String?,
    close: () -> Unit,
    bar: Boolean = true,
    scroll: Boolean = true,
    buttons: (@Composable RowScope.() -> Unit)? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    val host = LocalInPlace.current
    if (host == null) {
        Dialog(onDismissRequest = close) {
            Surface(shape = RoundedCornerShape(18.dp), tonalElevation = 3.dp) {
                Column(Modifier.fillMaxWidth().padding(horizontal = 18.dp, vertical = 10.dp)) {
                    if (bar) Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        Text(title.orEmpty(), Modifier.weight(1f), style = MaterialTheme.typography.titleMedium)
                        TextButton(close) { Text("閉じる") }
                    }
                    val body = Modifier.fillMaxWidth().weight(1f, fill = false)
                    Column(if (scroll) body.verticalScroll(rememberScrollState()).padding(bottom = 8.dp) else body,
                        verticalArrangement = Arrangement.spacedBy(8.dp), content = content)
                    buttons?.let {
                        Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                            horizontalArrangement = Arrangement.End, verticalAlignment = Alignment.CenterVertically, content = it)
                    }
                }
            }
        }
        return
    }
    val locals = currentCompositionLocalContext
    val entry = remember { InPlaceEntry() }
    SideEffect {
        entry.title = title
        entry.bar = bar
        entry.scroll = scroll
        entry.close = close
        entry.buttons = buttons
        entry.content = content
        entry.locals = locals
    }
    DisposableEffect(host, entry) {
        host.entries.add(entry)
        onDispose { host.entries.remove(entry) }
    }
}

/** Draws the newest in-place page over the screen content it belongs to. */
@Composable
internal fun InPlaceLayer(host: InPlaceHost) {
    val top = host.entries.lastOrNull() ?: return
    val locals = top.locals ?: return
    BackHandler { top.close() }
    key(top) {
        CompositionLocalProvider(locals) {
            Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.surface) {
                Column(Modifier.fillMaxSize().imePadding()) {
                    if (top.bar) Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).padding(horizontal = 4.dp),
                        verticalAlignment = Alignment.CenterVertically) {
                        IconButton(top.close, Modifier.size(44.dp).semantics { contentDescription = "戻る" }) { Mark("back") }
                        Text(top.title.orEmpty(), Modifier.weight(1f).padding(start = 4.dp),
                            style = MaterialTheme.typography.titleMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    }
                    val body = Modifier.fillMaxWidth().weight(1f)
                    Column(
                        if (top.scroll) body.verticalScroll(rememberScrollState()).padding(horizontal = 16.dp, vertical = 4.dp)
                        else body,
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) { top.content(this) }
                    top.buttons?.let {
                        Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp)
                            .horizontalScroll(rememberScrollState()),
                            horizontalArrangement = Arrangement.spacedBy(8.dp, Alignment.End),
                            verticalAlignment = Alignment.CenterVertically, content = it)
                    }
                }
            }
        }
    }
}

package com.aoitalk.mobile

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.material3.pulltorefresh.PullToRefreshDefaults
import androidx.compose.material3.pulltorefresh.rememberPullToRefreshState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject

internal class Action(private val scope: CoroutineScope) {
    var busy by mutableStateOf(false)
        private set
    var message by mutableStateOf<String?>(null)
    var revision by mutableIntStateOf(0)
    var uploadPercent by mutableStateOf<Int?>(null)
        private set
    fun run(work: suspend () -> Unit) = runIn(scope, work)
    fun runIn(owner: CoroutineScope, work: suspend () -> Unit) {
        if (busy) return
        busy = true
        message = null
        owner.launch(UploadProgress { uploadPercent = it }) {
            try {
                work()
            } catch (cancel: CancellationException) {
                throw cancel
            } catch (failure: Exception) {
                message = failureMessage(failure)
            } finally {
                busy = false
            }
        }
    }
    fun refresh(result: String? = null) {
        message = result
        revision++
    }
}

@Composable
internal fun rememberAction(vararg keys: Any?): Action {
    val scope = rememberCoroutineScope()
    return remember(*keys) { Action(scope) }
}

@Composable
internal fun ActionStatus(action: Action) {
    if (action.busy) TransferStatus(action.uploadPercent)
    Notice(action.message)
}

@Composable
internal fun TransferStatus(percent: Int?) {
    if (percent == null) LinearProgressIndicator(Modifier.fillMaxWidth())
    else Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        LinearProgressIndicator(progress = { percent / 100f }, modifier = Modifier.weight(1f))
        Text("送信中 $percent%", Modifier.padding(start = 8.dp), style = MaterialTheme.typography.labelSmall)
    }
}

/**
 * Pull-to-refresh spinner state. The spinner starts on the pull and stops
 * when the real reload that the pull triggered finishes (success or
 * failure): callers report that reload's busy flag through [loadBusy].
 * A second pull while refreshing is ignored.
 */
internal class PullState {
    var refreshing by mutableStateOf(false)
        private set
    private var sawBusy = false

    /** Returns false when a refresh is already running. */
    fun start(busyAlready: Boolean = false): Boolean {
        if (refreshing) return false
        refreshing = true
        sawBusy = busyAlready
        return true
    }

    fun loadBusy(busy: Boolean) {
        if (!refreshing) return
        if (busy) sawBusy = true
        else if (sawBusy) stop()
    }

    fun stop() {
        refreshing = false
        sawBusy = false
    }
}

@Composable
internal fun rememberPullState(): PullState = remember { PullState() }

/** Twitter-style pull-to-refresh around a scrollable list. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun PullRefresh(
    pull: PullState,
    onRefresh: () -> Unit,
    modifier: Modifier = Modifier,
    content: @Composable BoxScope.() -> Unit,
) {
    // Safety net: never leave the spinner up if a reload path ends without
    // reporting busy=false (e.g. it was coalesced away).
    LaunchedEffect(pull.refreshing) {
        if (pull.refreshing) {
            delay(60_000)
            pull.stop()
        }
    }
    val state = rememberPullToRefreshState()
    PullToRefreshBox(
        isRefreshing = pull.refreshing,
        onRefresh = onRefresh,
        modifier = modifier,
        state = state,
        indicator = {
            PullToRefreshDefaults.Indicator(
                state = state,
                isRefreshing = pull.refreshing,
                modifier = Modifier.align(Alignment.TopCenter),
                color = MaterialTheme.colorScheme.primary,
                containerColor = MaterialTheme.colorScheme.surfaceVariant,
            )
        },
        content = content,
    )
}

@Composable
internal fun <T : Any> Load(
    vararg keys: Any?,
    loadingLabel: String? = null,
    onFetchingChange: ((Boolean) -> Unit)? = null,
    fetch: suspend () -> T,
    content: @Composable (T) -> Unit,
) {
    var refresh by remember(*keys) { mutableIntStateOf(0) }
    var result by remember(*keys, refresh) { mutableStateOf<Result<T>?>(null) }
    var fetching by remember(*keys) { mutableStateOf(false) }
    LaunchedEffect(fetching) { onFetchingChange?.invoke(fetching) }
    LaunchedEffect(*keys, refresh) {
        fetching = true
        try {
            result = try {
                Result.success(fetch())
            } catch (cancel: CancellationException) {
                throw cancel
            } catch (error: Exception) {
                Result.failure(error)
            }
        } finally {
            fetching = false
        }
    }
    val loaded = result
    when {
        loaded == null -> {
            LinearProgressIndicator(Modifier.fillMaxWidth())
            if (loadingLabel != null) Text(loadingLabel, Modifier.padding(16.dp),
                style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        loaded.isFailure -> Column(Modifier.padding(vertical = 16.dp)) {
            Notice(failureMessage(requireNotNull(loaded.exceptionOrNull())))
            OutlinedButton({ refresh++ }) { Text("再試行") }
        }
        else -> content(loaded.getOrThrow())
    }
}

@Composable
internal fun Sheet(content: @Composable ColumnScope.() -> Unit) {
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(vertical = 8.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp), content = content)
}

@Composable
internal fun ItemRow(title: String, value: String? = null, status: String? = null, onClick: (() -> Unit)? = null) =
    ItemRow(title, value, status, wrapText = false, onClick = onClick)

@Composable
internal fun ItemRow(title: String, value: String?, status: String?, wrapText: Boolean, onClick: (() -> Unit)? = null) {
    Column(Modifier.fillMaxWidth().then(if (onClick != null) Modifier.clickable(onClick = onClick) else Modifier)
        .heightIn(min = 48.dp).padding(vertical = 10.dp), verticalArrangement = Arrangement.spacedBy(3.dp)) {
        if (!status.isNullOrBlank()) Text(status, style = MaterialTheme.typography.labelMedium,
            color = MaterialTheme.colorScheme.primary, maxLines = if (wrapText) Int.MAX_VALUE else 2, overflow = TextOverflow.Ellipsis)
        Text(title.ifBlank { "無題" }, style = MaterialTheme.typography.titleMedium,
            maxLines = if (wrapText) Int.MAX_VALUE else 3, overflow = TextOverflow.Ellipsis)
        if (!value.isNullOrBlank()) Text(value, color = MaterialTheme.colorScheme.onSurfaceVariant,
            style = MaterialTheme.typography.bodyMedium, maxLines = if (wrapText) Int.MAX_VALUE else 3, overflow = TextOverflow.Ellipsis)
    }
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
}

@Composable
internal fun ToolRow(title: String, action: String, click: () -> Unit) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text(title, Modifier.weight(1f), style = MaterialTheme.typography.titleMedium)
        TextButton(click) { Text(action) }
    }
}

@Composable
internal fun TextFieldLine(label: String, value: String, update: (String) -> Unit, lines: Int = 1, enabled: Boolean = true) {
    OutlinedTextField(value, update, Modifier.fillMaxWidth(), label = { Text(label) },
        singleLine = lines == 1, minLines = lines, enabled = enabled)
}

@Composable
internal fun OfflineHint(offline: Boolean) {
    if (offline) Notice("オフライン・端末保存分")
}

@Composable
internal fun OptionPicker(label: String, value: String, options: List<Pair<String, String>>, select: (String) -> Unit) {
    var expanded by remember { mutableStateOf(false) }
    val selected = options.find { it.first == value }?.second ?: value
    val display = if (label.isBlank()) "$selected ▾" else "$label　$selected ▾"
    Box {
        OutlinedButton({ expanded = true }) { Text(display, maxLines = 1, overflow = TextOverflow.Ellipsis) }
        AoiDropdownMenu(
            expanded = expanded,
            onDismissRequest = { expanded = false },
            entries = options.map { option ->
                AoiMenuEntry(
                    label = option.second,
                    selected = option.first == value,
                    onClick = { select(option.first) },
                )
            },
        )
    }
}

internal fun JSONObject.label(vararg fields: String): String =
    fields.firstNotNullOfOrNull { stringOrNull(it) }.orEmpty()

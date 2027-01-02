package com.aoitalk.mobile.chat

import androidx.activity.compose.BackHandler
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.EnterTransition
import androidx.compose.animation.ExitTransition
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.slideOutHorizontally
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.key.*
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.aoitalk.mobile.Motion
import com.aoitalk.mobile.MODEL_DISABLED

internal fun matchingModels(values: List<ModelChoice>, provider: String?, query: String): List<ModelChoice> {
    val words = query.trim().split(' ', '　').filter { it.isNotBlank() }
    return values.filter { row ->
        (provider == null || row.provider == provider) && words.all { word ->
            row.label.contains(word, true) || row.provider.contains(word, true) || row.model.contains(word, true)
        }
    }
}

private val ModelChoice.providerLabel get() = label.substringBefore(" / ").ifBlank { provider }

/** 一覧の各行とキーボードの移動先を一対一にする。見出しや通知は選択させない。 */
internal data class ModelPickerRow(
    val title: String,
    val checked: Boolean,
    val detail: String? = null,
    val trailing: String? = null,
    val openProvider: String? = null,
    val model: ModelChoice? = null,
)

internal fun modelPickerRows(
    values: List<ModelChoice>, selected: ModelChoice?, provider: String?, query: String, catalog: Catalog,
): List<ModelPickerRow> {
    if (values.isEmpty() && catalog != Catalog.LOADED) return emptyList()
    fun isSelected(row: ModelChoice) = row.provider == selected?.provider && row.model == selected.model
    val visible = values.filter { !it.disabled || isSelected(it) }
    if (provider == null && query.isBlank()) return buildList {
        visible.groupBy { it.provider }.forEach { (id, group) ->
            add(ModelPickerRow(group.first().providerLabel, selected?.provider == id,
                detail = MODEL_DISABLED.takeIf { group.all { it.disabled } },
                trailing = "${group.size} 件  ▸", openProvider = id))
        }
    }
    return matchingModels(visible, provider, query).map { row ->
        val title = if (provider == null) row.label else row.label.substringAfter(" / ").ifBlank { row.label }
        ModelPickerRow(
            title, isSelected(row),
            detail = if (row.disabled) MODEL_DISABLED else row.model.takeUnless { title.contains(it) },
            trailing = row.status.takeUnless { row.disabled },
            model = row,
        )
    }
}

@Composable
internal fun ResponseModels(
    values: List<ModelChoice>,
    selected: ModelChoice?,
    close: () -> Unit,
    catalog: Catalog = Catalog.LOADED,
    error: String? = null,
    onRetry: (() -> Unit)? = null,
    modifier: Modifier = Modifier,
    choose: (ModelChoice) -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    val animate = LocalPickerMotionAllowed.current
    var provider by remember { mutableStateOf<String?>(null) }
    var query by remember { mutableStateOf("") }
    val rows = remember(values, selected, provider, query, catalog) {
        modelPickerRows(values, selected, provider, query, catalog)
    }
    // プロバイダー一覧のスクロール位置を保持し、個別プロバイダーから戻った時に元の位置へ戻す。
    val providerListState = rememberLazyListState()
    val rootSearchListState = rememberLazyListState()
    var cursor by remember(provider, query, values, catalog) { mutableIntStateOf(-1) }
    LaunchedEffect(query) {
        if (query.isNotBlank() && provider == null) rootSearchListState.scrollToItem(0)
    }
    fun activate(row: ModelPickerRow) {
        if (row.openProvider != null) {
            provider = row.openProvider
            return
        }
        // 一覧更新後も同じプロバイダーとモデルの組だけを選ぶ。
        val choice = row.model ?: return
        val current = values.firstOrNull { !it.disabled && it.provider == choice.provider && it.model == choice.model } ?: return
        close()
        choose(current)
    }
    fun back() {
        when {
            query.isNotEmpty() -> query = ""
            provider != null -> provider = null
            else -> close()
        }
    }
    BackHandler { back() }
    Column(modifier.fillMaxWidth()) {
        val title = provider?.let { id -> values.firstOrNull { it.provider == id }?.providerLabel ?: id }
        PickerHeader(title ?: "モデルを選択", close, back = if (provider == null) null else {
            { provider = null; query = "" }
        })
        ChatPickerSearch(
            value = query,
            onValueChange = { query = it },
            placeholder = "モデルを検索",
            modifier = Modifier.onPreviewKeyEvent { e ->
                if (e.type != KeyEventType.KeyDown || e.isCtrlPressed || e.isAltPressed || e.isMetaPressed)
                    return@onPreviewKeyEvent false
                when {
                    e.key == Key.Escape -> { back(); true }
                    rows.isEmpty() -> false
                    e.key == Key.DirectionDown -> { cursor = (cursor + 1) % rows.size; true }
                    e.key == Key.DirectionUp -> { cursor = if (cursor <= 0) rows.lastIndex else cursor - 1; true }
                    e.key == Key.Enter && cursor in rows.indices -> {
                        if (e.nativeKeyEvent.repeatCount == 0) activate(rows[cursor])
                        true
                    }
                    else -> false
                }
            },
        )
        PickerDivider()
        AnimatedContent(
            targetState = provider,
            modifier = Modifier.fillMaxWidth().weight(1f),
            transitionSpec = {
                if (!animate) {
                    EnterTransition.None togetherWith ExitTransition.None
                } else if (targetState != null) {
                    (slideInHorizontally(Motion.enter()) { it / 8 } + fadeIn(Motion.enter())) togetherWith
                        (slideOutHorizontally(Motion.enter()) { -it / 8 } + fadeOut(Motion.exit()))
                } else {
                    (slideInHorizontally(Motion.enter()) { -it / 8 } + fadeIn(Motion.enter())) togetherWith
                        (slideOutHorizontally(Motion.enter()) { it / 8 } + fadeOut(Motion.exit()))
                }
            },
            label = "model-picker-level",
        ) { activeProvider ->
            val activeRows = remember(values, selected, activeProvider, query, catalog) {
                modelPickerRows(values, selected, activeProvider, query, catalog)
            }
            val providerModelsState = remember(activeProvider) { LazyListState() }
            val scroll = when {
                activeProvider != null -> providerModelsState
                query.isNotBlank() -> rootSearchListState
                else -> providerListState
            }
            LaunchedEffect(activeProvider, query) {
                if (activeProvider != null) providerModelsState.scrollToItem(0)
            }
            LaunchedEffect(activeProvider, provider, cursor, activeRows.size) {
                if (activeProvider != provider || cursor !in activeRows.indices) return@LaunchedEffect
                val layout = scroll.layoutInfo
                val item = layout.visibleItemsInfo.firstOrNull { it.index == cursor }
                if (item == null || item.offset < layout.viewportStartOffset ||
                    item.offset + item.size > layout.viewportEndOffset) {
                    scroll.scrollToItem(cursor)
                }
            }
            LazyColumn(
                state = scroll,
                modifier = Modifier.fillMaxSize(),
                contentPadding = PaddingValues(bottom = 8.dp),
            ) {
                if (activeRows.isEmpty()) item {
                    when {
                        values.isEmpty() && catalog == Catalog.FAILED -> PickerMessage(
                            error ?: "モデル一覧を取得できませんでした。", error = true, action = "再試行", onAction = onRetry,
                        )
                        values.isEmpty() && catalog != Catalog.LOADED -> PickerMessage("モデルを読み込み中…", loading = true)
                        query.isNotBlank() -> PickerMessage(
                            "該当するモデルがありません。", action = "検索をクリア", onAction = { query = "" },
                        )
                        else -> PickerMessage("選択できるモデルがありません。")
                    }
                }
                itemsIndexed(activeRows, key = { _, row ->
                    when {
                        row.model != null -> "model:${row.model.provider}:${row.model.model}"
                        else -> "provider:${row.openProvider}"
                    }
                }) { index, row ->
                    val highlighted = activeProvider == provider && cursor == index
                    PickerRow(
                        selected = row.checked,
                        enabled = row.model?.disabled != true,
                        onClick = { activate(row) },
                        highlighted = highlighted,
                        role = if (row.openProvider != null) Role.Button else Role.RadioButton,
                    ) {
                        PickerCheck(row.checked)
                        Column(Modifier.weight(1f)) {
                            Text(
                                row.title,
                                color = colors.onSurface,
                                style = MaterialTheme.typography.bodyMedium,
                                fontWeight = if (row.checked || highlighted) FontWeight.SemiBold else FontWeight.Normal,
                            )
                            row.detail?.let {
                                Text(
                                    it,
                                    color = colors.onSurfaceVariant,
                                    style = MaterialTheme.typography.bodySmall,
                                )
                            }
                        }
                        row.trailing?.let {
                            Text(
                                it,
                                Modifier.widthIn(max = 112.dp),
                                color = colors.onSurfaceVariant,
                                fontSize = 12.sp,
                            )
                        }
                    }
                    if (index < activeRows.lastIndex) PickerDivider(44.dp)
                }
            }
        }
    }
}

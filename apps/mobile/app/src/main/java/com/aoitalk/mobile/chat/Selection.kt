package com.aoitalk.mobile.chat

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.EnterTransition
import androidx.compose.animation.ExitTransition
import androidx.compose.animation.core.MutableTransitionState
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.scaleIn
import androidx.compose.animation.scaleOut
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.BiasAlignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.TransformOrigin
import androidx.compose.ui.input.key.*
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.layout.positionOnScreen
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.window.DialogWindowProvider
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.Motion
import com.aoitalk.mobile.stringOrNull
import org.json.JSONObject

/**
 * The last character / Agent the user explicitly specified in a
 * conversation. A new conversation reuses it instead of asking every time.
 * A field is only present once it has been specified; an explicit null means
 * the user chose "none" and must not fall back to a workspace default.
 */
internal data class LastSelection(
    val character: String? = null,
    val agentId: String? = null,
    val hasAgent: Boolean = false,
) {
    fun json(): JSONObject {
        val value = JSONObject()
        character?.let { value.put("character", it) }
        if (hasAgent) value.put("agent_id", agentId ?: JSONObject.NULL)
        return value
    }

    companion object {
        const val KEY = "chat.lastSelection.v1"

        fun decode(value: JSONObject?) = value?.let {
            LastSelection(
                character = it.stringOrNull("character"),
                agentId = it.stringOrNull("agent_id"),
                hasAgent = it.has("agent_id"),
            )
        }
    }
}

/** Merge one explicitly specified field into the remembered selection. */
internal suspend fun rememberSelection(client: MobileClient, change: (LastSelection) -> LastSelection) {
    val current = LastSelection.decode(client.readLocal(LastSelection.KEY)) ?: LastSelection()
    client.writeLocal(LastSelection.KEY, change(current).json())
}

/**
 * Character for a new character-mode conversation draft: the configured
 * default character (設定の「新しい会話の既定」), then the last specified
 * one, then the first available character. A slug that no longer exists is
 * skipped. Returns empty string when no character is available.
 */
internal fun resolveCharacter(remembered: String?, configuredDefault: String?, available: List<String>): String {
    val candidates = listOfNotNull(configuredDefault, remembered)
    return candidates.firstOrNull { it in available } ?: available.firstOrNull().orEmpty()
}

/** Agent for a new conversation; a remembered Agent that is gone means none. */
internal fun resolveAgent(remembered: LastSelection?, available: Set<String>): String? =
    remembered?.agentId?.takeIf { it in available }

internal data class Choice(
    val id: String,
    val label: String,
    val detail: String? = null,
    val avatarUrl: String? = null,
    /** 同じ見出しが続く項目をまとめる。 */
    val section: String? = null,
    val hasModel: Boolean = false,
)

/** 鳴花ヒメが一覧に無いとき（取得前・失敗・未登録）も、同梱の正面モデルの部屋は開ける固定の項目。 */
internal const val COMPANION_ROOM = "companion-room"

/**
 * キャラクターモード用の選択肢。鳴花ヒメ（正面モデルの対象）は常に先頭に出す。
 * エージェントモードはキャラクター選択を廃止したため assistant 種別は含めない。
 */
internal fun characterChoices(characters: List<Character>): List<Choice> {
    val companionSlug = companionVoiceSlug(characters)
    val companion = characters.forMode(ChatMode.CHARACTER).firstOrNull { it.slug == companionSlug }
    fun row(value: Character) =
        Choice(value.slug, value.name, avatarUrl = value.avatarUrl, section = ChatMode.CHARACTER.label,
            hasModel = value.hasModel)
    val pinned = Choice(companion?.slug ?: COMPANION_ROOM, "鳴花ヒメ", "正面・生活の部屋が開きます",
        companion?.avatarUrl, ChatMode.CHARACTER.label, hasModel = companion?.hasModel == true)
    return listOf(pinned) +
        characters.forMode(ChatMode.CHARACTER).filter { it != companion }.map { row(it) }
}

private val iconPalette = listOf(
    Color(0xff5b4b8a), Color(0xff2e6f6a), Color(0xff8a4b5b), Color(0xff4b6a8a),
    Color(0xff6a8a4b), Color(0xff8a6a2e), Color(0xff4b8a7a), Color(0xff7a4b8a),
)

@Composable
internal fun ChoiceIcon(
    choice: Choice,
    client: MobileClient?,
    size: Dp = 52.dp,
    selected: Boolean = false,
) {
    val initial = choice.label.trim().firstOrNull()?.toString() ?: "?"
    val tint = iconPalette[(choice.label.hashCode() and Int.MAX_VALUE) % iconPalette.size]
    val fontSize = when {
        size <= 28.dp -> 12.sp
        size >= 50.dp -> 19.sp
        else -> 17.sp
    }
    Box(
        Modifier.size(size).clip(CircleShape).background(tint),
        contentAlignment = Alignment.Center,
    ) {
        Text(initial, color = Color.White, fontSize = fontSize, fontWeight = FontWeight.SemiBold)
        val avatar = choice.avatarUrl
        if (client != null && !avatar.isNullOrBlank()) {
            RigImage(
                client = client,
                path = avatar,
                modifier = Modifier.fillMaxSize().clip(CircleShape),
                contentScale = ContentScale.Crop,
                alignment = BiasAlignment(0f, -0.45f),
            )
        }
        if (selected) {
            Box(Modifier.fillMaxSize().border(2.dp, MaterialTheme.colorScheme.primary, CircleShape))
        }
    }
}

internal fun filterChoices(choices: List<Choice>, query: String): List<Choice> {
    val clean = query.trim()
    if (clean.isEmpty()) return choices
    return choices.filter {
        it.label.contains(clean, ignoreCase = true) ||
            it.detail?.contains(clean, ignoreCase = true) == true ||
            it.section?.contains(clean, ignoreCase = true) == true
    }
}

/**
 * A compact chip selector that opens an anchored modal panel with search
 * and scrollable items instead of a narrow dropdown menu.
 */
@Composable
internal fun ChoiceSelector(
    label: String,
    description: String,
    enabled: Boolean,
    modifier: Modifier = Modifier,
    choices: List<Choice>,
    selectedId: String?,
    client: MobileClient? = null,
    loading: Boolean = false,
    error: String? = null,
    /** 選択肢は出したまま末尾に添える状態（読み込み中・取得失敗）。 */
    notice: String? = null,
    noticeRetry: (() -> Unit)? = null,
    fillWidth: Boolean = false,
    showLeadingAvatar: Boolean = false,
    panelTitle: String? = null,
    searchPlaceholder: String = "絞り込む",
    subtitle: String? = null,
    dialogDismiss: (() -> Unit)? = null,
    onOpen: () -> Unit = {},
    onRetry: () -> Unit = {},
    choose: (String) -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    val animate = motionAllowed()
    var dialogMounted by remember { mutableStateOf(false) }
    val panelState = remember { MutableTransitionState(false) }
    var filter by remember { mutableStateOf("") }
    var anchorBottomScreenPx by remember { mutableStateOf<Float?>(null) }
    val selectedChoice = remember(choices, selectedId) { choices.firstOrNull { it.id == selectedId } }

    fun openPanel() {
        filter = ""
        onOpen()
        dialogMounted = true
        panelState.targetState = true
    }

    fun dismissPanel() {
        dialogDismiss?.invoke()
        if (!dialogMounted) return
        panelState.targetState = false
        if (!animate) dialogMounted = false
    }

    LaunchedEffect(dialogMounted, animate, panelState.currentState, panelState.targetState, panelState.isIdle) {
        if (dialogMounted && !panelState.targetState && (!animate || (panelState.isIdle && !panelState.currentState))) {
            dialogMounted = false
        }
    }

    val chipModifier = if (fillWidth) modifier.fillMaxWidth() else modifier
    if (dialogDismiss != null) {
        LaunchedEffect(Unit) { openPanel() }
    } else Surface(
        onClick = ::openPanel,
        enabled = enabled,
        shape = RoundedCornerShape(10.dp),
        color = colors.surfaceContainerHigh,
        border = BorderStroke(1.dp, if (dialogMounted) colors.primary else colors.outlineVariant),
        modifier = chipModifier
            .onGloballyPositioned { coords ->
                anchorBottomScreenPx = coords.positionOnScreen().y + coords.size.height
            }
            .let { if (subtitle == null) it.height(40.dp) else it.heightIn(min = 40.dp) }
            .semantics { contentDescription = description },
    ) {
        Row(
            Modifier.padding(
                start = if (showLeadingAvatar) 6.dp else 10.dp,
                end = 8.dp,
                top = if (subtitle != null) 4.dp else 0.dp,
                bottom = if (subtitle != null) 4.dp else 0.dp,
            ),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            if (showLeadingAvatar) {
                ChoiceIcon(
                    choice = selectedChoice ?: Choice(selectedId.orEmpty(), label),
                    client = client,
                    size = 24.dp,
                )
            }
            Column(Modifier.weight(1f, fill = fillWidth)) {
                Text(label, color = if (enabled || showLeadingAvatar) colors.onSurface else colors.onSurfaceVariant,
                    style = MaterialTheme.typography.labelLarge, maxLines = 1, overflow = TextOverflow.Ellipsis)
                subtitle?.let {
                    Text(it, color = colors.onSurfaceVariant, style = MaterialTheme.typography.labelSmall,
                        maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
            }
            if (enabled || showLeadingAvatar) {
                Text("▾", color = colors.onSurfaceVariant, fontSize = 11.sp)
            }
        }
    }

    if (dialogMounted) {
        val enterFade = if (animate) fadeIn(Motion.enter()) else EnterTransition.None
        val exitFade = if (animate) fadeOut(Motion.exit()) else ExitTransition.None
        val enterPanel = if (animate) {
            fadeIn(Motion.enter()) +
                scaleIn(Motion.enter(), initialScale = 0.96f, transformOrigin = TransformOrigin(0.5f, 0f)) +
                slideInVertically(Motion.enter()) { (-it / 16).coerceAtLeast(-24) }
        } else EnterTransition.None
        val exitPanel = if (animate) {
            fadeOut(Motion.exit()) +
                scaleOut(Motion.exit(), targetScale = 0.98f, transformOrigin = TransformOrigin(0.5f, 0f)) +
                slideOutVertically(Motion.exit()) { (-it / 16).coerceAtLeast(-24) }
        } else ExitTransition.None

        Dialog(
            onDismissRequest = ::dismissPanel,
            properties = DialogProperties(usePlatformDefaultWidth = false, decorFitsSystemWindows = false),
        ) {
            val view = LocalView.current
            SideEffect {
                (view.parent as? DialogWindowProvider)?.window?.setDimAmount(0f)
            }
            var dialogTopScreenPx by remember { mutableFloatStateOf(0f) }
            BoxWithConstraints(
                Modifier
                    .fillMaxSize()
                    .onGloballyPositioned { coords ->
                        dialogTopScreenPx = coords.positionOnScreen().y
                    },
            ) {
                val density = LocalDensity.current
                val statusBarTopPx = WindowInsets.statusBars.getTop(density)
                val bottomInsetPx = maxOf(
                    WindowInsets.navigationBars.getBottom(density),
                    WindowInsets.ime.getBottom(density),
                )
                val anchorInDialog = anchorBottomScreenPx?.let { it - dialogTopScreenPx }
                val bounds = computeChoicePanelBounds(
                    windowHeightPx = constraints.maxHeight,
                    statusBarTopPx = statusBarTopPx,
                    bottomInsetPx = bottomInsetPx,
                    anchorBottomPx = anchorInDialog,
                    density = density.density,
                )

                AnimatedVisibility(visibleState = panelState, enter = enterFade, exit = exitFade) {
                    Box(
                        Modifier
                            .fillMaxSize()
                            .background(colors.scrim.copy(alpha = PICKER_SCRIM_ALPHA))
                            .clickable(
                                interactionSource = remember { MutableInteractionSource() },
                                indication = null,
                                onClickLabel = "閉じる",
                                onClick = ::dismissPanel,
                            ),
                    )
                }
                Box(
                    Modifier
                        .fillMaxWidth()
                        .padding(
                            start = 12.dp,
                            end = 12.dp,
                            top = with(density) { bounds.topPx.toDp() },
                        )
                        .heightIn(max = with(density) { bounds.maxHeightPx.toDp() })
                        .align(Alignment.TopCenter),
                ) {
                    AnimatedVisibility(visibleState = panelState, enter = enterPanel, exit = exitPanel) {
                        val matches = remember(choices, filter) { filterChoices(choices, filter) }
                        val showSections = remember(choices) { shouldShowChoiceSections(choices) }
                        val listState = rememberLazyListState()
                        var cursor by remember(filter, matches.size) { mutableIntStateOf(-1) }
                        var scrolledOnOpen by remember { mutableStateOf(false) }

                        LaunchedEffect(choices, selectedId, scrolledOnOpen) {
                            if (!scrolledOnOpen && choices.isNotEmpty()) {
                                val target = initialChoiceScrollIndex(choices, selectedId)
                                if (target > 0) listState.scrollToItem(target)
                                scrolledOnOpen = true
                            }
                        }
                        LaunchedEffect(cursor, matches.size) {
                            if (cursor in matches.indices) {
                                val layout = listState.layoutInfo
                                val item = layout.visibleItemsInfo.firstOrNull { it.index == cursor }
                                if (item == null || item.offset < layout.viewportStartOffset ||
                                    item.offset + item.size > layout.viewportEndOffset) {
                                    listState.scrollToItem(cursor)
                                }
                            }
                        }

                        Surface(
                            modifier = Modifier.fillMaxWidth(),
                            shape = RoundedCornerShape(14.dp),
                            color = colors.surfaceContainerLow,
                            border = BorderStroke(1.dp, colors.outlineVariant),
                            shadowElevation = PickerSurfaceElevation,
                        ) {
                            Column(Modifier.fillMaxWidth()) {
                                PickerHeader(panelTitle ?: label, ::dismissPanel)
                                if (choices.size > 7) {
                                    ChatPickerSearch(
                                        value = filter,
                                        onValueChange = { filter = it },
                                        placeholder = searchPlaceholder,
                                        modifier = Modifier.onPreviewKeyEvent { e ->
                                            if (e.type != KeyEventType.KeyDown || e.isCtrlPressed || e.isAltPressed || e.isMetaPressed)
                                                return@onPreviewKeyEvent false
                                            when {
                                                e.key == Key.Escape -> {
                                                    if (filter.isNotEmpty()) filter = "" else dismissPanel()
                                                    true
                                                }
                                                matches.isEmpty() -> false
                                                e.key == Key.DirectionDown -> {
                                                    cursor = (cursor + 1) % matches.size
                                                    true
                                                }
                                                e.key == Key.DirectionUp -> {
                                                    cursor = if (cursor <= 0) matches.lastIndex else cursor - 1
                                                    true
                                                }
                                                e.key == Key.Enter && cursor in matches.indices -> {
                                                    if (e.nativeKeyEvent.repeatCount == 0) {
                                                        val picked = matches[cursor]
                                                        dismissPanel()
                                                        choose(picked.id)
                                                    }
                                                    true
                                                }
                                                else -> false
                                            }
                                        },
                                    )
                                }
                                PickerDivider()
                                LazyColumn(
                                    state = listState,
                                    modifier = Modifier.fillMaxWidth().weight(1f, fill = false),
                                    contentPadding = PaddingValues(bottom = 8.dp),
                                ) {
                                    when {
                                        loading -> item("loading") {
                                            PickerMessage("読み込み中…", loading = true)
                                        }
                                        error != null -> item("error") {
                                            PickerMessage(error, error = true, action = "再試行", onAction = onRetry)
                                        }
                                        matches.isEmpty() -> item("empty") {
                                            PickerMessage(
                                                text = if (filter.isNotBlank()) "一致する項目がありません。" else "選択できる項目がありません。",
                                                action = if (filter.isNotBlank()) "検索をクリア" else null,
                                                onAction = if (filter.isNotBlank()) ({ filter = "" }) else null,
                                            )
                                        }
                                        else -> {
                                            itemsIndexed(matches, key = { idx, c -> "${c.section.orEmpty()}:${c.id}:$idx" }) { index, choice ->
                                                val selected = choice.id == selectedId
                                                val highlighted = cursor == index
                                                if (showSections) {
                                                    val prevSection = matches.getOrNull(index - 1)?.section
                                                    val sectionLabel = choice.section?.takeIf { it != prevSection }
                                                    if (sectionLabel != null) {
                                                        Text(
                                                            sectionLabel,
                                                            Modifier
                                                                .padding(start = 14.dp, end = 12.dp, top = if (index == 0) 8.dp else 12.dp, bottom = 4.dp)
                                                                .semantics { heading() },
                                                            style = MaterialTheme.typography.labelSmall,
                                                            color = colors.onSurfaceVariant,
                                                        )
                                                    }
                                                }
                                                PickerRow(
                                                    selected = selected,
                                                    onClick = {
                                                        dismissPanel()
                                                        choose(choice.id)
                                                    },
                                                    highlighted = highlighted,
                                                    minHeight = if (showLeadingAvatar) 64.dp else 48.dp,
                                                    horizontalSpacing = if (showLeadingAvatar) 12.dp else 8.dp,
                                                ) {
                                                    if (showLeadingAvatar) {
                                                        ChoiceIcon(choice, client, size = 52.dp, selected = selected)
                                                    } else {
                                                        PickerCheck(selected)
                                                    }
                                                    Column(Modifier.weight(1f)) {
                                                        Text(
                                                            choice.label,
                                                            fontSize = if (showLeadingAvatar) 13.sp else 14.sp,
                                                            lineHeight = 18.sp,
                                                            color = colors.onSurface,
                                                            fontWeight = if (selected || highlighted) FontWeight.SemiBold else FontWeight.Normal,
                                                            maxLines = 1,
                                                            overflow = TextOverflow.Ellipsis,
                                                        )
                                                        choice.detail?.let { detail ->
                                                            Text(
                                                                detail,
                                                                fontSize = 11.sp,
                                                                lineHeight = 15.sp,
                                                                color = colors.onSurfaceVariant,
                                                                maxLines = 1,
                                                                overflow = TextOverflow.Ellipsis,
                                                            )
                                                        }
                                                    }
                                                    if (choice.hasModel) {
                                                        Text(
                                                            "モデル",
                                                            fontSize = 10.sp,
                                                            lineHeight = 14.sp,
                                                            color = colors.onSurfaceVariant,
                                                            modifier = Modifier
                                                                .semantics { contentDescription = "モデルあり" }
                                                                .border(1.dp, colors.outlineVariant, RoundedCornerShape(4.dp))
                                                                .padding(horizontal = 5.dp, vertical = 1.dp),
                                                        )
                                                    }
                                                    if (showLeadingAvatar) {
                                                        PickerCheck(selected)
                                                    }
                                                }
                                                if (index < matches.lastIndex) {
                                                    val nextSection = matches.getOrNull(index + 1)?.section
                                                    if (!showSections || choice.section == nextSection) {
                                                        PickerDivider(if (showLeadingAvatar) 76.dp else 44.dp)
                                                    } else {
                                                        PickerDivider()
                                                    }
                                                }
                                            }
                                        }
                                    }
                                    if (notice != null || noticeRetry != null) {
                                        item("notice") {
                                            PickerDivider()
                                            PickerMessage(
                                                text = notice.orEmpty(),
                                                action = if (noticeRetry != null) "再試行" else null,
                                                onAction = noticeRetry,
                                            )
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

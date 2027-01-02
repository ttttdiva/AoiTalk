package com.aoitalk.mobile.chat

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.EnterTransition
import androidx.compose.animation.ExitTransition
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.MutableTransitionState
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectVerticalDragGestures
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.input.pointer.util.VelocityTracker
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.window.DialogWindowProvider
import com.aoitalk.mobile.Motion
import com.aoitalk.mobile.aoiColors
import kotlinx.coroutines.launch
import kotlin.math.roundToInt

internal const val PICKER_SCRIM_ALPHA = 0.4f
internal val PickerSurfaceElevation = 10.dp

internal const val SHEET_DISMISS_DISTANCE_DP = 80f
internal const val SHEET_DISMISS_VELOCITY_DP_PER_SEC = 600f

internal const val MODEL_SHEET_MAX_HEIGHT_DP = 480f
internal const val MODEL_SHEET_TOP_MARGIN_DP = 24f

internal const val PANEL_ANCHOR_GAP_DP = 6f
internal const val PANEL_FALLBACK_TOP_DP = 52f
internal const val PANEL_BOTTOM_MARGIN_DP = 12f
internal const val PANEL_MIN_HEIGHT_DP = 160f

/** 下へのドラッグ量または下向きのフリック速度でシートを閉じるか判定する。 */
internal fun shouldDismissSheetDrag(
    offsetPx: Float,
    velocityPxPerSec: Float,
    density: Float,
): Boolean {
    if (density <= 0f) return false
    val distanceThresholdPx = SHEET_DISMISS_DISTANCE_DP * density
    val velocityThresholdPx = SHEET_DISMISS_VELOCITY_DP_PER_SEC * density
    return offsetPx > distanceThresholdPx || (offsetPx > 0f && velocityPxPerSec >= velocityThresholdPx)
}

/** モデル一覧シートの高さを min(使える高さ - 24dp, 480dp) で一定にする。 */
internal fun modelSheetHeightDp(availableHeightDp: Float): Float =
    (availableHeightDp - MODEL_SHEET_TOP_MARGIN_DP)
        .coerceAtLeast(0f)
        .coerceAtMost(MODEL_SHEET_MAX_HEIGHT_DP)

internal data class ChoicePanelBounds(
    val topPx: Int,
    val maxHeightPx: Int,
)

/** 上から出る選択パネルの上端と最大高さを、チップの下端・ステータスバー・キーボードから計算する。 */
internal fun computeChoicePanelBounds(
    windowHeightPx: Int,
    statusBarTopPx: Int,
    bottomInsetPx: Int,
    anchorBottomPx: Float?,
    density: Float,
): ChoicePanelBounds {
    if (windowHeightPx <= 0 || density <= 0f) return ChoicePanelBounds(0, 0)
    val gapPx = (PANEL_ANCHOR_GAP_DP * density).roundToInt()
    val fallbackTopPx = statusBarTopPx + (PANEL_FALLBACK_TOP_DP * density).roundToInt()
    val bottomMarginPx = (PANEL_BOTTOM_MARGIN_DP * density).roundToInt()
    val minTopPx = statusBarTopPx + gapPx
    val usableBottomPx = (windowHeightPx - bottomInsetPx - bottomMarginPx).coerceAtLeast(minTopPx)
    val rawTopPx = anchorBottomPx?.let { it.roundToInt() + gapPx } ?: fallbackTopPx
    val minHeightPx = (PANEL_MIN_HEIGHT_DP * density).roundToInt()
    val maxTopPx = (usableBottomPx - minHeightPx).coerceAtLeast(minTopPx)
    val topPx = rawTopPx.coerceIn(minTopPx, maxTopPx)
    val maxHeightPx = (usableBottomPx - topPx).coerceAtLeast(0)
    return ChoicePanelBounds(topPx = topPx, maxHeightPx = maxHeightPx)
}

/** 同じ区画しかない一覧（例: 全員「キャラクター」）では重複する見出しを出さない。 */
internal fun shouldShowChoiceSections(choices: List<Choice>): Boolean {
    val sections = choices.map { it.section }.toSet()
    if (sections.none { it != null }) return false
    return sections.size > 1
}

/** 開いた時に選択中の項目が見える初期スクロール位置。先頭付近なら 0 のままにする。 */
internal fun initialChoiceScrollIndex(choices: List<Choice>, selectedId: String?): Int {
    if (selectedId == null) return 0
    val index = choices.indexOfFirst { it.id == selectedId }
    return if (index > 0) (index - 1).coerceAtLeast(0) else 0
}

/** Dialog の外側の画面で読んだ motionAllowed をシート内の切替アニメーションへ引き継ぐ。 */
internal val LocalPickerMotionAllowed = compositionLocalOf { false }

/** PickerSheet のハンドルとヘッダーの両方から下ドラッグで閉じられるようにする修飾子。 */
private val LocalPickerSheetDragModifier = compositionLocalOf<Modifier> { Modifier }

@Composable
internal fun PickerHeader(
    title: String,
    close: () -> Unit,
    back: (() -> Unit)? = null,
    modifier: Modifier = Modifier,
) {
    val colors = MaterialTheme.colorScheme
    val sheetDrag = LocalPickerSheetDragModifier.current
    Row(
        modifier
            .fillMaxWidth()
            .then(sheetDrag)
            .padding(
                start = if (back != null) 4.dp else 14.dp,
                end = 6.dp,
                top = 4.dp,
                bottom = 2.dp,
            ),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        if (back != null) {
            IconButton(
                onClick = back,
                modifier = Modifier
                    .size(44.dp)
                    .semantics { contentDescription = "戻る" },
            ) {
                CompositionLocalProvider(LocalContentColor provides colors.onSurfaceVariant) {
                    ChatGlyph("back", 18.dp)
                }
            }
        }
        Text(
            title,
            modifier = Modifier.weight(1f),
            style = MaterialTheme.typography.titleSmall,
            color = colors.onSurface,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
        TextButton(
            onClick = close,
            contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
            colors = ButtonDefaults.textButtonColors(contentColor = colors.onSurfaceVariant),
        ) {
            Text("閉じる", fontSize = 13.sp)
        }
    }
}

@Composable
internal fun PickerSearchField(
    value: String,
    onValueChange: (String) -> Unit,
    placeholder: String,
    modifier: Modifier = Modifier,
    height: Dp = 48.dp,
) {
    val colors = MaterialTheme.colorScheme
    val textVerticalPadding = if (height < 48.dp) 4.dp else 6.dp
    Surface(
        modifier = modifier.heightIn(min = height),
        shape = RoundedCornerShape(10.dp),
        color = colors.surfaceContainerHigh,
        border = BorderStroke(1.dp, colors.outlineVariant.copy(alpha = 0.75f)),
    ) {
        Row(
            Modifier
                .fillMaxWidth()
                .heightIn(min = height)
                .padding(start = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            CompositionLocalProvider(LocalContentColor provides colors.onSurfaceVariant) {
                ChatGlyph("search", 16.dp)
            }
            BasicTextField(
                value = value,
                onValueChange = onValueChange,
                singleLine = true,
                textStyle = MaterialTheme.typography.bodyMedium.copy(
                    color = colors.onSurface,
                    fontSize = 14.sp,
                ),
                cursorBrush = SolidColor(colors.primary),
                modifier = Modifier
                    .weight(1f)
                    .padding(vertical = textVerticalPadding)
                    .semantics { contentDescription = placeholder },
                decorationBox = { inner ->
                    Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.CenterStart) {
                        if (value.isEmpty()) {
                            Text(
                                placeholder,
                                color = colors.onSurfaceVariant,
                                style = MaterialTheme.typography.bodyMedium.copy(fontSize = 14.sp),
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                        inner()
                    }
                },
            )
            Box(Modifier.size(height), contentAlignment = Alignment.Center) {
                if (value.isNotEmpty()) {
                    IconButton(
                        onClick = { onValueChange("") },
                        modifier = Modifier
                            .size(height)
                            .semantics { contentDescription = "検索をクリア" },
                    ) {
                        CompositionLocalProvider(LocalContentColor provides colors.onSurfaceVariant) {
                            ChatGlyph("close", 14.dp)
                        }
                    }
                }
            }
        }
    }
}

@Composable
internal fun ChatPickerSearch(
    value: String,
    onValueChange: (String) -> Unit,
    placeholder: String,
    modifier: Modifier = Modifier,
) {
    PickerSearchField(
        value = value,
        onValueChange = onValueChange,
        placeholder = placeholder,
        height = 40.dp,
        modifier = modifier
            .fillMaxWidth()
            .padding(horizontal = 12.dp, vertical = 6.dp),
    )
}

@Composable
internal fun PickerDivider(
    startIndent: Dp = 0.dp,
    endIndent: Dp = if (startIndent > 0.dp) 12.dp else 0.dp,
) {
    HorizontalDivider(
        modifier = Modifier.padding(start = startIndent, end = endIndent),
        thickness = 1.dp,
        color = MaterialTheme.colorScheme.outlineVariant,
    )
}

@Composable
internal fun PickerRow(
    selected: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    highlighted: Boolean = false,
    minHeight: Dp = 48.dp,
    horizontalSpacing: Dp = 8.dp,
    verticalPadding: Dp = 8.dp,
    role: Role = Role.RadioButton,
    enabled: Boolean = true,
    content: @Composable RowScope.() -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    val aoi = MaterialTheme.aoiColors
    val background = when {
        selected && highlighted -> aoi.chipSelectedContainer.copy(alpha = 0.85f)
        selected -> aoi.chipSelectedContainer.copy(alpha = 0.6f)
        highlighted -> colors.surfaceContainerHighest
        else -> Color.Transparent
    }
    Row(
        modifier
            .fillMaxWidth()
            .background(background)
            .selectable(selected = selected, enabled = enabled, role = role, onClick = onClick)
            .heightIn(min = minHeight)
            .padding(horizontal = 12.dp, vertical = verticalPadding),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(horizontalSpacing),
        content = content,
    )
}

@Composable
internal fun PickerCheck(
    checked: Boolean,
    modifier: Modifier = Modifier,
) {
    Box(modifier.width(24.dp), contentAlignment = Alignment.Center) {
        if (checked) {
            Text(
                "✓",
                color = MaterialTheme.colorScheme.primary,
                fontWeight = FontWeight.Bold,
                fontSize = 14.sp,
            )
        }
    }
}

@Composable
internal fun PickerMessage(
    text: String,
    modifier: Modifier = Modifier,
    loading: Boolean = false,
    error: Boolean = false,
    action: String? = null,
    onAction: (() -> Unit)? = null,
) {
    val colors = MaterialTheme.colorScheme
    Row(
        modifier
            .fillMaxWidth()
            .padding(horizontal = 16.dp, vertical = 16.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        if (loading) {
            CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp)
        }
        Text(
            text,
            modifier = Modifier.weight(1f),
            fontSize = 13.sp,
            color = if (error) colors.error else colors.onSurfaceVariant,
        )
        if (action != null && onAction != null) {
            TextButton(onClick = onAction) {
                Text(action, fontSize = 13.sp)
            }
        }
    }
}

@Composable
internal fun PickerSheet(
    visible: Boolean,
    onDismiss: () -> Unit,
    sheetHeight: ((availableHeight: Dp) -> Dp)? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    // Dialog の外側（画面側）で motionAllowed を読むことで、開いた直後の動き飛びを防ぐ。
    val animate = motionAllowed()
    val sheetState = remember { MutableTransitionState(false) }
    var mounted by remember { mutableStateOf(false) }
    val dragOffset = remember { Animatable(0f) }
    val scope = rememberCoroutineScope()

    LaunchedEffect(visible) {
        if (visible) {
            dragOffset.snapTo(0f)
            mounted = true
            sheetState.targetState = true
        } else {
            sheetState.targetState = false
            if (!animate) mounted = false
        }
    }
    LaunchedEffect(mounted, animate, sheetState.currentState, sheetState.targetState, sheetState.isIdle) {
        if (mounted && !sheetState.targetState && (!animate || (sheetState.isIdle && !sheetState.currentState))) {
            mounted = false
        }
    }

    if (!mounted) return

    Dialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(usePlatformDefaultWidth = false, decorFitsSystemWindows = false),
    ) {
        val view = LocalView.current
        SideEffect {
            (view.parent as? DialogWindowProvider)?.window?.setDimAmount(0f)
        }
        val colors = MaterialTheme.colorScheme
        val density = LocalDensity.current
        val currentDismiss by rememberUpdatedState(onDismiss)
        val currentAnimate by rememberUpdatedState(animate)

        val dragModifier = Modifier.pointerInput(density) {
            val tracker = VelocityTracker()
            var currentDragY = 0f
            var totalDragY = 0f
            detectVerticalDragGestures(
                onDragStart = {
                    tracker.resetTracking()
                    currentDragY = dragOffset.value
                    totalDragY = currentDragY
                    scope.launch { dragOffset.stop() }
                },
                onDragEnd = {
                    val velocityY = tracker.calculateVelocity().y
                    if (shouldDismissSheetDrag(currentDragY, velocityY, density.density)) {
                        currentDismiss()
                    } else {
                        scope.launch {
                            if (currentAnimate) {
                                dragOffset.animateTo(0f, Motion.enter())
                            } else {
                                dragOffset.snapTo(0f)
                            }
                        }
                    }
                },
                onDragCancel = {
                    scope.launch {
                        if (currentAnimate) {
                            dragOffset.animateTo(0f, Motion.enter())
                        } else {
                            dragOffset.snapTo(0f)
                        }
                    }
                },
                onVerticalDrag = { change, dragAmount ->
                    currentDragY = (currentDragY + dragAmount).coerceAtLeast(0f)
                    totalDragY += dragAmount
                    tracker.addPosition(change.uptimeMillis, Offset(0f, totalDragY))
                    if (currentDragY > 0f || dragAmount > 0f) {
                        change.consume()
                    }
                    val target = currentDragY
                    scope.launch { dragOffset.snapTo(target) }
                },
            )
        }

        Box(Modifier.fillMaxSize()) {
            AnimatedVisibility(
                visibleState = sheetState,
                enter = if (animate) fadeIn(Motion.slide()) else EnterTransition.None,
                exit = if (animate) fadeOut(Motion.exit()) else ExitTransition.None,
            ) {
                Box(
                    Modifier
                        .fillMaxSize()
                        .background(colors.scrim.copy(alpha = PICKER_SCRIM_ALPHA))
                        .clickable(
                            interactionSource = remember { MutableInteractionSource() },
                            indication = null,
                            onClickLabel = "閉じる",
                            onClick = onDismiss,
                        ),
                )
            }
            BoxWithConstraints(
                Modifier
                    .fillMaxSize()
                    .statusBarsPadding()
                    .navigationBarsPadding()
                    .imePadding(),
                contentAlignment = Alignment.BottomCenter,
            ) {
                val fixedHeight = sheetHeight?.invoke(maxHeight)
                AnimatedVisibility(
                    visibleState = sheetState,
                    enter = if (animate) {
                        slideInVertically(Motion.slide()) { it } + fadeIn(Motion.slide())
                    } else EnterTransition.None,
                    exit = if (animate) {
                        slideOutVertically(Motion.exit()) { it } + fadeOut(Motion.exit())
                    } else ExitTransition.None,
                ) {
                    val sheetModifier = Modifier
                        .fillMaxWidth()
                        .offset { IntOffset(0, dragOffset.value.roundToInt()) }
                        .let { if (fixedHeight != null) it.height(fixedHeight) else it }
                    Surface(
                        modifier = sheetModifier,
                        shape = RoundedCornerShape(topStart = 18.dp, topEnd = 18.dp),
                        color = colors.surfaceContainerLow,
                        border = BorderStroke(1.dp, colors.outlineVariant),
                        shadowElevation = PickerSurfaceElevation,
                    ) {
                        CompositionLocalProvider(
                            LocalPickerMotionAllowed provides animate,
                            LocalPickerSheetDragModifier provides dragModifier,
                        ) {
                            Column(
                                Modifier
                                    .fillMaxWidth()
                                    .let { if (fixedHeight != null) it.fillMaxHeight() else it },
                            ) {
                                Box(
                                    Modifier
                                        .fillMaxWidth()
                                        .then(dragModifier)
                                        .padding(top = 8.dp, bottom = 4.dp),
                                    contentAlignment = Alignment.Center,
                                ) {
                                    Box(
                                        Modifier
                                            .size(width = 36.dp, height = 4.dp)
                                            .clip(RoundedCornerShape(2.dp))
                                            .background(colors.outlineVariant),
                                    )
                                }
                                content()
                            }
                        }
                    }
                }
            }
        }
    }
}

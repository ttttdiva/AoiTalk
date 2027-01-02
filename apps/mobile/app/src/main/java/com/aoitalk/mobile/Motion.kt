package com.aoitalk.mobile

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.CubicBezierEasing
import androidx.compose.animation.core.FiniteAnimationSpec
import androidx.compose.animation.core.tween
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp

/**
 * The one motion system, shared with the web (apps/web/src/shell/motion.ts).
 * What opens and closes moves: menus, sheets, dialogs, the drawer (Material's own motion)
 * and sections that open inside a screen ([Reveal]). Moving between screens or tabs,
 * in-place pages, and colour changes happen at once.
 */
internal object Motion {
    /** Closing, and press feedback. */
    const val QUICK = 100
    /** Anything that opens. */
    const val ENTER = 150
    /** Panels that come in from a screen edge. */
    const val SLIDE = 200
    val EnterEasing = CubicBezierEasing(0.2f, 0.8f, 0.2f, 1f)
    val ExitEasing = CubicBezierEasing(0.4f, 0f, 1f, 1f)
    fun <T> enter(): FiniteAnimationSpec<T> = tween(ENTER, easing = EnterEasing)
    fun <T> slide(): FiniteAnimationSpec<T> = tween(SLIDE, easing = EnterEasing)
    fun <T> exit(): FiniteAnimationSpec<T> = tween(QUICK, easing = ExitEasing)
}

/**
 * A section that opens inside a screen: it grows and fades in, and shrinks and fades out a
 * little faster. [spacing] repeats the parent's spacing between the section's own children.
 */
@Composable
internal fun Reveal(
    visible: Boolean,
    modifier: Modifier = Modifier,
    spacing: Dp = 0.dp,
    content: @Composable ColumnScope.() -> Unit,
) {
    AnimatedVisibility(
        visible,
        modifier,
        enter = expandVertically(Motion.enter()) + fadeIn(Motion.enter()),
        exit = shrinkVertically(Motion.exit()) + fadeOut(Motion.exit()),
    ) {
        Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(spacing), content = content)
    }
}

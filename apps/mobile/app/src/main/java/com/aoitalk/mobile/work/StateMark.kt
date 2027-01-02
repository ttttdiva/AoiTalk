package com.aoitalk.mobile.work

import androidx.compose.animation.core.*
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.size
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.aoitalk.mobile.aoiColors

/** While a member waits, its error is the reason for waiting. It failed only when nothing follows. */
internal fun memberMark(state: String, error: String?) =
    if (error != null && (state == "resting" || state == "stopped")) "failed" else state

internal fun chatMark(status: String, asks: Int, paused: Boolean) = when (status) {
    "blocked" -> if (asks > 0) "asking" else "halted"
    "queued" -> if (paused) "halted" else "waiting"
    "cancelled" -> "stopped"
    else -> status
}

// The same shapes, on the same 18 unit square, as StateMark in apps/web/src/features/work/Status.tsx.
private val shapes = mapOf(
    "running" to "M9 2.4a6.6 6.6 0 0 1 6.6 6.6",
    "ready" to "M9 2.6a6.4 6.4 0 1 1 0 12.8a6.4 6.4 0 1 1 0 -12.8z",
    "waiting" to "M4.6 2.6h8.8M4.6 15.4h8.8M5.7 2.8c0 3.4 2.2 4.4 3.3 6.2 1.1-1.8 3.3-2.8 3.3-6.2" +
        "M5.7 15.2c0-3.4 2.2-4.4 3.3-6.2 1.1 1.8 3.3 2.8 3.3 6.2M7.4 14.2h3.2",
    "resting" to "M14.6 10.7A6.2 6.2 0 1 1 7.3 3.4a5 5 0 0 0 7.3 7.3z",
    "asking" to "M4.4 3.4h9.2a1.6 1.6 0 0 1 1.6 1.6v5.4a1.6 1.6 0 0 1-1.6 1.6H9.2l-3.4 2.8V12H4.4" +
        "a1.6 1.6 0 0 1-1.6-1.6V5a1.6 1.6 0 0 1 1.6-1.6z",
    "halted" to "M6.6 4.4v9.2M11.4 4.4v9.2",
    "done" to "M3.8 9.6l3.5 3.5 7-7.4",
    "failed" to "M5 5l8 8M13 5l-8 8",
    "stopped" to "M9 2.6a6.4 6.4 0 1 1 0 12.8a6.4 6.4 0 1 1 0 -12.8zM7.2 7.2h3.6v3.6H7.2zM8.4 9h1.2",
)

/** A state told by shape and movement. Only going and waiting move, and nothing does when animations are off. */
@Composable
internal fun StateMark(state: String, label: String, modifier: Modifier = Modifier) {
    val colors = MaterialTheme.aoiColors
    val color = when (state) {
        "running" -> MaterialTheme.colorScheme.primary
        "done" -> colors.success
        "failed" -> colors.danger
        "asking", "halted" -> colors.warning
        else -> MaterialTheme.colorScheme.onSurfaceVariant
    }
    val shape = remember(state) { PathParser().parsePathString(shapes[state] ?: shapes.getValue("ready")).toPath() }
    val moves = LocalWorkMotion.current && state in listOf("running", "ready", "waiting", "resting", "asking")
    val phase = if (!moves) null else {
        val time = when (state) { "running" -> 1600; "ready" -> 7000; "asking" -> 1400; else -> 4500 }
        rememberInfiniteTransition(label = "状態").animateFloat(0f, 1f,
            infiniteRepeatable(tween(time, easing = LinearEasing)), label = state)
    }
    Canvas(modifier.size(18.dp).semantics { contentDescription = label }.graphicsLayer {
        val at = phase?.value ?: return@graphicsLayer
        when (state) {
            "running", "ready" -> rotationZ = at * 360f
            "waiting" -> rotationZ = FastOutSlowInEasing.transform(((at - .7f) / .3f).coerceAtLeast(0f)) * 180f
            else -> {
                // One swell and back. Asking swells early and then holds still.
                val length = if (state == "asking") .6f else 1f
                val swell = (1f - kotlin.math.cos((at / length).coerceAtMost(1f) * 2f * Math.PI.toFloat())) / 2f
                val size = if (state == "asking") 1f + swell * .14f else .86f + swell * .14f
                scaleX = size
                scaleY = size
                if (state == "resting") alpha = .6f + swell * .4f
            }
        }
    }) {
        scale(size.width / 18f, size.height / 18f, Offset.Zero) {
            if (state == "running") drawCircle(color, 6.6f, Offset(9f, 9f), .25f, Stroke(2f))
            stroke(shape, color, if (state == "waiting") 1.7f else 2f, dashed = state == "ready")
        }
    }
}

private fun DrawScope.stroke(shape: Path, color: androidx.compose.ui.graphics.Color, width: Float, dashed: Boolean) =
    drawPath(shape, color, style = Stroke(width, cap = StrokeCap.Round, join = StrokeJoin.Round,
        pathEffect = if (dashed) PathEffect.dashPathEffect(floatArrayOf(2.2f, 4.5f)) else null))

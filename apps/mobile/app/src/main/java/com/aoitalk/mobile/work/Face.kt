package com.aoitalk.mobile.work

import androidx.annotation.DrawableRes
import androidx.compose.animation.core.*
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.size
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.unit.dp
import com.aoitalk.mobile.R
import com.aoitalk.mobile.aoiColors

// Same providers and artwork as apps/web/src/features/chat/RouteIdentity.tsx.
@DrawableRes
internal fun providerMark(handle: String, logo: String): Int {
    if (handle.equals("AoiDots", ignoreCase = true)) return R.drawable.provider_aoitalk
    return when (logo.ifBlank { handle }.trim().lowercase().replace('_', '-')) {
        "routing-profile", "aoidots" -> R.drawable.provider_aoitalk
        "codex", "codex-cli" -> R.drawable.provider_codex
        "openai", "gpt-dots", "chatgpt-web" -> R.drawable.provider_openai
        "claude", "anthropic" -> R.drawable.provider_claude
        "claude-cli", "claude-code", "claude code" -> R.drawable.provider_claudecode
        "antigravity", "antigravity-cli" -> R.drawable.provider_antigravity
        "gemini", "gemini-web", "google" -> R.drawable.provider_gemini
        "grok", "grok-cli", "grok-bot", "xai" -> R.drawable.provider_grok
        "muse", "muse-remote" -> R.drawable.provider_muse
        "hiapi" -> R.drawable.provider_hiapi
        "openrouter" -> R.drawable.provider_openrouter
        "deepinfra" -> R.drawable.provider_deepinfra
        "deepseek" -> R.drawable.provider_deepseek
        "kimi", "moonshot" -> R.drawable.provider_kimi
        "ollama" -> R.drawable.provider_ollama
        "mistral", "mistral-vibe-cli" -> R.drawable.provider_mistral
        "opencode", "opencode-go", "opencode-free-cli" -> R.drawable.provider_opencode
        "kilo" -> R.drawable.provider_kilocode
        "blockrun" -> R.drawable.provider_blockrun
        "ovh" -> R.drawable.provider_ovh
        "groq" -> R.drawable.provider_groq
        "zai" -> R.drawable.provider_zai
        "cloudflare" -> R.drawable.provider_cloudflare
        "nvidia-nim" -> R.drawable.provider_nvidia
        "vercel-gateway", "vercel-credits" -> R.drawable.provider_vercel
        "cohere" -> R.drawable.provider_cohere
        "sglang" -> R.drawable.provider_sglang
        "openai-compatible-local", "local" -> R.drawable.provider_local
        else -> R.drawable.provider_unknown
    }
}

@Composable
internal fun Face(handle: String, state: String, modifier: Modifier = Modifier, logo: String = "",
                  name: String = handle) {
    val mark = providerMark(handle, logo)
    val tint = when (mark) {
        R.drawable.provider_aoitalk, R.drawable.provider_sglang -> Color.Unspecified
        else -> MaterialTheme.colorScheme.onSurface
    }
    val running = state == "running"
    val waiting = state == "waiting" || state == "ready" || state == "queued" || state == "blocked"
    val ring = if (running) MaterialTheme.aoiColors.success else MaterialTheme.colorScheme.onSurfaceVariant
    val angle = if (running && LocalWorkMotion.current) {
        rememberInfiniteTransition(label = "担当").animateFloat(
            0f, 360f, infiniteRepeatable(tween(1800, easing = LinearEasing)), label = "動いている",
        )
    } else null
    val frame = modifier.size(32.dp).then(when (state) {
        "stopped", "failed", "cancelled" -> Modifier.alpha(.45f)
        else -> Modifier
    })
    Box(frame, contentAlignment = Alignment.Center) {
        if (running || waiting) Box(Modifier.matchParentSize().then(
            if (angle == null) Modifier else Modifier.graphicsLayer { rotationZ = angle.value }
        ).drawWithCache {
            val width = 1.4.dp.toPx()
            val side = size.minDimension - width
            val stroke = Stroke(width, cap = StrokeCap.Round,
                pathEffect = if (waiting) PathEffect.dashPathEffect(floatArrayOf(2.dp.toPx(), 3.dp.toPx())) else null)
            onDrawBehind {
                drawArc(ring, -90f, if (running) 268f else 360f, false,
                    Offset(width / 2, width / 2), Size(side, side), style = stroke)
            }
        })
        Icon(
            painterResource(mark), "$name、${statusLabel(state)}",
            Modifier.fillMaxSize(if (running || waiting) .66f else .82f),
            tint = tint,
        )
    }
}

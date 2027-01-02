package com.aoitalk.mobile.chat

import android.graphics.BitmapFactory
import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.rig.RigCanvas
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext

internal fun Room.avatarSlug(): String? = if (!thread.group) thread.character else
    lines.lastOrNull { it.role == "assistant" }?.speaker?.takeIf { it in thread.groupCharacters }

/** Loading history or receiving another part of a stream must never trigger a reply reaction. */
internal class ReplyTracker {
    private var known: Set<String>? = null

    fun observe(lines: List<Line>, awaiting: Boolean): Boolean {
        val before = known
        if (before != null && awaiting) return false
        known = lines.mapTo(hashSetOf(), Line::id)
        if (before == null) return false
        return lines.any { it.id !in before && it.role == "assistant" && it.text.isNotBlank() && !it.failed }
    }
}

@Composable
internal fun RigImage(
    client: MobileClient,
    path: String,
    modifier: Modifier,
    contentDescription: String? = null,
    contentScale: ContentScale = ContentScale.Fit,
    alignment: Alignment = Alignment.Center,
) {
    val grant by client.permissionRevision.collectAsStateWithLifecycle()
    var image by remember(client, path, grant) { mutableStateOf<ImageBitmap?>(null) }
    LaunchedEffect(client, path) {
        try {
            val bytes = client.mediaBytes(path, 16 * 1024 * 1024)
            val decoded = withContext(Dispatchers.Default) {
                val options = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                BitmapFactory.decodeByteArray(bytes, 0, bytes.size, options)
                val size = maxOf(options.outHeight, options.outWidth)
                if (size !in 1..16384) return@withContext null
                options.inJustDecodeBounds = false
                while (size / options.inSampleSize.coerceAtLeast(1) > 1024) {
                    options.inSampleSize = options.inSampleSize.coerceAtLeast(1) * 2
                }
                BitmapFactory.decodeByteArray(bytes, 0, bytes.size, options)?.asImageBitmap()
            }
            if (grant == client.permissionRevision.value) image = decoded
        } catch (e: Exception) { if (e is CancellationException) throw e }
    }
    image?.let { Image(it, contentDescription, modifier, alignment = alignment, contentScale = contentScale) }
}

@Composable
internal fun ConversationStage(
    client: MobileClient,
    room: Room,
    characterId: String?,
    settings: ChatAppearance?,
    voice: String,
    modifier: Modifier,
    onAvatar: (String?) -> Unit,
    content: @Composable () -> Unit,
) {
    val store = LocalAppearance.current
    val thread = room.thread
    val motion = motionAllowed()
    val generation = store.generation
    val grant by client.permissionRevision.collectAsStateWithLifecycle()
    val online by client.online.collectAsStateWithLifecycle()
    var visible by remember { mutableStateOf(false) }
    LifecycleResumeEffect(client, thread.id) {
        visible = true
        onPauseOrDispose { visible = false }
    }
    val alias = characterId ?: room.avatarSlug().orEmpty()
    val show = visible && settings?.avatar == true && alias.isNotBlank() && !room.loading
    var catalog by remember(client, alias, grant, show, generation) { mutableStateOf<RigCatalog?>(null) }
    LaunchedEffect(client, alias, show, generation, online) {
        if (!show || alias.isBlank()) return@LaunchedEffect
        val revision = client.permissionRevision.value
        try {
            val result = store.rig.catalog(alias, characterId)
            if (revision == client.permissionRevision.value) catalog = result
        } catch (e: Exception) {
            if (e is CancellationException) throw e
            catalog = null
        }
    }
    val stage = catalog?.takeIf { show }
    val item = stage?.selected?.takeIf { it.playable }
    DisposableEffect(stage?.character, item?.id) {
        onAvatar(stage?.character?.takeIf { item != null })
        onDispose { onAvatar(null) }
    }

    val tracker = remember(thread.id, alias, item?.id) { ReplyTracker() }
    var expression by remember(tracker) { mutableStateOf("neutral") }
    var reaction by remember(tracker) { mutableIntStateOf(0) }
    LaunchedEffect(tracker, room.lines, room.state.awaiting) {
        if (item != null && tracker.observe(room.lines, room.state.awaiting)) reaction++
    }
    LaunchedEffect(tracker, reaction) {
        if (reaction > 0) {
            expression = room.lines.lastOrNull { it.role == "assistant" && !it.failed }?.reaction ?: "happy"
            delay(2200)
            expression = "neutral"
        }
    }

    val input = if (visible && settings?.wave == true && motion) remember(thread.id) { WaveInput() } else null
    Box(modifier.clipToBounds().observeWaves(input)) {
        if (input != null) WaveBackground(input, Modifier.matchParentSize())
        if (stage != null) {
            val layer = Modifier.matchParentSize().padding(horizontal = 12.dp).alpha(0.14f).clearAndSetSemantics {}
            if (item != null) {
                val state = when {
                    voice == "speaking" -> "speaking"
                    voice == "listening" -> "listening"
                    room.state.awaiting || voice == "transcribing" -> "thinking"
                    else -> "idle"
                }
                key(client, item.id, grant, generation) {
                    var supported by remember { mutableStateOf(item.capabilities.strings("expressions")) }
                    var unavailable by remember { mutableStateOf(false) }
                    if (!unavailable) {
                        RigCanvas(client, stage.character, item.id, modifier = layer, state = state,
                            expression = expression.takeIf { it in supported } ?: "neutral", paused = !motion,
                            onLoad = { if (it != "ready" && it != "loading") unavailable = true },
                            onCapabilities = { supported = it.strings("expressions") })
                    } else if (stage.source) {
                        RigImage(client, rigPath(stage.character) + "/source.png", layer)
                    }
                }
            } else if (stage.source) {
                Box(layer, contentAlignment = Alignment.Center) {
                    RigImage(client, rigPath(stage.character) + "/source.png", Modifier.height(180.dp).fillMaxWidth())
                }
            }
        }
        content()
    }
}

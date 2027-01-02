package com.aoitalk.mobile.chat

import android.graphics.ImageDecoder
import android.net.Uri
import androidx.compose.foundation.Image
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.content.MediaType
import androidx.compose.foundation.content.consume
import androidx.compose.foundation.content.contentReceiver
import androidx.compose.foundation.content.hasMediaType
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.input.TextFieldState
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.unit.dp
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.docs.acceptsShared
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

@Composable
internal fun DraftAttachment(
    client: MobileClient, file: Attachment, projectId: String?, remove: () -> Unit,
    fallback: @Composable () -> Unit = {
        InputChip(false, remove, { Text(file.name + " を外す") })
    },
) {
    DraftAttachment(client, file.name, file.explorerPath(projectId), file.type, true, remove, fallback)
}

@Composable
internal fun DraftAttachment(
    client: MobileClient?, name: String, path: String?, mime: String?, enabled: Boolean,
    remove: () -> Unit, fallback: @Composable () -> Unit,
) {
    if (client == null || path == null || !isAttachmentImage(name, mime)) {
        fallback()
        return
    }
    DraftPreview(name, enabled, remove) { ExplorerThumbnail(client, path, name, it) }
}

// Android shares are local until the user actually sends them.
@Composable
internal fun DraftAttachment(uri: Uri) {
    val context = LocalContext.current
    val preview by produceState<ImageBitmap?>(null, uri) {
        value = withContext(Dispatchers.IO) {
            runCatching {
                val resolver = context.contentResolver
                if (!acceptsShared(uri.scheme, uri.authority, context.packageName) ||
                    !isAttachmentImage(uri.lastPathSegment.orEmpty(), resolver.getType(uri))) return@runCatching null
                ImageDecoder.decodeBitmap(ImageDecoder.createSource(resolver, uri)) { decoder, info, _ ->
                    val longest = maxOf(info.size.width, info.size.height)
                    decoder.setTargetSampleSize(((longest + 255) / 256).coerceAtLeast(1))
                }.asImageBitmap()
            }.getOrNull()
        }
    }
    val image = preview ?: return
    DraftPreview("共有する画像") { Image(image, "共有する画像", it, contentScale = ContentScale.Crop) }
}

@Composable
private fun DraftPreview(
    name: String, enabled: Boolean = true, remove: (() -> Unit)? = null,
    thumbnail: @Composable (Modifier) -> Unit,
) {
    Box(Modifier.padding(vertical = 4.dp)) {
        thumbnail(Modifier.size(80.dp).clip(MaterialTheme.shapes.small))
        if (remove != null) IconButton(remove, Modifier.align(Alignment.TopEnd).size(40.dp)
            .semantics { contentDescription = name + "を外す" }, enabled = enabled) {
            Surface(shape = CircleShape, color = MaterialTheme.colorScheme.surface) {
                Box(Modifier.size(24.dp), contentAlignment = Alignment.Center) { ChatGlyph("close", 14.dp) }
            }
        }
    }
}

// Rich IME commits and paste use the state-based text field. Reflect external changes
// (restored drafts, mentions, send) without resetting an ongoing IME composition.
@OptIn(ExperimentalFoundationApi::class)
@Composable
internal fun rememberChatInput(value: TextFieldValue, change: (TextFieldValue) -> Unit): TextFieldState {
    val state = remember { TextFieldState(value.text, value.selection) }
    val latest by rememberUpdatedState(value)
    val onChange by rememberUpdatedState(change)
    LaunchedEffect(value.text, value.selection) {
        if (state.text.toString() != value.text || state.selection != value.selection) {
            state.edit {
                if (toString() != value.text) replace(0, length, value.text)
                selection = value.selection
            }
        }
    }
    LaunchedEffect(state) {
        snapshotFlow { TextFieldValue(state.text.toString(), state.selection, state.composition) }
            .collect { if (it != latest) onChange(it) }
    }
    return state
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
internal fun Modifier.receiveChatImages(enabled: Boolean, attach: (List<Uri>) -> Unit): Modifier {
    if (!enabled) return this
    val context = LocalContext.current
    return contentReceiver { content ->
        val images = mutableListOf<Uri>()
        val remaining = content.consume { item ->
            val uri = item.uri ?: return@consume false
            if (!acceptsShared(uri.scheme, uri.authority, context.packageName)) return@consume false
            val type = runCatching { context.contentResolver.getType(uri) }.getOrNull()
            val image = type?.startsWith("image/") ?: content.hasMediaType(MediaType.Image)
            if (image) images += uri
            image
        }
        if (images.isNotEmpty()) attach(images)
        remaining
    }
}

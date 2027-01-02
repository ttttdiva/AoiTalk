package com.aoitalk.mobile.chat

import android.util.LruCache
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

internal fun isAttachmentImage(name: String, mime: String?): Boolean =
    mime?.startsWith("image/", ignoreCase = true) == true || fileMediaKind(name) == FileMediaKind.Image ||
        name.substringAfterLast('.', "").lowercase() in setOf("heic", "heif", "avif")

internal data class AttachmentImageFrame(val widthDp: Float, val heightDp: Float, val cropped: Boolean = false)

private const val MAX_ATTACHMENT_IMAGE_WIDTH_DP = 260f
private const val MAX_ATTACHMENT_IMAGE_HEIGHT_DP = 320f
private const val MIN_ATTACHMENT_ASPECT = 0.35f
private const val MAX_ATTACHMENT_ASPECT = 3.0f

/**
 * Fit an image's natural aspect ratio inside [maxWidthDp] x [maxHeightDp] with no letterbox bands.
 * Extreme aspect ratios are gently clamped and rendered with Crop so they stay legible.
 */
internal fun attachmentImageSize(
    widthPx: Int?,
    heightPx: Int?,
    maxWidthDp: Float = MAX_ATTACHMENT_IMAGE_WIDTH_DP,
    maxHeightDp: Float = MAX_ATTACHMENT_IMAGE_HEIGHT_DP,
): AttachmentImageFrame {
    val safeMaxWidth = maxWidthDp.coerceAtLeast(1f)
    val safeMaxHeight = maxHeightDp.coerceAtLeast(1f)
    if (widthPx == null || heightPx == null || widthPx <= 0 || heightPx <= 0) {
        return AttachmentImageFrame(minOf(200f, safeMaxWidth), minOf(150f, safeMaxHeight), cropped = false)
    }
    val rawRatio = widthPx.toFloat() / heightPx.toFloat()
    val ratio = rawRatio.coerceIn(MIN_ATTACHMENT_ASPECT, MAX_ATTACHMENT_ASPECT)
    var width = safeMaxWidth
    var height = width / ratio
    if (height > safeMaxHeight) {
        height = safeMaxHeight
        width = height * ratio
    }
    return AttachmentImageFrame(width, height, cropped = rawRatio != ratio)
}

private val attachmentImageSizes = LruCache<String, Pair<Int, Int>>(128)

private data class MediaSource(val endpoint: String, val query: Map<String, String> = emptyMap(), val preview: String = endpoint) {
    fun thumbnail(size: Int) = MediaSource(preview, query + ("size" to size.toString()))
}

private fun explorer(path: String) =
    MediaSource("/api/explorer/download", mapOf("path" to path), "/api/explorer/image-thumbnail")

@Composable
private fun loadImage(client: MobileClient, source: MediaSource): Result<ImageBitmap>? {
    val revision by client.permissionRevision.collectAsStateWithLifecycle()
    val online by client.online.collectAsStateWithLifecycle()
    var result by remember(client, source) { mutableStateOf<Result<ImageBitmap>?>(null) }
    var loadedAt by remember(client, source) { mutableLongStateOf(revision) }
    // A 403 itself changes the permission revision. Revalidate displayed images only,
    // or a denied thumbnail would repeatedly invalidate the whole account cache.
    val stale = result?.isSuccess == true && loadedAt != revision
    LaunchedEffect(client, source, stale, online) {
        if (!online || result?.isSuccess == true && !stale) return@LaunchedEffect
        val requestedAt = client.permissionRevision.value
        result = try {
            val bytes = client.mediaBytes(source.endpoint, IMAGE_VIEW_LIMIT, source.query)
            Result.success(withContext(Dispatchers.Default) { decodeViewImage(bytes) })
        } catch (cancel: CancellationException) {
            throw cancel
        } catch (failure: Exception) {
            Result.failure(failure)
        }
        loadedAt = requestedAt
    }
    if (!online && (stale || result == null)) return Result.failure(java.io.IOException())
    return if (stale) null else result
}

@Composable
internal fun ExplorerThumbnail(client: MobileClient, path: String, name: String, modifier: Modifier) {
    val preview = loadImage(client, explorer(path).thumbnail(320))
    Thumbnail(preview, name, modifier, ContentScale.Crop)
}

@Composable
private fun Thumbnail(preview: Result<ImageBitmap>?, name: String, modifier: Modifier, scale: ContentScale) {
    Box(modifier.background(MaterialTheme.colorScheme.surfaceVariant), contentAlignment = Alignment.Center) {
        when {
            preview == null -> CircularProgressIndicator(Modifier.size(24.dp), strokeWidth = 2.dp)
            preview.isSuccess -> Image(preview.getOrThrow(), name, Modifier.fillMaxSize(), contentScale = scale)
            else -> Text(name, Modifier.padding(8.dp), maxLines = 2, overflow = TextOverflow.Ellipsis,
                color = MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.labelMedium)
        }
    }
}

@Composable
private fun MessageFile(client: MobileClient, source: MediaSource, name: String, mime: String?) {
    if (isAttachmentImage(name, mime)) {
        var expanded by remember(client, source) { mutableStateOf(false) }
        val revision by client.permissionRevision.collectAsStateWithLifecycle()
        val cacheKey = remember(client.scope, revision, source) {
            val query = source.query.entries.sortedBy { it.key }.joinToString("&") { "${it.key}=${it.value}" }
            "${client.scope}|$revision|${source.preview}|$query"
        }
        val preview = loadImage(client, source.thumbnail(640))
        val bitmap = preview?.getOrNull()
        SideEffect {
            if (bitmap != null) attachmentImageSizes.put(cacheKey, bitmap.width to bitmap.height)
        }
        val dims = bitmap?.let { it.width to it.height } ?: attachmentImageSizes.get(cacheKey)
        BoxWithConstraints {
            val limitWidth = if (maxWidth.value.isFinite()) minOf(maxWidth.value, MAX_ATTACHMENT_IMAGE_WIDTH_DP)
                else MAX_ATTACHMENT_IMAGE_WIDTH_DP
            val frame = attachmentImageSize(dims?.first, dims?.second, limitWidth, MAX_ATTACHMENT_IMAGE_HEIGHT_DP)
            val scale = if (frame.cropped) ContentScale.Crop else ContentScale.Fit
            Thumbnail(preview, name, Modifier.padding(vertical = 4.dp).size(frame.widthDp.dp, frame.heightDp.dp)
                .clip(RoundedCornerShape(8.dp)).clickable(onClickLabel = "画像を拡大") { expanded = true }, scale)
        }
        if (expanded) FullScreen({ expanded = false }) {
            val original = loadImage(client, source)
            val image = original?.getOrNull() ?: preview?.getOrNull()
            when {
                image != null -> ZoomableImage(image, name)
                original == null -> CircularProgressIndicator(Modifier.align(Alignment.Center))
                else -> Text(mediaFailureMessage(requireNotNull(original.exceptionOrNull()), FileMediaKind.Image),
                    Modifier.align(Alignment.Center).padding(24.dp), color = MaterialTheme.aoiColors.mediaStageText)
            }
        }
    } else {
        val action = rememberAction(client, source)
        val contract = remember(mime) { ActivityResultContracts.CreateDocument(mime ?: "application/octet-stream") }
        val save = rememberLauncherForActivityResult(contract) { uri ->
            if (uri != null) action.run { client.download(source.endpoint, uri, source.query) }
        }
        Box(Modifier.clickable(enabled = !action.busy, onClickLabel = "端末に保存") { save.launch(name) }
            .heightIn(min = 48.dp), contentAlignment = Alignment.CenterStart) {
            Text(name, style = MaterialTheme.typography.labelLarge, color = MaterialTheme.colorScheme.primary)
        }
        ActionStatus(action)
    }
}

@Composable
internal fun ExplorerAttachment(client: MobileClient?, path: String, name: String, mime: String?) {
    if (client == null || path.isBlank()) Note(name)
    else key(client, path) { MessageFile(client, explorer(path), name, mime) }
}

/** Only drafts and local turns use the uploader's path. Server messages may belong to another person. */
@Composable
internal fun MessageAttachments(client: MobileClient?, row: Line, threadId: String?, projectId: String? = null) {
    row.attachments.forEachIndexed { index, file ->
        if (client != null && threadId != null) {
            val endpoint = "${threadPath(threadId)}/messages/${segment(row.id)}/attachments/$index"
            key(client, endpoint) { MessageFile(client, MediaSource(endpoint), file.name, file.type) }
        } else {
            ExplorerAttachment(client, file.explorerPath(projectId).orEmpty(), file.name, file.type)
        }
    }
}

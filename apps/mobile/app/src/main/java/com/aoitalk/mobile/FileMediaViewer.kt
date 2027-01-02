package com.aoitalk.mobile

import android.graphics.ImageDecoder
import android.media.AudioAttributes
import android.media.MediaDataSource
import android.media.MediaPlayer
import android.view.SurfaceHolder
import android.view.SurfaceView
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob

import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import java.io.IOException
import java.nio.ByteBuffer

private const val MAX_ZOOM = 6f
private const val TAP_ZOOM = 3f

/** EXIF rotation is applied by the decoder. The edge limit keeps zoomed photos inside the heap. */
internal fun decodeViewImage(bytes: ByteArray): ImageBitmap = try {
    ImageDecoder.decodeBitmap(ImageDecoder.createSource(ByteBuffer.wrap(bytes))) { decoder, info, _ ->
        decoder.setTargetSampleSize(imageSampleSize(info.size.width, info.size.height))
    }.asImageBitmap()
} catch (_: IOException) {
    throw MediaUndecodable()
} catch (_: IllegalArgumentException) {
    throw MediaUndecodable()
} catch (_: IllegalStateException) {
    throw MediaUndecodable()
} catch (_: OutOfMemoryError) {
    throw MediaTooLarge()
}

/**
 * The picture or the video of one Files entry, read with the same authenticated route and
 * the same path the explicit save uses. Nothing is written to storage.
 * A permission change drops what is on screen and asks the server again.
 */
@Composable
internal fun FileMediaViewer(
    client: AuthenticatedClient, endpoint: String, path: String, name: String, kind: FileMediaKind, modifier: Modifier = Modifier,
) {
    val revision by client.permissionRevision.collectAsStateWithLifecycle()
    Box(modifier.fillMaxWidth().background(MaterialTheme.aoiColors.mediaStage), contentAlignment = Alignment.Center) {
        when (kind) {
            FileMediaKind.Image -> PictureStage(client, "$endpoint/download", path, name, revision)
            FileMediaKind.Video -> VideoStage(client, "$endpoint/download", path, name, revision)
        }
    }
}

@Composable
private fun StageMessage(text: String, retry: (() -> Unit)?, busy: Boolean = false) {
    val stageText = MaterialTheme.aoiColors.mediaStageText
    Column(Modifier.fillMaxWidth().padding(24.dp), horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(12.dp)) {
        if (busy) CircularProgressIndicator(color = stageText)
        Text(text, color = stageText, textAlign = TextAlign.Center, style = MaterialTheme.typography.bodyMedium)
        if (retry != null) OutlinedButton(retry, colors = ButtonDefaults.outlinedButtonColors(contentColor = stageText)) {
            Text("再試行")
        }
    }
}

/** A round icon on the dark media stage. It has a real touch target and is readable in both themes. */
@Composable
private fun StageButton(label: String, icon: String, modifier: Modifier = Modifier, onClick: () -> Unit) {
    val aoi = MaterialTheme.aoiColors
    Surface(onClick, modifier.padding(8.dp).semantics { contentDescription = label }, shape = CircleShape,
        color = aoi.mediaStageScrim, contentColor = aoi.mediaStageText) {
        Box(Modifier.size(48.dp), contentAlignment = Alignment.Center) { FileGlyph(icon) }
    }
}

/** The whole screen for the stage. Back or the close button returns to the Files view. */
@Composable
internal fun FullScreen(close: () -> Unit, content: @Composable BoxScope.() -> Unit) {
    val stage = MaterialTheme.aoiColors.mediaStage
    Dialog(onDismissRequest = close, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        Box(Modifier.fillMaxSize().background(stage)) {
            content()
            StageButton("閉じる", FileIcons.Close, Modifier.align(Alignment.TopEnd), close)
        }
    }
}

@Composable
private fun PictureStage(client: AuthenticatedClient, url: String, path: String, name: String, revision: Long) {
    var attempt by remember { mutableIntStateOf(0) }
    var fullscreen by rememberSaveable(path) { mutableStateOf(false) }
    var result by remember(client, url, path, revision, attempt) { mutableStateOf<Result<ImageBitmap>?>(null) }
    LaunchedEffect(client, url, path, revision, attempt) {
        result = try {
            val bytes = client.viewBytes(url, mapOf("path" to path), IMAGE_VIEW_LIMIT)
            Result.success(withContext(Dispatchers.Default) { decodeViewImage(bytes) })
        } catch (cancel: CancellationException) {
            throw cancel
        } catch (failure: Exception) {
            Result.failure(failure)
        }
    }
    val loaded = result
    when {
        loaded == null -> StageMessage("画像を読み込み中…", null, busy = true)
        loaded.isFailure -> StageMessage(
            mediaFailureMessage(requireNotNull(loaded.exceptionOrNull()), FileMediaKind.Image),
            if (loaded.exceptionOrNull() is MediaTooLarge) null else { { attempt++ } },
        )
        else -> {
            val image = loaded.getOrThrow()
            if (fullscreen) {
                FullScreen({ fullscreen = false }) { ZoomableImage(image, name) }
            } else Box(Modifier.fillMaxSize()) {
                ZoomableImage(image, name)
                StageButton("全画面", FileIcons.Expand, Modifier.align(Alignment.TopEnd)) { fullscreen = true }
            }
        }
    }
}

/** Pinch to zoom, drag to pan once zoomed, double tap to zoom in or back out. */
@Composable
internal fun ZoomableImage(image: ImageBitmap, description: String) {
    var scale by remember(image) { mutableFloatStateOf(1f) }
    var panX by remember(image) { mutableFloatStateOf(0f) }
    var panY by remember(image) { mutableFloatStateOf(0f) }
    BoxWithConstraints(Modifier.fillMaxSize().clipToBounds()) {
        val width = constraints.maxWidth.toFloat()
        val height = constraints.maxHeight.toFloat()
        val fit = minOf(width / image.width, height / image.height)
        val shownWidth = image.width * fit
        val shownHeight = image.height * fit
        fun zoomTo(next: Float, anchor: Offset, shift: Offset) {
            val limited = next.coerceIn(1f, MAX_ZOOM)
            panX = clampPan(zoomedOffset(panX, scale, limited, anchor.x, width / 2f) + shift.x, limited, width, shownWidth)
            panY = clampPan(zoomedOffset(panY, scale, limited, anchor.y, height / 2f) + shift.y, limited, height, shownHeight)
            scale = limited
        }
        Image(image, description, Modifier.fillMaxSize()
            .pointerInput(image, width, height) {
                detectTapGestures(onDoubleTap = { tap ->
                    if (scale > 1.05f) zoomTo(1f, tap, Offset.Zero) else zoomTo(TAP_ZOOM, tap, Offset.Zero)
                })
            }
            .pointerInput(image, width, height) {
                detectTransformGestures { centroid, pan, zoom, _ -> zoomTo(scale * zoom, centroid, pan) }
            }
            .graphicsLayer { scaleX = scale; scaleY = scale; translationX = panX; translationY = panY },
            contentScale = ContentScale.Fit)
    }
}

/**
 * One streamed file. Reads go through the authenticated session as byte ranges,
 * so only what the player asks for is fetched, and closing the stage cancels any request in flight.
 */
internal class RemoteVideo(client: AuthenticatedClient, url: String, path: String) {
    private val job = SupervisorJob()
    private val ahead = java.util.concurrent.Executors.newSingleThreadExecutor { task ->
        Thread(task, "files-media-ahead").apply { isDaemon = true }
    }
    /** The read that actually stopped playback. A run fetched ahead and never needed is not a failure. */
    @Volatile var failure: Throwable? = null
        private set
    val bytes = RangedBytes(RangeFetcher { start, end, version ->
        runBlocking(job) { client.viewRange(url, mapOf("path" to path), start, end, version) }
    }, ahead = ahead)

    fun note(error: Throwable) {
        if (failure == null) failure = error
    }

    fun close() {
        bytes.close()
        job.cancel()
        ahead.shutdownNow()
    }
}

private class RangedSource(private val video: RemoteVideo) : MediaDataSource() {
    private fun <T> guarded(read: () -> T): T = try {
        read()
    } catch (error: Exception) {
        video.note(error)
        throw IOException("メディアを読み込めません。", error)
    }

    override fun getSize(): Long = guarded { video.bytes.size() }

    override fun readAt(position: Long, buffer: ByteArray, offset: Int, size: Int): Int =
        guarded { video.bytes.read(position, buffer, offset, size) }

    override fun close() = video.close()
}

/**
 * What a new player must pick up: where to continue, whether it was playing and whether the
 * full screen was open. It outlives the player, so a retry, a permission refresh or a rotation
 * does not send the viewer back to the start.
 */
private class Playback(resume: Long = 0L, wasPlaying: Boolean = true, fullscreen: Boolean = false) {
    var resume by mutableLongStateOf(resume)
    var wasPlaying by mutableStateOf(wasPlaying)
    var fullscreen by mutableStateOf(fullscreen)

    companion object {
        val Saver = androidx.compose.runtime.saveable.listSaver<Playback, Any>(
            save = { listOf(it.resume, it.wasPlaying, it.fullscreen) },
            restore = { Playback(it[0] as Long, it[1] as Boolean, it[2] as Boolean) },
        )
    }
}

@Composable
private fun VideoStage(client: AuthenticatedClient, url: String, path: String, name: String, revision: Long) {
    var attempt by remember { mutableIntStateOf(0) }
    val playback = rememberSaveable(path, saver = Playback.Saver) { Playback() }
    val video = remember(client, url, path, revision, attempt) { RemoteVideo(client, url, path) }
    DisposableEffect(video) { onDispose { video.close() } }
    var probe by remember(video) { mutableStateOf<Result<Long>?>(null) }
    LaunchedEffect(video) {
        probe = try {
            Result.success(withContext(Dispatchers.IO) { video.bytes.size() })
        } catch (cancel: CancellationException) {
            throw cancel
        } catch (failure: Exception) {
            Result.failure(video.failure ?: failure)
        }
    }
    val checked = probe
    when {
        checked == null -> StageMessage("動画を読み込み中…", null, busy = true)
        checked.isFailure -> StageMessage(
            mediaFailureMessage(requireNotNull(checked.exceptionOrNull()), FileMediaKind.Video),
            if (checked.exceptionOrNull() is MediaNotRangeable) null else { { attempt++ } },
        )
        else -> VideoPlayer(video, name, playback) { attempt++ }
    }
}

@Composable
private fun VideoPlayer(video: RemoteVideo, name: String, playback: Playback, retry: () -> Unit) {
    val owner = LocalLifecycleOwner.current
    val player = remember(video) { MediaPlayer() }
    var ready by remember(video) { mutableStateOf(false) }
    var failure by remember(video) { mutableStateOf<Throwable?>(null) }
    var playing by remember(video) { mutableStateOf(false) }
    var ended by remember(video) { mutableStateOf(false) }
    var position by remember(video) { mutableLongStateOf(0L) }
    var length by remember(video) { mutableLongStateOf(0L) }
    var ratio by remember(video) { mutableFloatStateOf(16f / 9f) }
    var scrubbing by remember(video) { mutableStateOf(false) }
    var scrub by remember(video) { mutableFloatStateOf(0f) }
    var seeking by remember(video) { mutableStateOf(false) }
    val display = remember(player) { arrayOfNulls<SurfaceHolder>(1) }

    DisposableEffect(player, owner) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_PAUSE) {
                playback.wasPlaying = playing
                if (playing) {
                    runCatching { player.pause() }
                    playing = false
                }
            }
        }
        owner.lifecycle.addObserver(observer)
        player.setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
            .setContentType(AudioAttributes.CONTENT_TYPE_MOVIE).build())
        player.setOnErrorListener { _, _, _ ->
            failure = video.failure ?: MediaUndecodable()
            ready = false
            playing = false
            true
        }
        player.setOnVideoSizeChangedListener { _, width, height ->
            if (width > 0 && height > 0) ratio = width.toFloat() / height
        }
        player.setOnSeekCompleteListener { seeking = false }
        player.setOnPreparedListener {
            length = it.duration.toLong().coerceAtLeast(0L)
            ready = true
            if (playback.resume > 0 && length > 0) {
                seeking = true
                it.seekTo(playback.resume.coerceAtMost(length), MediaPlayer.SEEK_CLOSEST_SYNC)
            }
            if (playback.wasPlaying && owner.lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) {
                it.start()
                playing = true
            }
        }
        player.setOnCompletionListener {
            playing = false
            ended = true
            playback.wasPlaying = false
            playback.resume = 0L
            position = length
        }
        try {
            player.setDataSource(RangedSource(video))
            player.prepareAsync()
        } catch (error: Exception) {
            failure = video.failure ?: error
        }
        onDispose {
            owner.lifecycle.removeObserver(observer)
            player.setOnPreparedListener(null)
            player.setOnErrorListener(null)
            player.setOnSeekCompleteListener(null)
            player.setOnCompletionListener(null)
            player.setOnVideoSizeChangedListener(null)
            player.release()
            video.close()
        }
    }
    LaunchedEffect(player, ready) {
        while (ready) {
            try {
                if (!scrubbing && !seeking && !ended) {
                    position = player.currentPosition.toLong()
                    playback.resume = position
                }
            } catch (_: IllegalStateException) {
                break
            }
            delay(250)
        }
    }

    fun toggle() {
        if (!ready) return
        if (playing) {
            player.pause()
            playing = false
        } else {
            if (ended) {
                ended = false
                position = 0L
                seeking = true
                player.seekTo(0L, MediaPlayer.SEEK_CLOSEST_SYNC)
            }
            player.start()
            playing = true
        }
        playback.wasPlaying = playing
    }
    fun jump(target: Long) {
        if (!ready || length <= 0) return
        val next = target.coerceIn(0L, length)
        position = next
        playback.resume = next
        ended = false
        seeking = true
        player.seekTo(next, MediaPlayer.SEEK_CLOSEST_SYNC)
    }

    failure?.let { problem ->
        StageMessage(mediaFailureMessage(problem, FileMediaKind.Video), if (problem is MediaNotRangeable) null else retry)
        return
    }

    @Composable
    fun Controls(compact: Boolean, inDialog: Boolean) {
        val aoi = MaterialTheme.aoiColors
        val stageText = aoi.mediaStageText
        val toggleButton: @Composable () -> Unit = {
            FileIcon(if (playing) "一時停止" else if (ended) "最初から" else "再生",
                if (playing) FileIcons.Pause else if (ended) FileIcons.Replay else FileIcons.Play) { toggle() }
        }
        val shown = if (scrubbing) (scrub * length).toLong() else position
        val seekBar: @Composable RowScope.() -> Unit = {
            Text(formatClock(shown), color = stageText, style = MaterialTheme.typography.labelMedium)
            Slider(
                value = if (scrubbing) scrub else (position.toFloat() / length).coerceIn(0f, 1f),
                onValueChange = { scrubbing = true; scrub = it },
                onValueChangeFinished = {
                    scrubbing = false
                    jump((scrub * length).toLong())
                },
                modifier = Modifier.weight(1f).padding(horizontal = 8.dp).semantics { contentDescription = "再生位置" },
            )
            Text(formatClock(length), color = stageText, style = MaterialTheme.typography.labelMedium)
        }
        CompositionLocalProvider(LocalContentColor provides stageText) {
        Column(Modifier.fillMaxWidth().background(aoi.mediaStageBar).padding(horizontal = 8.dp)) {
            if (compact) Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                toggleButton()
                if (length > 0) {
                    Spacer(Modifier.width(8.dp))
                    seekBar()
                } else Text(formatClock(position), Modifier.padding(start = 12.dp), color = stageText,
                    style = MaterialTheme.typography.labelMedium)
            } else {
                if (length > 0) Row(verticalAlignment = Alignment.CenterVertically, content = seekBar)
                else Text(formatClock(position), color = stageText, style = MaterialTheme.typography.labelMedium,
                    modifier = Modifier.padding(top = 8.dp))
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.Center,
                    verticalAlignment = Alignment.CenterVertically) {
                    FileIcon("10秒戻る", FileIcons.Rewind, length > 0) { jump(position - 10_000L) }
                    Spacer(Modifier.width(20.dp))
                    toggleButton()
                    Spacer(Modifier.width(20.dp))
                    FileIcon("10秒進む", FileIcons.Skip, length > 0) { jump(position + 10_000L) }
                }
            }
        }
        }
    }

    @Composable
    fun Body(inDialog: Boolean) {
        BoxWithConstraints(Modifier.fillMaxSize()) {
            val compact = maxHeight < 260.dp
            Column(Modifier.fillMaxSize()) {
                BoxWithConstraints(Modifier.weight(1f).fillMaxWidth(), contentAlignment = Alignment.Center) {
                    // A SurfaceView is not clipped by its parents, so it is sized from the room that exists.
                    if (maxWidth > 0.dp && maxHeight > 0.dp) {
                        val shownHeight = minOf(maxHeight, maxWidth / ratio)
                        AndroidView(factory = { context ->
                            SurfaceView(context).apply {
                                contentDescription = name
                                holder.addCallback(object : SurfaceHolder.Callback {
                                    override fun surfaceCreated(holder: SurfaceHolder) {
                                        display[0] = holder
                                        runCatching {
                                            player.setDisplay(holder)
                                            player.setScreenOnWhilePlaying(true)
                                        }
                                    }
                                    override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) = Unit
                                    override fun surfaceDestroyed(holder: SurfaceHolder) {
                                        // The next surface may already be attached when the old one goes away.
                                        if (display[0] === holder) {
                                            display[0] = null
                                            runCatching { player.setDisplay(null) }
                                        }
                                    }
                                })
                            }
                        }, modifier = Modifier.size(shownHeight * ratio, shownHeight))
                    }
                    if (!ready || seeking) CircularProgressIndicator(color = MaterialTheme.aoiColors.mediaStageText)
                    if (!inDialog) StageButton("全画面", FileIcons.Expand, Modifier.align(Alignment.TopEnd)) { playback.fullscreen = true }
                }
                if (ready) Controls(compact, inDialog)
            }
        }
    }

    if (playback.fullscreen) {
        FullScreen({ playback.fullscreen = false }) { Body(true) }
        Box(Modifier.fillMaxSize())
    } else Body(false)
}

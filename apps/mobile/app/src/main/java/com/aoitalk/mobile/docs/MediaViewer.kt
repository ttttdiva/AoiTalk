package com.aoitalk.mobile.docs

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.media.MediaDataSource
import android.media.MediaPlayer
import android.view.SurfaceHolder
import android.view.SurfaceView
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import kotlinx.coroutines.*
import java.io.IOException

/** The streaming cache and authenticated previews must apply the same bounds.
 * Android leaves inSampleSize at zero until it is explicitly assigned. */
internal fun decodePicture(mini: Boolean, decode: (BitmapFactory.Options) -> Bitmap?): ImageBitmap? {
    val options = BitmapFactory.Options().apply {
        inJustDecodeBounds = true
        inSampleSize = 1
    }
    decode(options)
    if (options.outWidth <= 0 || options.outHeight <= 0) return null
    val edge = if (mini) 288 else 1600
    val largest = maxOf(options.outWidth, options.outHeight)
    while (largest.toLong() > edge.toLong() * options.inSampleSize) {
        options.inSampleSize *= 2
    }
    options.inJustDecodeBounds = false
    return decode(options)?.asImageBitmap()
}

internal suspend fun MediaVault.image(original: Original, mini: Boolean): ImageBitmap? =
    withContext(Dispatchers.IO) {
        open(original)?.use { input ->
            decodePicture(mini) { options ->
                if (!options.inJustDecodeBounds) input.rewind()
                BitmapFactory.decodeStream(input, null, options)
            }
        }
    }

private class EncryptedSource(private val reader: MediaReader) : MediaDataSource() {
    override fun getSize(): Long = reader.length
    override fun readAt(position: Long, buffer: ByteArray, offset: Int, size: Int): Int = try {
        reader.readAt(position, buffer, offset, size)
    } catch (failure: Exception) {
        throw IOException("メディアを読み込めません。", failure)
    }
    override fun close() = reader.close()
}

/** A player owns one pinned reader until release. No decrypted video or IPC
 * provider is exposed on disk. Decryption happens on the media callback thread. */
@Composable
private fun SecureVideo(reader: MediaReader, close: () -> Unit) {
    val owner = LocalLifecycleOwner.current
    val source = remember(reader) { EncryptedSource(reader) }
    val player = remember(reader) { MediaPlayer() }
    var ready by remember(reader) { mutableStateOf(false) }
    var failed by remember(reader) { mutableStateOf(false) }
    var active by remember(reader) { mutableStateOf(false) }
    var progress by remember(reader) { mutableFloatStateOf(0f) }
    var ratio by remember(reader) { mutableFloatStateOf(16f / 9f) }
    DisposableEffect(player, owner) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_PAUSE && active) {
                player.pause()
                active = false
            }
        }
        owner.lifecycle.addObserver(observer)
        player.setOnErrorListener { _, _, _ ->
            failed = true
            active = false
            ready = false
            true
        }
        player.setOnVideoSizeChangedListener { _, width, height ->
            if (width > 0 && height > 0) ratio = width.toFloat() / height
        }
        player.setOnPreparedListener {
            ready = true
            if (owner.lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) {
                it.start()
                active = true
            }
        }
        player.setOnCompletionListener { active = false; progress = 1f }
        try {
            player.setDataSource(source)
            player.prepareAsync()
        } catch (_: Exception) {
            failed = true
        }
        onDispose {
            owner.lifecycle.removeObserver(observer)
            player.setOnPreparedListener(null)
            player.setOnErrorListener(null)
            player.release()
            source.close()
        }
    }
    LaunchedEffect(active, player) {
        while (active && ready) {
            if (player.duration > 0) progress = (player.currentPosition.toFloat() / player.duration).coerceIn(0f, 1f)
            delay(500)
        }
    }
    if (failed) Notice("動画を再生できません。")
    else {
        AndroidView(factory = { context ->
            SurfaceView(context).apply {
                setSecure(true)
                holder.addCallback(object : SurfaceHolder.Callback {
                    override fun surfaceCreated(holder: SurfaceHolder) { player.setDisplay(holder) }
                    override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) = Unit
                    override fun surfaceDestroyed(holder: SurfaceHolder) {
                        runCatching { player.setDisplay(null) }
                    }
                })
            }
        }, modifier = Modifier.fillMaxWidth().heightIn(max = 320.dp).aspectRatio(ratio))
        if (ready) Slider(progress, { fraction ->
            progress = fraction
            player.seekTo((player.duration * fraction).toLong(), MediaPlayer.SEEK_CLOSEST_SYNC)
        })
    }
    Actions {
        TextButton({
            if (active) player.pause() else player.start()
            active = !active
        }, enabled = ready) { Text(if (active) "一時停止" else "再生") }
        TextButton(close) { Text("再生を終了") }
    }
}

@Composable
internal fun OriginalActions(client: MobileClient, record: Original, name: String, mime: String) {
    val vault = rememberVault(client)
    val app = LocalContext.current.applicationContext
    val owner = LocalLifecycleOwner.current
    val scope = rememberCoroutineScope()
    val online by client.online.collectAsStateWithLifecycle()
    val revision by mediaChanges.collectAsStateWithLifecycle()
    val scan by scanStatus.collectAsStateWithLifecycle()
    var cached by remember(record) { mutableStateOf(false) }
    var player by remember(record) { mutableStateOf<MediaReader?>(null) }
    var transfer by remember(record) { mutableStateOf<Job?>(null) }
    var note by remember(record) { mutableStateOf<String?>(null) }
    var refresh by remember(record) { mutableIntStateOf(0) }
    val action = rememberAction(record)
    val busy = transfer != null || action.busy
    LaunchedEffect(record, refresh, revision, online, scan == null) {
        cached = try { vault.open(record)?.use { true } == true }
        catch (cancelled: CancellationException) { throw cancelled }
        catch (_: Exception) { false }
    }
    DisposableEffect(owner) {
        val listener = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_STOP) transfer?.cancel()
        }
        owner.lifecycle.addObserver(listener)
        onDispose {
            owner.lifecycle.removeObserver(listener)
            transfer?.cancel()
            player?.close()
        }
    }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument(mime)) { uri ->
        if (uri != null) action.run {
            val input = vault.open(record)
            if (input == null) client.download(record.path, uri)
            else input.use {
                withContext(Dispatchers.IO) {
                    val output = app.contentResolver.openOutputStream(uri, "wt") ?: throw IOException()
                    output.use { destination ->
                        val buffer = ByteArray(64 * 1024)
                        while (true) {
                            currentCoroutineContext().ensureActive()
                            val read = input.read(buffer)
                            if (read < 0) break
                            destination.write(buffer, 0, read)
                        }
                    }
                }
            }
            action.message = "端末に書き出しました。"
        }
    }
    Actions {
        if (!cached && online) OutlinedButton({
            transfer = scope.launch {
                try {
                    val generation = withContext(Dispatchers.IO) { client.mediaGeneration() }
                    vault.fetch(record, generation, client.cachePolicy().maximum)
                    note = "アプリ内に保存しました。"
                } catch (cancelled: CancellationException) {
                    note = "取得を中止しました。"
                    throw cancelled
                } catch (failure: Exception) {
                    note = mediaFailure(failure)
                } finally {
                    transfer = null
                    refresh++
                }
            }
        }, enabled = !busy && scan == null) { Text("オフライン用に保存") }
        if (cached) {
            if (mime.startsWith("video/") && player == null) Button({
                action.run {
                    val input = vault.open(record) ?: throw IOException()
                    player = input
                }
            }, enabled = !busy) { Text("保存した動画を再生") }
            TextButton({ action.run {
                vault.discard(record)
                refresh++
                note = "アプリ内の保存分を消去しました。"
            } }, enabled = !busy && player == null && scan == null) { Text("保存分を消去") }
        }
        if (transfer != null) TextButton({ transfer?.cancel() }) { Text("中止") }
        TextButton({ picker.launch(name) }, enabled = (online || cached) && !busy) { Text("端末に書き出す") }
    }
    if (transfer != null) LinearProgressIndicator(Modifier.fillMaxWidth())
    ActionStatus(action)
    Notice(note)
    player?.let { SecureVideo(it) { player = null } }
}

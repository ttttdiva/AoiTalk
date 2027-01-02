package com.aoitalk.mobile.rig

import android.graphics.SurfaceTexture
import android.view.TextureView
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.currentStateAsState
import com.aoitalk.mobile.MobileClient
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.util.concurrent.atomic.AtomicBoolean

@Composable
fun RigCanvas(
    client: MobileClient, character: String, revision: String, modifier: Modifier = Modifier,
    state: String = "idle", expression: String = "neutral", view: String = "full",
    paused: Boolean = false, settings: JSONObject? = null, onLoad: (String) -> Unit = {},
    onCapabilities: (JSONObject) -> Unit = {}, playbackManifest: String? = null,
) {
    val context = LocalContext.current.applicationContext
    val lifecycle by LocalLifecycleOwner.current.lifecycle.currentStateAsState()
    val permission by client.permissionRevision.collectAsState()
    val load by rememberUpdatedState(onLoad)
    val capabilities by rememberUpdatedState(onCapabilities)
    if (!lifecycle.isAtLeast(Lifecycle.State.STARTED)) return
    key(client, character, revision, permission, playbackManifest) {
        var assets by remember { mutableStateOf<RigAssets?>(null) }
        LaunchedEffect(Unit) {
            load("loading")
            try {
                val data = withContext(Dispatchers.IO) { loadRig(context, client, character, revision, playbackManifest) }
                if (client.permissionRevision.value == permission) assets = data
            } catch (cancel: CancellationException) {
                throw cancel
            } catch (_: Exception) {
                load("failed")
            }
        }
        val data = assets
        if (data != null) {
            val controls = RigControls(character, state, expression, view, paused, settings?.toString())
            AndroidView(
                factory = { ctx ->
                    RigView(ctx, data, controls) { caps ->
                        if (client.permissionRevision.value == permission) {
                            if (caps != null) capabilities(caps)
                            load(if (caps != null) "ready" else "failed")
                        }
                    }
                },
                modifier = modifier, update = { it.controls = controls },
                onRelease = { it.release() },
            )
        }
    }
}

private class RigView(
    context: android.content.Context,
    private val model: RigAssets,
    @Volatile var controls: RigControls,
    private val result: (JSONObject?) -> Unit,
) : TextureView(context), TextureView.SurfaceTextureListener {
    private class Owner(val texture: SurfaceTexture) {
        val stopped = AtomicBoolean(false)
        var finished = false
        var detached = false

        @Synchronized fun detach(): Boolean {
            stopped.set(true)
            detached = true
            return finished
        }

        @Synchronized fun finish() {
            finished = true
            if (detached) texture.release()
        }
    }
    private var owner: Owner? = null
    @Volatile private var viewport = 1 to 1
    private var released = false

    init {
        isOpaque = false
        surfaceTextureListener = this
    }

    fun release() {
        released = true
        owner?.stopped?.set(true)
    }

    override fun onSurfaceTextureAvailable(texture: SurfaceTexture, width: Int, height: Int) {
        if (released) return
        val active = Owner(texture)
        owner = active
        viewport = width to height
        val resources = context.assets
        fun report(value: JSONObject?) {
            post { if (!released && owner === active && !active.stopped.get()) result(value) }
        }
        Thread({
            try {
                RigSurface().use { window ->
                    window.open(texture)
                    RigEngine().use { engine ->
                        val caps = engine.initialize(resources, model)
                        var previous: RigControls? = null
                        var size: Pair<Int, Int>? = null
                        var last = System.nanoTime()
                        while (!active.stopped.get()) {
                            val input = controls
                            val dimensions = viewport
                            if (input.paused && previous == input && size == dimensions) {
                                Thread.sleep(75)
                                continue
                            }
                            val now = System.nanoTime()
                            engine.draw(input, dimensions.first, dimensions.second, (now - last) * 1e-9)
                            if (active.stopped.get()) break
                            window.swap()
                            if (previous == null) report(caps)
                            last = now
                            previous = input
                            size = dimensions
                            val wait = 33L - (System.nanoTime() - now) / 1_000_000
                            if (wait > 0) Thread.sleep(wait)
                        }
                    }
                }
            } catch (_: Exception) {
                report(null)
            } catch (_: LinkageError) {
                report(null)
            } finally {
                active.finish()
            }
        }, "AoiTalk-Rig").start()
    }

    override fun onSurfaceTextureSizeChanged(texture: SurfaceTexture, width: Int, height: Int) {
        viewport = width to height
    }
    override fun onSurfaceTextureUpdated(texture: SurfaceTexture) = Unit
    override fun onSurfaceTextureDestroyed(texture: SurfaceTexture): Boolean {
        val old = owner ?: return true
        owner = null
        return old.detach()
    }
}

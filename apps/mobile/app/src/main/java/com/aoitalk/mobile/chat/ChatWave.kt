package com.aoitalk.mobile.chat

import android.content.Context
import android.content.res.AssetManager
import android.graphics.SurfaceTexture
import android.opengl.EGL14
import android.opengl.EGLConfig
import android.opengl.GLES20
import android.os.SystemClock
import android.view.Surface
import android.view.TextureView
import android.view.View
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.viewinterop.AndroidView
import org.json.JSONObject
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.Base64
import java.util.concurrent.ArrayBlockingQueue
import kotlin.math.PI
import kotlin.math.max
import kotlin.math.roundToInt
import kotlin.random.Random

/** Touch tracking is passive and happens after scroll, selection and action handlers. */
internal class WaveInput {
    val taps = ArrayBlockingQueue<Offset>(8)
    @Volatile var dark = false

    fun tap(point: Offset) {
        if (!taps.offer(point)) {
            taps.poll()
            taps.offer(point)
        }
    }
}

internal fun Modifier.observeWaves(input: WaveInput?): Modifier =
    if (input == null) this else pointerInput(input) {
        awaitPointerEventScope {
            var point: Offset? = null
            var start = 0L
            while (true) {
                val touch = awaitPointerEvent(PointerEventPass.Final).changes.singleOrNull()
                if (touch == null || touch.isConsumed) {
                    point = null
                    continue
                }
                if (!touch.previousPressed && touch.pressed) {
                    point = touch.position
                    start = touch.uptimeMillis
                }
                val first = point ?: continue
                val end = touch.position
                if ((end - first).getDistance() > density * 8f || touch.uptimeMillis - start > 460) point = null
                if (!touch.pressed) {
                    if (point != null && end.x in 0f..size.width.toFloat() && end.y in 0f..size.height.toFloat()) {
                        input.tap(end / density)
                    }
                    point = null
                }
            }
        }
    }

@Composable
internal fun WaveBackground(input: WaveInput, modifier: Modifier) {
    val dark = MaterialTheme.colorScheme.background.luminance() < 0.5f
    val host = remember(input) { { context: Context -> WaveTexture(context, input) } }
    AndroidView(factory = host, modifier = modifier, update = { input.dark = dark })
}

private class WaveTexture(context: Context, private val input: WaveInput) : TextureView(context),
    TextureView.SurfaceTextureListener {
    private var drawing: WaveLoop? = null

    init {
        isOpaque = false
        importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO_HIDE_DESCENDANTS
        isFocusable = false
        isClickable = false
        surfaceTextureListener = this
    }

    override fun onSurfaceTextureAvailable(texture: SurfaceTexture, width: Int, height: Int) {
        drawing?.stopDrawing()
        input.taps.clear()
        drawing = WaveLoop(context.applicationContext.assets, Surface(texture), input).also {
            it.resize(texture, width, height, resources.displayMetrics.density)
            it.start()
        }
    }

    override fun onSurfaceTextureSizeChanged(texture: SurfaceTexture, width: Int, height: Int) {
        drawing?.resize(texture, width, height, resources.displayMetrics.density)
    }

    override fun onSurfaceTextureDestroyed(texture: SurfaceTexture): Boolean {
        drawing?.stopDrawing()
        drawing = null
        return true
    }

    override fun onSurfaceTextureUpdated(texture: SurfaceTexture) = Unit
}

/** TextureView keeps the original shader below the normal Compose transcript and avatar. */
private class WaveLoop(
    private val assets: AssetManager,
    private val surface: Surface,
    private val input: WaveInput,
) : java.lang.Thread("AoiTalk-chat-wave") {
    private data class Viewport(val width: Float, val height: Float, val pixelsX: Int, val pixelsY: Int)
    @Volatile private var viewport = Viewport(1f, 1f, 1, 1)
    @Volatile private var finished = false

    fun resize(texture: SurfaceTexture, width: Int, height: Int, density: Float) {
        val scale = minOf(1f, 1440f / width.coerceAtLeast(1), 2400f / height.coerceAtLeast(1))
        val x = (width * scale).roundToInt().coerceAtLeast(1)
        val y = (height * scale).roundToInt().coerceAtLeast(1)
        texture.setDefaultBufferSize(x, y)
        viewport = Viewport(width / density, height / density, x, y)
    }

    fun stopDrawing() {
        finished = true
        interrupt()
    }

    override fun run() {
        val egl = EGL14.eglGetDisplay(EGL14.EGL_DEFAULT_DISPLAY)
        var window = EGL14.EGL_NO_SURFACE
        var context = EGL14.EGL_NO_CONTEXT
        var initialized = false
        try {
            val version = IntArray(2)
            if (finished || egl == EGL14.EGL_NO_DISPLAY || !EGL14.eglInitialize(egl, version, 0, version, 1)) return
            initialized = true
            val configs = arrayOfNulls<EGLConfig>(1)
            val attributes = intArrayOf(
                EGL14.EGL_RENDERABLE_TYPE, EGL14.EGL_OPENGL_ES2_BIT,
                EGL14.EGL_SURFACE_TYPE, EGL14.EGL_WINDOW_BIT,
                EGL14.EGL_RED_SIZE, 8, EGL14.EGL_GREEN_SIZE, 8,
                EGL14.EGL_BLUE_SIZE, 8, EGL14.EGL_ALPHA_SIZE, 8, EGL14.EGL_NONE,
            )
            if (!EGL14.eglChooseConfig(egl, attributes, 0, configs, 0, 1, IntArray(1), 0)) return
            val config = configs[0] ?: return
            context = EGL14.eglCreateContext(egl, config, EGL14.EGL_NO_CONTEXT,
                intArrayOf(EGL14.EGL_CONTEXT_CLIENT_VERSION, 2, EGL14.EGL_NONE), 0)
            if (context == EGL14.EGL_NO_CONTEXT || finished) return
            window = EGL14.eglCreateWindowSurface(egl, config, surface, intArrayOf(EGL14.EGL_NONE), 0)
            if (window == EGL14.EGL_NO_SURFACE || !EGL14.eglMakeCurrent(egl, window, window, context)) return
            val source = assets.open("chat/wave.json").bufferedReader().use { JSONObject(it.readText()) }
            val renderer = WaveRenderer(source)
            val started = SystemClock.uptimeMillis()
            while (!finished && surface.isValid) {
                val at = SystemClock.uptimeMillis()
                val size = viewport
                renderer.draw(input, (at - started) / 1000.0, size.width, size.height, size.pixelsX, size.pixelsY)
                if (!EGL14.eglSwapBuffers(egl, window)) break
                sleep(max(1L, at + 34 - SystemClock.uptimeMillis()))
            }
        } catch (_: InterruptedException) {
            // Detached, paused, or motion switched off.
        } catch (_: Exception) {
            // A decorative effect must never prevent reading a conversation.
        } finally {
            if (initialized) {
                EGL14.eglMakeCurrent(egl, EGL14.EGL_NO_SURFACE, EGL14.EGL_NO_SURFACE, EGL14.EGL_NO_CONTEXT)
                if (window != EGL14.EGL_NO_SURFACE) EGL14.eglDestroySurface(egl, window)
                if (context != EGL14.EGL_NO_CONTEXT) EGL14.eglDestroyContext(egl, context)
                EGL14.eglTerminate(egl)
                EGL14.eglReleaseThread()
            }
            surface.release()
        }
    }
}

internal class WaveTiming(source: JSONObject) {
    private val rates = source.getJSONArray("frequencies").let { items ->
        DoubleArray(items.length()) { items.getDouble(it) }
    }
    private val periods = DoubleArray(rates.size) { 2 * PI }
    private val scale = source.getDouble("timeScale")

    init {
        require(rates.size == 8)
        val slots = source.getJSONArray("driftSlots")
        val drift = source.getJSONArray("driftRates")
        repeat(slots.length()) { i ->
            val index = slots.getInt(i)
            rates[index] = drift.getDouble(i)
            periods[index] = source.getDouble("period")
        }
    }

    fun fill(seconds: Double, data: FloatArray) {
        val time = if (seconds.isFinite() && seconds > 0) seconds * scale else 0.0
        for (i in rates.indices) data[i] = ((time * rates[i]) % periods[i]).toFloat()
    }
}

private class WaveRenderer(source: JSONObject) {
    private val program = GLES20.glCreateProgram()
    private val atlas = IntArray(2)
    private val positions = ByteBuffer.allocateDirect(32).order(ByteOrder.nativeOrder()).asFloatBuffer()
        .apply { put(floatArrayOf(-1f, -1f, 1f, -1f, -1f, 1f, 1f, 1f)); rewind() }
    private val timing = WaveTiming(source)
    private val contours = Base64.getDecoder().decode(source.getString("contours"))
    private val width = source.getInt("contourWidth")
    private val shapes = contours.size / width
    private val capacity = source.getInt("count")
    private val pixels = ByteBuffer.allocateDirect(width * capacity)
    private val lifetime = source.getDouble("lifetime")
    private val seed = source.getDouble("seed").toFloat()
    private val phases = FloatArray(8)
    private val waves = FloatArray(capacity * 4)
    private data class Contact(val position: Offset, val start: Double, val shape: Int)
    private val contacts = ArrayDeque<Contact>(capacity)

    private fun shader(kind: Int, text: String) {
        val id = GLES20.glCreateShader(kind)
        GLES20.glShaderSource(id, text)
        GLES20.glCompileShader(id)
        val result = IntArray(1)
        GLES20.glGetShaderiv(id, GLES20.GL_COMPILE_STATUS, result, 0)
        check(result[0] != 0)
        GLES20.glAttachShader(program, id)
        GLES20.glDeleteShader(id)
    }

    private fun texture(unit: Int, x: Int, y: Int, linear: Boolean, pixels: ByteBuffer?) {
        GLES20.glActiveTexture(GLES20.GL_TEXTURE0 + unit)
        GLES20.glBindTexture(GLES20.GL_TEXTURE_2D, atlas[unit])
        val filter = if (linear) GLES20.GL_LINEAR else GLES20.GL_NEAREST
        GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_MIN_FILTER, filter)
        GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_MAG_FILTER, filter)
        GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_WRAP_S,
            if (linear) GLES20.GL_REPEAT else GLES20.GL_CLAMP_TO_EDGE)
        GLES20.glTexParameteri(GLES20.GL_TEXTURE_2D, GLES20.GL_TEXTURE_WRAP_T, GLES20.GL_CLAMP_TO_EDGE)
        GLES20.glTexImage2D(GLES20.GL_TEXTURE_2D, 0, GLES20.GL_LUMINANCE, x, y, 0,
            GLES20.GL_LUMINANCE, GLES20.GL_UNSIGNED_BYTE, pixels)
    }

    private fun uniform(name: String) = GLES20.glGetUniformLocation(program, name).also { check(it >= 0) }

    init {
        require(source.getInt("version") == 1 && capacity == 8 && shapes > 0)
        shader(GLES20.GL_VERTEX_SHADER, source.getString("vertex"))
        shader(GLES20.GL_FRAGMENT_SHADER, source.getString("fragment"))
        GLES20.glLinkProgram(program)
        val result = IntArray(1)
        GLES20.glGetProgramiv(program, GLES20.GL_LINK_STATUS, result, 0)
        check(result[0] != 0)
        GLES20.glUseProgram(program)
        val position = GLES20.glGetAttribLocation(program, "a_position")
        GLES20.glEnableVertexAttribArray(position)
        GLES20.glVertexAttribPointer(position, 2, GLES20.GL_FLOAT, false, 0, positions)
        GLES20.glPixelStorei(GLES20.GL_UNPACK_ALIGNMENT, 1)
        GLES20.glGenTextures(2, atlas, 0)
        val glyphs = Base64.getDecoder().decode(source.getString("atlas"))
        val x = source.getInt("width")
        val y = source.getInt("height")
        require(glyphs.size == x * y)
        texture(0, x, y, false, ByteBuffer.allocateDirect(glyphs.size).apply { put(glyphs); rewind() })
        texture(1, width, capacity, true, null)
        GLES20.glUniform1i(uniform("u_glyphAtlas"), 0)
        GLES20.glUniform1i(uniform("u_rippleContours"), 1)
        GLES20.glClearColor(0f, 0f, 0f, 0f)
        check(GLES20.glGetError() == GLES20.GL_NO_ERROR)
    }

    private val resolution = uniform("u_resolution")
    private val output = uniform("u_drawResolution")
    private val config = uniform("u_config")
    private val motion = uniform("u_motionPhases[0]")
    private val ripples = uniform("u_ripples[0]")

    fun draw(input: WaveInput, time: Double, x: Float, y: Float, bufferX: Int, bufferY: Int) {
        var changed = false
        while (contacts.isNotEmpty() && time - contacts.first().start > lifetime) {
            contacts.removeFirst()
            changed = true
        }
        while (true) {
            val tap = input.taps.poll() ?: break
            if (contacts.size == capacity) contacts.removeFirst()
            contacts.addLast(Contact(tap, time, Random.nextInt(shapes)))
            changed = true
        }
        timing.fill(time, phases)
        if (changed) { pixels.clear(); waves.fill(0f) }
        for (i in contacts.indices) {
            val event = contacts[i]
            if (changed) pixels.put(contours, event.shape * width, width)
            waves[i * 4] = event.position.x
            waves[i * 4 + 1] = event.position.y
            waves[i * 4 + 2] = (time - event.start).toFloat()
            waves[i * 4 + 3] = (event.shape + 0.5f) / shapes
        }
        if (changed && contacts.isNotEmpty()) {
            pixels.rewind()
            GLES20.glTexSubImage2D(GLES20.GL_TEXTURE_2D, 0, 0, 0, width, contacts.size,
                GLES20.GL_LUMINANCE, GLES20.GL_UNSIGNED_BYTE, pixels)
        }
        GLES20.glViewport(0, 0, bufferX, bufferY)
        GLES20.glClear(GLES20.GL_COLOR_BUFFER_BIT)
        GLES20.glUniform2f(resolution, x, y)
        GLES20.glUniform2f(output, bufferX.toFloat(), bufferY.toFloat())
        GLES20.glUniform4f(config, if (input.dark) 1f else 0f, seed, contacts.size.toFloat(), 0f)
        GLES20.glUniform4fv(motion, 2, phases, 0)
        GLES20.glUniform4fv(ripples, capacity, waves, 0)
        GLES20.glDrawArrays(GLES20.GL_TRIANGLE_STRIP, 0, 4)
    }
}

package com.aoitalk.mobile.rig

import android.content.res.AssetManager
import android.graphics.SurfaceTexture
import android.opengl.EGL14 as EGL
import android.opengl.GLES30
import com.dokar.quickjs.QuickJs
import com.dokar.quickjs.binding.function
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import java.util.Base64

/** The EGL context and QuickJS VM are created, driven and disposed on the same thread. */
internal class RigSurface : AutoCloseable {
    private val display = EGL.eglGetDisplay(EGL.EGL_DEFAULT_DISPLAY)
    private var context = EGL.EGL_NO_CONTEXT
    private var surface = EGL.EGL_NO_SURFACE
    private var initialized = false

    fun open(target: SurfaceTexture?, size: Int = 64) {
        check(display != EGL.EGL_NO_DISPLAY && EGL.eglInitialize(display, IntArray(2), 0, IntArray(2), 0))
        initialized = true
        val config = arrayOfNulls<android.opengl.EGLConfig>(1)
        val format = intArrayOf(
            EGL.EGL_RENDERABLE_TYPE, 0x0040, EGL.EGL_SURFACE_TYPE,
            if (target == null) EGL.EGL_PBUFFER_BIT else EGL.EGL_WINDOW_BIT,
            EGL.EGL_RED_SIZE, 8, EGL.EGL_GREEN_SIZE, 8, EGL.EGL_BLUE_SIZE, 8, EGL.EGL_ALPHA_SIZE, 8,
            EGL.EGL_STENCIL_SIZE, 8, EGL.EGL_NONE,
        )
        val count = IntArray(1)
        check(EGL.eglChooseConfig(display, format, 0, config, 0, 1, count, 0) && count[0] == 1)
        context = EGL.eglCreateContext(display, config[0], EGL.EGL_NO_CONTEXT,
            intArrayOf(EGL.EGL_CONTEXT_CLIENT_VERSION, 3, EGL.EGL_NONE), 0)
        check(context != EGL.EGL_NO_CONTEXT)
        surface = if (target == null) EGL.eglCreatePbufferSurface(display, config[0],
            intArrayOf(EGL.EGL_WIDTH, size, EGL.EGL_HEIGHT, size, EGL.EGL_NONE), 0)
        else EGL.eglCreateWindowSurface(display, config[0], target, intArrayOf(EGL.EGL_NONE), 0)
        check(surface != EGL.EGL_NO_SURFACE && EGL.eglMakeCurrent(display, surface, surface, context))
    }

    fun swap() { check(EGL.eglSwapBuffers(display, surface)) }

    override fun close() {
        if (!initialized) return
        EGL.eglMakeCurrent(display, EGL.EGL_NO_SURFACE, EGL.EGL_NO_SURFACE, EGL.EGL_NO_CONTEXT)
        if (surface != EGL.EGL_NO_SURFACE) EGL.eglDestroySurface(display, surface)
        if (context != EGL.EGL_NO_CONTEXT) EGL.eglDestroyContext(display, context)
        EGL.eglReleaseThread()
        EGL.eglTerminate(display)
    }
}

internal data class RigControls(
    val character: String, val state: String = "idle", val expression: String = "neutral",
    val view: String = "full", val paused: Boolean = false, val settings: String? = null,
)

internal class RigEngine : AutoCloseable {
    private val js = QuickJs.create(Dispatchers.Unconfined)
    private var frame = ""
    private var loaded = false

    fun initialize(source: AssetManager, assets: RigAssets): JSONObject = runBlocking {
        val api = AndroidGl(assets.textures)
        js.memoryLimit = 128L * 1024 * 1024
        js.maxStackSize = 512L * 1024
        js.function("rigGL") { arguments -> api.invoke(arguments) }
        js.function("rigDecode") { arguments -> Base64.getDecoder().decode(arguments.single() as String) }
        js.function("rigInput") { assets.input }
        js.function("rigFrame") { frame }
        fun bundled(name: String) = source.open(name).bufferedReader().use { it.readText() }
        val order = JSONArray(bundled("rig-modules.json"))
        for (i in 0 until order.length()) {
            val name = order.getString(i)
            // Keep ES-module identity in this VM. Compiling imports to standalone bytecode
            // loses the linked dependency objects in QuickJS 1.0.3's JNI loader.
            js.evaluate<Any?>(bundled("rig/$name"), name, asModule = true)
        }
        // Executable code comes exclusively from immutable, signed application assets.
        js.evaluate<Any?>(bundled("rig-host.js"), "rig-host.js", asModule = true)
        loaded = true
        JSONObject(js.evaluate<String>("globalThis.rigCaps"))
    }

    fun draw(controls: RigControls, width: Int, height: Int, dt: Double) {
        frame = JSONObject().put("width", width).put("height", height).put("dt", dt.coerceIn(0.0, .1))
            .put("state", controls.state).put("expression", controls.expression).put("view", controls.view)
            .put("paused", controls.paused).put("settings", controls.settings)
            .put("audio", RigAudio.sample(controls.character)).toString()
        runBlocking { js.evaluate<Any?>("globalThis.rigStep()") }
        check(GLES30.glGetError() == GLES30.GL_NO_ERROR)
    }

    override fun close() {
        try {
            if (loaded) runBlocking { js.evaluate<Any?>("globalThis.rigDispose()") }
        } finally {
            js.close()
        }
    }
}

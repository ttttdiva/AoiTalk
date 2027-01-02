package com.aoitalk.mobile.tts

import android.annotation.SuppressLint
import android.content.Context
import android.util.Base64
import android.util.Log
import android.webkit.ConsoleMessage
import android.webkit.JavascriptInterface
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.webkit.WebViewAssetLoader
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import org.json.JSONObject
import java.io.ByteArrayInputStream
import java.io.IOException
import java.util.Locale
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicInteger

internal data class ChibiEngineReady(
    val version: String,
    val nativeRelaxed: Boolean,
    val relaxed: Boolean,
    val build: String, // "relaxed" | "simd"
    val sampleRate: Int,
    val warmupMs: Double,
    val voices: List<String> = emptyList(),
)

internal data class ChibiSynthResult(
    val pcm16: ByteArray,
    val sampleRate: Int,
    val numSamples: Int,
    val elapsedMs: Double,
    val audioSec: Double,
    val rtfx: Double,
    val build: String,
)

/**
 * Headless Android WebView + WebViewAssetLoader offline WASM engine for chibi-runtime@0.6.0.
 * Serves minimal chibi-tts assets from APK assets/chibi-tts/ and model files from app-private
 * persistent storage via virtual HTTPS origin (https://appassets.androidplatform.net/).
 * Blocks all external network requests so execution is strictly local & offline-safe.
 */
internal class ChibiWebViewEngine(
    private val context: Context,
    private val repository: ChibiModelRepository,
) {
    companion object {
        private const val TAG = "AoiChibiTts"
        private const val VIRTUAL_DOMAIN = "appassets.androidplatform.net"
        private const val HOST_URL = "https://$VIRTUAL_DOMAIN/assets/index.html"
        private const val MODELS_BASE_URL = "https://$VIRTUAL_DOMAIN/models/"
    }

    private val lifecycleMutex = Mutex()
    private val synthMutex = Mutex()
    private val reqCounter = AtomicInteger(1)

    @Volatile private var webView: WebView? = null
    @Volatile private var hostLoaded: CompletableDeferred<Boolean>? = null
    @Volatile private var pendingInit: CompletableDeferred<ChibiEngineReady>? = null
    @Volatile private var initializedReady: ChibiEngineReady? = null
    @Volatile private var initializedForceSimd: Boolean? = null
    @Volatile private var initializedTtsFilename: String? = null
    @Volatile private var nativeRelaxedDetected: Boolean? = null

    private val pendingSpeaks = ConcurrentHashMap<String, CompletableDeferred<ChibiSynthResult?>>()

    private val assetLoader: WebViewAssetLoader = WebViewAssetLoader.Builder()
        .setDomain(VIRTUAL_DOMAIN)
        .addPathHandler("/assets/", ChibiApkAssetsHandler(context))
        .addPathHandler("/models/", ChibiModelPathHandler(repository))
        .build()

    fun nativeRelaxed(): Boolean? = nativeRelaxedDetected
    fun activeReady(): ChibiEngineReady? = initializedReady

    suspend fun ensureReady(forceSimd: Boolean): ChibiEngineReady = lifecycleMutex.withLock {
        val targetTtsFilename = repository.activeTtsFilename()
        val current = initializedReady
        if (
            current != null &&
            initializedForceSimd == forceSimd &&
            initializedTtsFilename == targetTtsFilename &&
            webView != null
        ) {
            return@withLock current
        }

        ensureHostLoadedLocked()

        val deferred = CompletableDeferred<ChibiEngineReady>()
        pendingInit = deferred
        val optionsJson = JSONObject()
            .put("baseUrl", MODELS_BASE_URL)
            .put("forceSimd", forceSimd)
            .put("verifySha256", false)
            .put("ttsFilename", targetTtsFilename)
            .toString()

        val js = """
            (function() {
              try {
                window.AoiChibiTts.init($optionsJson).catch(function(err) {
                  window.AndroidChibiBridge.onEvent(JSON.stringify({
                    type: 'init_error',
                    message: String(err && err.message ? err.message : err)
                  }));
                });
              } catch (err) {
                window.AndroidChibiBridge.onEvent(JSON.stringify({
                  type: 'init_error',
                  message: String(err && err.message ? err.message : err)
                }));
              }
            })();
        """.trimIndent()

        evalJs(js)

        val ready = try {
            withTimeout(45_000L) { deferred.await() }
        } finally {
            if (pendingInit === deferred) pendingInit = null
        }

        initializedReady = ready
        initializedForceSimd = forceSimd
        initializedTtsFilename = targetTtsFilename
        nativeRelaxedDetected = ready.nativeRelaxed
        Log.i(
            TAG,
            String.format(
                Locale.US,
                "init ready: version=%s build=%s nativeRelaxed=%b forceSimd=%b ttsFile=%s voices=%s sampleRate=%d warmupMs=%.1f wasmMemApproxMB=%.1f",
                ready.version,
                ready.build,
                ready.nativeRelaxed,
                forceSimd,
                targetTtsFilename,
                ready.voices.joinToString(","),
                ready.sampleRate,
                ready.warmupMs,
                CHIBI_WASM_MEMORY_APPROX_MB,
            ),
        )
        ready
    }

    suspend fun synthesize(
        text: String,
        voice: ChibiVoice,
        speed: Float,
        forceSimd: Boolean,
    ): ChibiSynthResult? = synthMutex.withLock {
        val ready = ensureReady(forceSimd)
        val reqId = "req_${reqCounter.getAndIncrement()}"
        val deferred = CompletableDeferred<ChibiSynthResult?>()
        pendingSpeaks[reqId] = deferred

        val textArg = JSONObject.quote(text)
        val voiceArg = JSONObject.quote(voice.id)
        val speedArg = String.format(Locale.US, "%.2f", clampSpeed(speed))
        val reqIdArg = JSONObject.quote(reqId)

        val js = """
            (function() {
              try {
                window.AoiChibiTts.speak($reqIdArg, $textArg, $voiceArg, $speedArg).catch(function(err) {
                  window.AndroidChibiBridge.onEvent(JSON.stringify({
                    type: 'speak_error',
                    requestId: $reqIdArg,
                    message: String(err && err.message ? err.message : err)
                  }));
                });
              } catch (err) {
                window.AndroidChibiBridge.onEvent(JSON.stringify({
                  type: 'speak_error',
                  requestId: $reqIdArg,
                  message: String(err && err.message ? err.message : err)
                }));
              }
            })();
        """.trimIndent()

        evalJs(js)

        val result = try {
            withTimeout(60_000L) { deferred.await() }
        } finally {
            pendingSpeaks.remove(reqId)
        }

        if (result != null) {
            Log.i(
                TAG,
                String.format(
                    Locale.US,
                    "synth ok: build=%s voice=%s speed=%.2f chars=%d elapsedMs=%.1f audioSec=%.2f rtfx=%.1f samples=%d wasmMemApproxMB=%.1f",
                    ready.build,
                    voice.id,
                    clampSpeed(speed),
                    text.length,
                    result.elapsedMs,
                    result.audioSec,
                    result.rtfx,
                    result.numSamples,
                    CHIBI_WASM_MEMORY_APPROX_MB,
                ),
            )
        }
        result
    }

    suspend fun stopAndResetWorker() {
        val wv = webView
        for ((_, waiter) in pendingSpeaks) {
            waiter.complete(null)
        }
        pendingSpeaks.clear()
        // Calling stop() on host terminates an in-flight Worker immediately; force re-init next time.
        initializedReady = null
        initializedForceSimd = null
        initializedTtsFilename = null
        if (wv != null) {
            evalJs("try { window.AoiChibiTts && window.AoiChibiTts.stop(); } catch (_) {}")
        }
    }

    suspend fun release() = lifecycleMutex.withLock {
        for ((_, waiter) in pendingSpeaks) {
            waiter.complete(null)
        }
        pendingSpeaks.clear()
        pendingInit?.cancel()
        pendingInit = null
        initializedReady = null
        initializedForceSimd = null
        initializedTtsFilename = null
        hostLoaded = null
        val old = webView
        webView = null
        if (old != null) {
            withContext(Dispatchers.Main) {
                runCatching {
                    old.removeJavascriptInterface("AndroidChibiBridge")
                    old.stopLoading()
                    old.destroy()
                }
            }
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    private suspend fun ensureHostLoadedLocked() {
        val existing = hostLoaded
        if (webView != null && existing != null && existing.isCompleted) {
            return
        }
        val loaded = CompletableDeferred<Boolean>()
        hostLoaded = loaded

        withContext(Dispatchers.Main) {
            val wv = WebView(context.applicationContext)
            val settings = wv.settings
            settings.javaScriptEnabled = true
            settings.allowFileAccess = false
            settings.allowContentAccess = false
            settings.domStorageEnabled = false
            settings.cacheMode = WebSettings.LOAD_NO_CACHE
            settings.mediaPlaybackRequiresUserGesture = true

            wv.addJavascriptInterface(Bridge(), "AndroidChibiBridge")
            wv.webChromeClient = object : WebChromeClient() {
                override fun onConsoleMessage(consoleMessage: ConsoleMessage): Boolean {
                    if (consoleMessage.messageLevel() == ConsoleMessage.MessageLevel.ERROR) {
                        Log.w(TAG, "WebView console error: ${consoleMessage.message()}")
                    }
                    return true
                }
            }
            wv.webViewClient = object : WebViewClient() {
                override fun shouldInterceptRequest(
                    view: WebView,
                    request: WebResourceRequest,
                ): WebResourceResponse {
                    val uri = request.url
                    if (uri.scheme == "https" && uri.host == VIRTUAL_DOMAIN) {
                        assetLoader.shouldInterceptRequest(uri)?.let { return it }
                    }
                    // Strictly block any external network access from headless TTS WebView.
                    return WebResourceResponse(
                        "text/plain",
                        "utf-8",
                        403,
                        "Forbidden",
                        emptyMap(),
                        ByteArrayInputStream(ByteArray(0)),
                    )
                }
            }
            webView = wv
            wv.loadUrl(HOST_URL)
        }

        withTimeout(15_000L) { loaded.await() }
    }

    private suspend fun evalJs(script: String) {
        val wv = webView ?: throw IOException("chibi-tts WebView が初期化されていません。")
        withContext(Dispatchers.Main) {
            wv.evaluateJavascript(script, null)
        }
    }

    private inner class Bridge {
        @JavascriptInterface
        fun onEvent(eventJson: String) {
            val json = runCatching { JSONObject(eventJson) }.getOrNull() ?: return
            when (json.optString("type")) {
                "host_loaded" -> {
                    nativeRelaxedDetected = json.optBoolean("nativeRelaxed", false)
                    hostLoaded?.complete(true)
                }
                "ready" -> {
                    val voicesArr = json.optJSONArray("voices")
                    val voices = if (voicesArr != null) {
                        (0 until voicesArr.length()).mapNotNull { idx ->
                            voicesArr.optString(idx, "").trim().takeIf { it.isNotEmpty() }
                        }
                    } else {
                        emptyList()
                    }
                    val ready = ChibiEngineReady(
                        version = json.optString("version", CHIBI_RUNTIME_VERSION),
                        nativeRelaxed = json.optBoolean("nativeRelaxed", false),
                        relaxed = json.optBoolean("relaxed", false),
                        build = json.optString("build", if (json.optBoolean("relaxed", false)) "relaxed" else "simd"),
                        sampleRate = json.optInt("sampleRate", CHIBI_SAMPLE_RATE),
                        warmupMs = json.optDouble("warmupMs", 0.0),
                        voices = voices,
                    )
                    pendingInit?.complete(ready)
                }
                "init_error" -> {
                    val msg = json.optString("message", "chibi-tts の初期化に失敗しました。")
                    pendingInit?.completeExceptionally(IOException(msg))
                }
                "audio" -> {
                    val reqId = json.optString("requestId", "")
                    val waiter = pendingSpeaks.remove(reqId) ?: return
                    try {
                        val b64 = json.optString("pcm16Base64", "")
                        val pcm = Base64.decode(b64, Base64.DEFAULT)
                        val build = initializedReady?.build ?: "unknown"
                        waiter.complete(
                            ChibiSynthResult(
                                pcm16 = pcm,
                                sampleRate = json.optInt("sampleRate", CHIBI_SAMPLE_RATE),
                                numSamples = json.optInt("numSamples", pcm.size / 2),
                                elapsedMs = json.optDouble("elapsedMs", 0.0),
                                audioSec = json.optDouble("audioSec", 0.0),
                                rtfx = json.optDouble("rtfx", 0.0),
                                build = build,
                            )
                        )
                    } catch (e: Exception) {
                        waiter.completeExceptionally(e)
                    }
                }
                "cancelled" -> {
                    val reqId = json.optString("requestId", "")
                    pendingSpeaks.remove(reqId)?.complete(null)
                }
                "speak_error" -> {
                    val reqId = json.optString("requestId", "")
                    val msg = json.optString("message", "音声合成に失敗しました。")
                    pendingSpeaks.remove(reqId)?.completeExceptionally(IOException(msg))
                }
                "error" -> {
                    val msg = json.optString("message", "chibi-tts Worker エラー")
                    val ex = IOException(msg)
                    pendingInit?.completeExceptionally(ex)
                    for ((_, waiter) in pendingSpeaks) {
                        waiter.completeExceptionally(ex)
                    }
                    pendingSpeaks.clear()
                    initializedReady = null
                    initializedForceSimd = null
                    initializedTtsFilename = null
                }
                "stopped" -> {
                    for ((_, waiter) in pendingSpeaks) {
                        waiter.complete(null)
                    }
                    pendingSpeaks.clear()
                }
            }
        }
    }

    private class ChibiApkAssetsHandler(private val context: Context) : WebViewAssetLoader.PathHandler {
        override fun handle(path: String): WebResourceResponse? {
            val clean = path.trimStart('/')
            if (clean.isEmpty() || clean.contains("..")) return null
            return try {
                val stream = context.assets.open("chibi-tts/$clean")
                val (mime, encoding) = when {
                    clean.endsWith(".html") -> "text/html" to "utf-8"
                    clean.endsWith(".js") || clean.endsWith(".mjs") -> "application/javascript" to "utf-8"
                    clean.endsWith(".wasm") -> "application/wasm" to null
                    clean.endsWith(".css") -> "text/css" to "utf-8"
                    else -> "application/octet-stream" to null
                }
                WebResourceResponse(mime, encoding, stream)
            } catch (_: IOException) {
                null
            }
        }
    }

    private class ChibiModelPathHandler(
        private val repository: ChibiModelRepository,
    ) : WebViewAssetLoader.PathHandler {
        override fun handle(path: String): WebResourceResponse? {
            val filename = path.trimStart('/')
            val stream = repository.openModelStream(filename) ?: return null
            return WebResourceResponse("application/octet-stream", null, stream)
        }
    }
}

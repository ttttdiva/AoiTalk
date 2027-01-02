package com.aoitalk.mobile.chat

import android.annotation.SuppressLint
import android.view.ViewGroup
import android.webkit.JavascriptInterface
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.*
import androidx.compose.ui.viewinterop.AndroidView
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.rig.RigAudio
import com.aoitalk.mobile.segment
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import org.json.JSONException
import org.json.JSONObject
import java.io.IOException

private const val LIFE_ORIGIN = "https://appassets.androidplatform.net/life/"
internal const val AUDIO_KEY = "companion.preview.hime"

/** One answer of hers. `mood` and `strength` come with touches; the other gestures imply their own. */
internal data class Cue(
    val text: String = "", val gesture: String = "", val look: Float = 0f, val up: Float = 0f,
    val bloom: Boolean = false, val mood: String = "", val strength: Double = .6,
    /** The words came from the character engine, and so does the face. */
    val felt: Boolean = false,
    /** True while voice playback owns the lifetime of this caption. */
    val voiced: Boolean = false,
    /** True when late-arriving voice re-anchors the caption without repeating the gesture. */
    val captionOnly: Boolean = false,
) {
    val interruptsActivity get() = gesture !in setOf("", "none", "hello", "nod", "head", "look")

    /** The same answer in the words of the room page. */
    fun page(attending: Boolean, watching: Boolean): JSONObject {
        val move = when (gesture) {
            "hello" -> "wave"
            "invite" -> "highfive"
            "clap" -> "touch"
            "pet", "nod", "point" -> gesture
            else -> "none"
        }
        val feeling = mood.ifEmpty {
            when (gesture) {
                "hello", "happy", "invite", "clap" -> "happy"
                "sad" -> "sad"
                else -> "neutral"
            }
        }
        return JSONObject().put("text", text).put("mood", feeling).put("gesture", move)
            .put("strength", if (gesture == "clap") 1.0 else strength)
            .put("inviting", gesture == "invite").put("bloom", bloom).put("felt", felt).put("voiced", voiced)
            .put("attending", attending || interruptsActivity).put("watching", watching).apply {
                if (captionOnly) put("captionOnly", true)
                if (look != 0f || up != 0f) put("look", JSONObject().put("x", look.toDouble()).put("y", up.toDouble()))
            }
    }
}

/** What the room page reports. */
internal sealed interface LifeEvent {
    data class Touch(val record: JSONObject, val reply: Cue) : LifeEvent
    data class Use(val item: String) : LifeEvent
    data class Doing(val label: String) : LifeEvent
    data object Ready : LifeEvent
    data object Failed : LifeEvent
}

internal fun lifeEvent(message: String): LifeEvent? = try {
    val data = JSONObject(message)
    when (data.optString("type")) {
        "ready" -> LifeEvent.Ready
        "failed" -> LifeEvent.Failed
        "doing" -> LifeEvent.Doing(data.optString("label"))
        "use" -> LifeEvent.Use(data.optString("item"))
        "touch" -> {
            val reply = data.getJSONObject("reply")
            val mood = reply.optString("mood")
            val gesture = when (val name = reply.optString("gesture")) {
                "highfive" -> "invite"
                "touch" -> "clap"
                "pet", "nod" -> name
                else -> "touched"
            }
            LifeEvent.Touch(
                JSONObject().put("part", data.getString("part")).put("reaction", data.getString("reaction")),
                Cue(reply.optString("text"), gesture, mood = mood, strength = reply.optDouble("strength", .6)),
            )
        }
        else -> null
    }
} catch (_: JSONException) { null }

/** Sends touches to the character engine, one at a time and in order. Nothing is kept on this device. */
@Composable
internal fun rememberTouchRecorder(client: MobileClient, session: String?, character: String?): (JSONObject) -> Unit {
    val touches = remember { Channel<JSONObject>(64) }
    LaunchedEffect(session, character, client) {
        if (session == null || character == null) return@LaunchedEffect
        for (body in touches) {
            try {
                client.send("POST", threadPath(session) + "/character-engine/" + segment(character) + "/touch", body)
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) { /* Not enabled or offline: nothing is remembered. */ }
        }
    }
    return remember { { touches.trySend(it) } }
}

/** Reads her present feeling from the character engine while the screen is shown, and at once after each turn. */
@Composable
internal fun CompanionFeeling(client: MobileClient, session: String?, character: String?, running: Boolean, turn: Int = 0, receive: (JSONObject?) -> Unit) {
    val deliver by rememberUpdatedState(receive)
    LaunchedEffect(running, session, character, client, turn) {
        if (!running || session == null || character == null) return@LaunchedEffect
        while (true) {
            deliver(try {
                client.get(threadPath(session) + "/character-engine/" + segment(character) + "/companion").obj()
                    .takeIf { it.optString("session_id") == session && it.optString("character_id") == character }
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) { null })
            delay(10_000)
        }
    }
}

private class LifeBridge(private val receive: (String) -> Unit) {
    @JavascriptInterface fun postMessage(message: String) = receive(message)
}

/** The room of the life tab. It draws with the same code and pictures as the Web client. */
@SuppressLint("SetJavaScriptEnabled")
@Composable
internal fun CompanionLifeView(
    client: MobileClient, session: String?, character: String?,
    home: CompanionHome, cue: Cue, attending: Boolean, watching: Boolean, active: Boolean,
    turn: Int, feeling: (JSONObject?) -> Unit, modifier: Modifier, event: (LifeEvent) -> Unit,
) {
    var browser by remember { mutableStateOf<WebView?>(null) }
    var ready by remember { mutableStateOf(false) }
    var doing by remember { mutableStateOf("") }
    val send by rememberUpdatedState(event)
    val events = remember { Channel<String>(64) }
    LaunchedEffect(Unit) {
        for (message in events) {
            val next = lifeEvent(message) ?: continue
            if (next is LifeEvent.Ready) ready = true
            if (next is LifeEvent.Doing) doing = next.label
            send(next)
        }
    }
    fun call(name: String, value: Any?) { browser?.evaluateJavascript("window.$name?.($value)", null) }
    LaunchedEffect(ready, home.state) { if (ready) call("receiveRoom", home.state) }
    LaunchedEffect(ready, cue, attending, watching) { if (ready) call("receiveCue", cue.page(attending, watching)) }
    LaunchedEffect(ready) { if (ready) call("receiveWelcome", 5600) }
    LaunchedEffect(ready, active) {
        var speaking = false
        while (ready && active) {
            val sample = RigAudio.sample(AUDIO_KEY)
            if (sample != null || speaking) call("receiveVoice", JSONObject().put("open", sample?.optDouble("open", 0.0) ?: 0.0)
                .put("form", 0).put("speaking", sample != null))
            speaking = sample != null
            delay(if (speaking) 45 else 160)
        }
    }
    CompanionFeeling(client, session, character, ready && active, turn) { feeling(it); call("receiveReaction", it) }
    DisposableEffect(browser, active) {
        if (active) browser?.onResume() else browser?.onPause()
        onDispose { }
    }
    AndroidView(modifier = modifier.semantics {
        contentDescription = "鳴花ヒメの部屋、" + doing.ifEmpty { activities[home.activity].orEmpty() }
        customActions = listOf(
            "頭を撫でる" to LifeEvent.Touch(JSONObject().put("part", "head").put("reaction", "accept"), Cue("えへへ。", "pet", mood = "happy")),
            "手を合わせる" to LifeEvent.Touch(JSONObject().put("part", "hand").put("reaction", "accept"),
                if (cue.gesture == "invite") Cue("やった！", "clap") else Cue("はい、タッチ！", "invite")),
        ).map { (label, touch) -> CustomAccessibilityAction(label) { send(touch); true } }
    }, factory = { context ->
        WebView(context).apply {
            // Without a definite size the page sees a height of zero.
            layoutParams = ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
            settings.javaScriptEnabled = true
            settings.allowFileAccess = false
            settings.allowContentAccess = false
            settings.blockNetworkLoads = true
            addJavascriptInterface(LifeBridge { events.trySend(it) }, "AoiLife")
            webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest) = true
                override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse {
                    val name = request.url.toString().substringBefore('?').removePrefix(LIFE_ORIGIN)
                    val type = when {
                        name == "index.html" -> "text/html"
                        name == "life.js" -> "application/javascript"
                        Regex("art/[a-z0-9-]+\\.webp").matches(name) -> "image/webp"
                        else -> return WebResourceResponse("text/plain", "utf-8", null)
                    }
                    return try {
                        WebResourceResponse(type, if (type == "image/webp") null else "utf-8", context.assets.open("life/$name"))
                    } catch (_: IOException) { WebResourceResponse("text/plain", "utf-8", null) }
                }
            }
            browser = this
            loadUrl(LIFE_ORIGIN + "index.html")
        }
    }, onRelease = { browser = null; it.destroy() })
}

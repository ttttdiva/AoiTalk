package com.aoitalk.mobile.chat

import android.annotation.SuppressLint
import android.content.Context
import android.view.MotionEvent
import android.view.ViewGroup
import android.webkit.JavascriptInterface
import android.webkit.RenderProcessGoneDetail
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.compose.LifecycleResumeEffect
import com.aoitalk.mobile.Load
import com.aoitalk.mobile.MobileClient
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONException
import org.json.JSONObject

private const val ORIGIN = "https://appassets.androidplatform.net/"

/** 部屋の表示。[page] はヒメを映して触れる画面の場所。3D はサーバーから受け取る（[loadFront3d]）。 */
internal enum class CompanionTab(val label: String, val page: String? = null) {
    Front("対面", "front"), Model3d("対面", "front3d"), Life("生活");

    companion object {
        /** 使える表示。対面と生活の2つで、Live2Dか3Dかは対面のモデル選択で決まる。 */
        fun available(assets: android.content.res.AssetManager): List<CompanionTab> {
            val front = assets.list("front")?.contains("index.html") == true
            return entries.filter { it != Model3d && (it.page == null || front) }
        }
    }
}

/** Only the 113 viewer implements both scenes. The other models keep the original life page. */
internal fun companionPage(tab: CompanionTab, faceTab: CompanionTab, model: String): String? = when (tab) {
    CompanionTab.Front -> "front"
    CompanionTab.Model3d -> model
    CompanionTab.Life -> model.takeIf { faceTab == CompanionTab.Model3d && it == ROOM_PAGE }
}

/** The file for a request of a front page, or null for anything else. */
internal fun frontAsset(url: String): String? {
    // The page versions its scripts with a query; the file has no query.
    val name = url.substringBefore('?').removePrefix(ORIGIN)
    return name.takeIf {
        it in setOf("front/index.html", "front/home.js", "front/voice.js", "front/reaction.js",
            "front3d/index.html", "front3d/home.js", "front3d/engine.js", "front3d/model.js",
            "front3d112/index.html", "front3d112/home.js", "front3d112/engine.js", "front3d112/model.js",
            "front3d113/index.html", "front3d113/home.js", "front3d113/engine.js", "front3d113/model.js", "front3d113/model2.js",
            "front3db/index.html", "front3db/home.js", "front3db/engine.js", "front3db/model.js")
    }
}

/** The request body of one touch reported by the front page, or null for anything else. */
internal fun frontTouch(message: String): JSONObject? = try {
    val data = JSONObject(message)
    val part = data.optString("part")
    val reaction = data.optString("reaction")
    if (data.optString("type") != "companion-touch" || part.isEmpty() || reaction.isEmpty()) null
    else JSONObject().put("part", part).put("reaction", reaction)
} catch (_: JSONException) { null }

/** Greeting / idle lines mirrored from Web lines.ts; recorded in the front voice pack. */
internal val frontGreetings = mapOf(
    "morning" to listOf("おはよう！ 今日もよろしくね。", "おはよー。よく眠れた？", "朝だね。今日は何しようか。"),
    "day" to listOf("やっほー！ 来てくれたんだ。", "こんにちは。ちょうど休憩してたところ。", "おかえり！ 待ってたよ。"),
    "evening" to listOf("こんばんは。今日もおつかれさま。", "おかえり！ 夕ごはん、もう食べた？", "やっほー。今日はどんな一日だった？"),
    "night" to listOf("こんばんは。まだ起きてるんだね。", "おかえり。夜更かしはほどほどにね。", "やっほー。静かな時間だね。"),
    "late" to listOf("こんな時間まで起きてるの？ 無理しないでね。", "おかえり。そろそろ眠くない？", "深夜だね。少しだけお話しよ？"),
)
internal val frontIdleLines = listOf(
    "ふふ、今日の空、きれいだなあ。", "新しい曲のフレーズ、思いつきそう。",
    "んー、少し伸びしよっと。", "ねえ、暇だったらお話しよ？",
    "お茶でも淹れようかな。", "髪、ちゃんと整ってるかな。",
    "静かだね。こういう時間も好きだよ。", "次の作品、どんな色にしようかな。",
)
internal fun frontGreeting(hour: Int, seed: Double): String {
    val pool = frontGreetings.getValue(when {
        hour in 5 until 11 -> "morning"; hour in 11 until 17 -> "day"
        hour in 17 until 22 -> "evening"; hour >= 22 -> "night"; else -> "late"
    })
    return pool[minOf(pool.size - 1, (seed * pool.size).toInt())]
}
internal fun frontIdleLine(index: Int): String =
    frontIdleLines[((index % frontIdleLines.size) + frontIdleLines.size) % frontIdleLines.size]
internal fun frontSay(text: String, mood: String, strength: Double, gesture: String = "none"): JSONObject =
    JSONObject().put("type", "companion-say").put("text", text).put("mood", mood)
        .put("strength", strength).put("gesture", gesture).put("recorded", true)

/** The only native entry the bundled page can call. */
private class FrontBridge(private val receive: (String) -> Unit) {
    @JavascriptInterface fun record(message: String) = receive(message)
}

/**
 * One front page and the WebView that runs it. The 3D page is [kept] running after its tab is left, so
 * opening it again costs nothing; the front page starts over each time.
 */
internal class FrontPage(private val kept: Boolean) {
    var view by mutableStateOf<WebView?>(null)
        private set
    /** True once the page has finished loading. */
    var loaded by mutableStateOf(false)
        private set
    /** Grows when the view is thrown away, so that the screen builds it again. */
    var generation by mutableIntStateOf(0)
        private set
    /** The index.html the view was loaded from. */
    var html = ""
        private set
    /** Where a touch reported by the page goes: the screen that shows it now. */
    var receive: (String) -> Unit = {}
    private var mark = ""
    @Volatile private var broken = false

    /** The view still runs under the account access named by [mark] and can still draw. */
    fun holds(mark: String) = view != null && !broken && this.mark == mark

    /** The running view, or a new one for [home]. [files] come from the server; everything else is bundled. */
    @SuppressLint("SetJavaScriptEnabled", "ClickableViewAccessibility")
    fun open(context: Context, home: String, files: Map<String, ByteArray>, mark: String): WebView {
        view?.let { (it.parent as? ViewGroup)?.removeView(it); return it }
        this.mark = mark
        broken = false
        html = files.entries.firstOrNull { it.key.endsWith("/index.html") }?.value?.toString(Charsets.UTF_8).orEmpty()
        return WebView(context).apply {
            // With wrap_content the page is told a height of 0, and what it sizes by vh disappears.
            layoutParams = ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
            settings.javaScriptEnabled = true
            settings.allowFileAccess = false
            settings.allowContentAccess = false
            settings.blockNetworkLoads = true
            settings.mediaPlaybackRequiresUserGesture = false
            // A drag that starts here strokes or turns the model; it does not open the navigation drawer.
            setOnTouchListener { view, event ->
                if (event.actionMasked == MotionEvent.ACTION_DOWN) view.parent?.requestDisallowInterceptTouchEvent(true)
                false
            }
            // The 3D page reports here that it failed to load or lost its drawing surface.
            addJavascriptInterface(FrontBridge { if (it == "front-broken") broken = true else receive(it) }, "AoiTouch")
            webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest) = true
                override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse {
                    val name = frontAsset(request.url.toString())
                        ?: return WebResourceResponse("text/plain","utf-8",null)
                    val type = if (name.endsWith(".html")) "text/html" else "application/javascript"
                    return WebResourceResponse(type,"utf-8",files[name]?.inputStream() ?: context.assets.open(name))
                }
                // The 3D page adds its own query to the address while it loads.
                override fun onPageFinished(view: WebView, url: String) { loaded = url.substringBefore('?') == home }
                // The system took the page's process back: unless handled, the whole app is closed.
                override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
                    release()
                    return true
                }
            }
            view = this
            loadUrl(home)
        }
    }

    /** The screen showing the page is closed. */
    fun leave() { if (!kept) release() }

    fun release() {
        val old = view ?: return
        view = null
        loaded = false
        generation++
        (old.parent as? ViewGroup)?.removeView(old)
        old.destroy()
    }
}

/** The 3D pages of the signed-in account, kept by the app shell for as long as it lives, by page name. */
internal val LocalFront3d = staticCompositionLocalOf<Map<String, FrontPage>> { emptyMap() }

/** Character and model are separate choices: Aoi is a character, not one of Hime's models. */
internal val model3dLabels = mapOf("front" to "Live2D", "front3d" to "3D・108（生活モーション）", "front3d112" to "3D・112（リグ・ノーマルマップ）", "front3d113" to "3D・113（表情・モーション）", "front3db" to "3D・112（回転表示）")
internal val model3dShortLabels = mapOf("front" to "Live2D", "front3d" to "3D・108", "front3d112" to "3D・112", "front3d113" to "3D・113", "front3db" to "3D・112")
internal val character3dLabels = mapOf("hime" to "鳴花ヒメ", "aoi" to "琴葉葵")

@Composable
internal fun HeaderSelect(value: String, options: Map<String, String>, accessibilityLabel: String,
    valueLabel: String = options[value] ?: value, choose: (String) -> Unit) {
    var open by remember { mutableStateOf(false) }
    Box {
        TextButton({ open = true }, Modifier.semantics { contentDescription = accessibilityLabel },
            contentPadding = PaddingValues(horizontal = 6.dp)) {
            Text("$valueLabel ▾", maxLines = 1)
        }
        DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            options.forEach { (candidate, label) ->
                DropdownMenuItem(
                    text = { Text(label) },
                    onClick = { open = false; if (candidate != value) choose(candidate) },
                )
            }
        }
    }
}

@Composable
internal fun Character3dSelect(page: String, choose: (String) -> Unit) {
    // Returning to Hime restores the model she was last shown with.
    val prefs = LocalContext.current.getSharedPreferences("workspace.companion", 0)
    LaunchedEffect(page) {
        if (page in listOf("front3d", "front3d112", "front3d113")) prefs.edit().putString("model3d-hime", page).apply()
    }
    HeaderSelect(
        value = if (page == "front3db") "aoi" else "hime",
        options = if (page == "front3d113") character3dLabels + ("hime" to "character-01") else character3dLabels,
        accessibilityLabel = "キャラクター",
    ) { character ->
        choose(if (character == "aoi") "front3db"
            else prefs.getString("model3d-hime", null)?.takeIf { it in listOf("front3d", "front3d112", "front3d113") } ?: "front3d113")
    }
}

@Composable
internal fun Model3dSelect(page: String, choose: (String) -> Unit) {
    val pages = if (page == "front3db") listOf("front3db") else listOf("front", "front3d", "front3d112", "front3d113")
    HeaderSelect(
        value = page,
        options = pages.associateWith { model3dLabels.getValue(it) },
        accessibilityLabel = "モデル",
        valueLabel = model3dShortLabels[page] ?: page, choose = choose,
    )
}

/** 部屋の表示の切替。 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun CompanionTabs(tabs: List<CompanionTab>, current: CompanionTab, select: (CompanionTab) -> Unit) {
    PrimaryTabRow(selectedTabIndex = tabs.indexOf(current)) {
        tabs.forEach { Tab(it == current, { if (it != current) select(it) }, text = { Text(it.label) }) }
    }
}

// Live2D and 108 use footer, both 112 pages use nav. The page shows her words over the model itself.
internal fun frontChrome(hidden: Boolean) = """
    (() => {
        const root = document.documentElement;
        if (!document.getElementById('room-ui')) {
            const style = document.createElement('style');
            style.id = 'room-ui';
            style.textContent = `
                .room-hidden :is(footer,nav,output,aside), #mute { display:none !important }
                footer button, footer select { min-height:36px; padding-block:2px }
                footer { padding-block:4px }
                output { overflow-wrap:anywhere }
                @media (max-width:359px) { footer button { font-size:13px; padding-inline:5px } }
            `;
            document.head.append(style);
        }
        root.classList.toggle('room-hidden', $hidden);
        window.dispatchEvent(new Event('resize'));
    })()
""".trimIndent()

@Composable
internal fun CompanionFront(
    client: MobileClient, session: String?, character: String?, page: String,
    tabs: @Composable () -> Unit, close: () -> Unit,
    hidden: Boolean, hide: () -> Unit, cue: Cue, turn: Int, attending: Boolean,
    voice: Boolean, spoken: Pair<String, ByteArray>?, room: String, wish: JSONObject?,
    r18: JSONObject? = null,
    feeling: (JSONObject?) -> Unit, chooseModel: (String) -> Unit, speaking: (Boolean) -> Unit,
    viewed: (String) -> Unit,
    /** An answer is on its way: a word from the stock fills the wait, and [filled] tells how long it lasts. */
    waiting: Boolean = false, filled: (Long) -> Unit = {},
    /** True while waiting for an answer or until its first sentence caption appears. */
    thinking: Boolean = false,
    /** Signals voice completion (clear=false) or immediate interruption (clear=true). */
    saidEvent: Pair<Int, Boolean>? = null,
) {
    val home = "$ORIGIN$page/index.html"
    val model = page in model3dPages
    val own = remember { FrontPage(kept = false) }
    val shown = LocalFront3d.current[page]?.takeIf { model } ?: own
    var attached by remember { mutableStateOf(false) }
    var resumed by remember { mutableStateOf(false) }
    val record = rememberTouchRecorder(client, session, character)
    var lastInteraction by remember { mutableLongStateOf(System.currentTimeMillis()) }
    val browser = shown.view.takeIf { attached }
    var stock by remember { mutableStateOf<Map<String, List<StockedLine>>>(emptyMap()) }
    var stocked by remember { mutableStateOf(false) }
    val recent = remember { mutableListOf<String>() }
    val said = remember { Channel<JSONObject>(Channel.CONFLATED) }
    val ready = browser != null && shown.loaded
    val playback = remember { Channel<Boolean>(Channel.CONFLATED) }
    val views = remember { Channel<String>(Channel.CONFLATED) }
    val reportView by rememberUpdatedState(viewed)
    LaunchedEffect(views) { for (view in views) reportView(view) }
    val reportPlayback by rememberUpdatedState(speaking)
    LaunchedEffect(browser, ready) {
        try {
            if (ready) for (playing in playback) reportPlayback(playing)
        } finally {
            reportPlayback(false)
        }
    }
    DisposableEffect(shown) {
        onDispose { shown.receive = {} }
    }
    SideEffect {
        shown.receive = {
            lastInteraction = System.currentTimeMillis()
            val event = runCatching { JSONObject(it) }.getOrNull()
            when (event?.optString("type")) {
                "companion-speaking" -> playback.trySend(event.optBoolean("playing"))
                "companion-zoom" -> views.trySend(event.optString("view"))
                "companion-touch" -> frontTouch(it)?.let(record)
                "companion-line-used" -> frontLine(it)?.let { line -> said.trySend(line) }
                else -> Unit
            }
        }
    }
    LaunchedEffect(client, resumed) {
        if (!resumed) return@LaunchedEffect
        try {
            stock = lineStock(client.get("/api/companion/lines", mapOf("character" to LINE_CHARACTER)).obj())
        } catch (e: CancellationException) { throw e
        } catch (_: Exception) { /* Offline: the page keeps the lines it was built with. */ }
        stocked = true
    }
    LaunchedEffect(browser, ready, stock) {
        if (ready && stock.isNotEmpty()) browser.evaluateJavascript("window.receiveLines?.(${stock.page()})", null)
    }
    LaunchedEffect(browser, ready, room) {
        if (ready) browser.evaluateJavascript("window.receiveRoom?.($room)", null)
    }
    LaunchedEffect(browser, ready, wish) {
        if (ready && wish != null) browser.evaluateJavascript("window.receiveView?.($wish)", null)
    }
    LaunchedEffect(browser, ready, r18) {
        if (ready && r18 != null) browser.evaluateJavascript("window.receiveR18?.($r18)", null)
    }
    fun give(text: String, clip: ByteArray) {
        val sound = android.util.Base64.encodeToString(clip, android.util.Base64.NO_WRAP)
        browser?.evaluateJavascript("window.giveVoice?.(${JSONObject.quote(text)}, '$sound')", null)
    }
    LaunchedEffect(browser, ready, voice, resumed) {
        if (ready) browser.evaluateJavascript("window.receiveVoiceEnabled?.(${voice && resumed})", null)
    }
    LaunchedEffect(browser, ready, spoken) {
        if (ready && voice && resumed && spoken != null) give(spoken.first, spoken.second)
    }
    LaunchedEffect(browser, ready, saidEvent) {
        val event = saidEvent ?: return@LaunchedEffect
        if (!ready) return@LaunchedEffect
        if (event.second) browser.evaluateJavascript("window.stopVoice?.(); window.receiveSaid?.({clear:true})", null)
        else browser.evaluateJavascript("window.receiveSaid?.({})", null)
    }
    val speaks by rememberUpdatedState(resumed && voice && page in speakingPages)
    LaunchedEffect(browser, ready) {
        if (!ready) return@LaunchedEffect
        // Only the newest line gets her voice; the count is kept for every one.
        for (line in said) {
            try {
                linesUsed(client, line.optString("id"))
                if (speaks && !line.optBoolean("recorded")) {
                    val clip = lineVoice(client, line.optString("id"))
                    if (speaks) give(line.optString("text"), clip)
                }
            } catch (e: CancellationException) { throw e
            } catch (_: Exception) { /* The words are on the screen. */ }
        }
    }
    val currentThinking by rememberUpdatedState(thinking)
    LaunchedEffect(browser, ready, thinking) {
        if (ready) browser.evaluateJavascript("window.receiveState?.({thinking:$thinking})", null)
    }
    LaunchedEffect(browser, ready, waiting) {
        if (!ready || !waiting) return@LaunchedEffect
        val word = stock.pick("wait", recent) ?: return@LaunchedEffect
        try {
            val sound = if (speaks && word.voiced) lineVoice(client, word.id) else null
            val say = frontSay(word.text, "neutral", 0.4, "nod").put("face", word.face).put("motion", word.motion)
            browser.evaluateJavascript("window.roomLine = ''; window.receiveSay?.($say)", null)
            if (speaks && sound != null) { filled(wavMillis(sound)); give(word.text, sound) }
            linesUsed(client, word.id)
        } catch (e: CancellationException) { throw e
        } catch (_: Exception) { /* The answer comes without it. */ }
    }
    LaunchedEffect(browser, ready, hidden) {
        if (ready) browser.evaluateJavascript(frontChrome(hidden), null)
    }
    LifecycleResumeEffect(browser) {
        val view = browser
        view?.onResume()
        resumed = true
        if (view != null && shown.loaded) {
            view.evaluateJavascript("window.receiveState?.({thinking:$currentThinking})", null)
        }
        onPauseOrDispose {
            resumed = false
            // A view thrown away in the meantime must not be touched.
            if (view != null && view === shown.view) {
                view.evaluateJavascript("window.stopVoice?.(); window.receiveState?.({thinking:false})", null)
                view.onPause()
            }
        }
    }
    CompanionFeeling(client, session, character, ready && resumed, turn) {
        feeling(it)
        browser?.evaluateJavascript("window.receiveReaction?.($it)", null)
    }
    var ambient by remember { mutableStateOf<JSONObject?>(null) }
    val occupied by rememberUpdatedState(attending || cue.gesture.isNotEmpty())
    LaunchedEffect(browser, ready, resumed) {
        if (!ready || !resumed) return@LaunchedEffect
        val hour = java.util.Calendar.getInstance().get(java.util.Calendar.HOUR_OF_DAY)
        // The stock usually arrives at once. Without it she says what the page was built with.
        withTimeoutOrNull(2_500) { while (!stocked) delay(100) }
        fun say(line: StockedLine?, plain: () -> String, mood: String, strength: Double, gesture: String): JSONObject {
            if (line == null) return frontSay(plain(), mood, strength, gesture)
            said.trySend(JSONObject().put("id", line.id).put("text", line.text))
            return frontSay(line.text, mood, strength, gesture).put("face", line.face).put("motion", line.motion)
        }
        if (!occupied) ambient = say(stock.pick(greetingScene(hour), recent), { frontGreeting(hour, Math.random()) }, "happy", 0.68, "wave")
        var idleIndex = 0
        var nextIdle = System.currentTimeMillis() + 90_000
        while (true) {
            delay(5_000)
            val now = System.currentTimeMillis()
            if (occupied) lastInteraction = now
            if (now >= nextIdle && now - lastInteraction >= 90_000) {
                ambient = say(stock.pick("idle.general", recent), { frontIdleLine(idleIndex++) }, "neutral", 0.4, "none")
                nextIdle = now + 240_000
            }
        }
    }
    LaunchedEffect(ambient, occupied) {
        if (ambient != null && !occupied) delay(5500)
        ambient = null
    }
    val line = if (occupied) cue.text else ambient?.optString("text").orEmpty()
    LaunchedEffect(browser, ready, line, cue.voiced, cue.captionOnly, turn) {
        if (!ready || line.isBlank()) return@LaunchedEffect
        val say = if (occupied) cue.page(attending, false) else ambient ?: return@LaunchedEffect
        browser.evaluateJavascript("window.roomLine = ${JSONObject.quote(line)}; window.receiveSay?.($say)", null)
    }
    Column(Modifier.fillMaxSize()) {
        if (!hidden) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                IconButton(close, Modifier.semantics { contentDescription = "チャットに戻る" }) { ChatGlyph("back") }
                Character3dSelect(page, chooseModel)
                Model3dSelect(page, chooseModel)
                Spacer(Modifier.weight(1f))
                TextButton(hide, contentPadding = PaddingValues(horizontal = 5.dp)) { Text("UI非表示") }
            }
            tabs()
            // This page has no words of its own.
            if (page == "front3db") CompanionBubble(line)
        }
        val show: @Composable ColumnScope.(Map<String, ByteArray>, String) -> Unit = { files, mark ->
            key(shown.generation) {
                AndroidView(modifier = Modifier.fillMaxWidth().weight(1f),
                    factory = { context -> shown.open(context, home, files, mark).also { attached = true } },
                    onRelease = { attached = false; shown.leave() })
            }
        }
        if (!model) show(emptyMap(), "")
        else {
            val cache = LocalContext.current.cacheDir
            key(shown.generation) {
                val mark = remember { runCatching { client.mediaGeneration() }.getOrDefault("") }
                val running = remember {
                    // A page loaded before the account's access changed is not shown again.
                    if (shown.view != null && !shown.holds(mark)) shown.release()
                    shown.holds(mark)
                }
                if (running) {
                    show(emptyMap(), mark)
                    // The server may have a newer page, or no longer hand it to this account.
                    LaunchedEffect(Unit) { if (!front3dCurrent(client, shown.html, page)) shown.release() }
                } else Load(client, loadingLabel = "3Dモデルを読み込み中…",
                    fetch = { loadFront3d(cache, client, page) }) { files ->
                    if (files.isEmpty()) Notice("このサーバーには3Dの表示がありません。", error = false)
                    else show(files, mark)
                }
            }
        }
    }
}

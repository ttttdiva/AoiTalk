package com.aoitalk.mobile.work

import android.annotation.SuppressLint
import android.net.Uri
import android.webkit.*
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.aoitalk.mobile.failureMessage
import com.aoitalk.mobile.objects
import kotlinx.coroutines.*
import org.json.JSONObject

private const val ORIGIN = "https://appassets.androidplatform.net"
private const val HOME = "$ORIGIN/kohaku/index.html"

// A native port carries strings. Convert to the same structured messages as the Web host.
private val page = """
<!doctype html><html lang="ja"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src data: blob:; form-action 'none'; base-uri 'none'">
<link rel="stylesheet" href="graph.css"><body><div id="app"></div>
<script src="graph.js"></script><script src="native.js"></script></body></html>
""".trimIndent()
private val native = """
addEventListener('message', function start(event) {
  if (event.data !== 'native' || !event.ports[0]) return
  removeEventListener('message', start)
  const host = event.ports[0], {port1,port2} = new MessageChannel()
  host.onmessage = e => port1.postMessage(JSON.parse(e.data))
  port1.onmessage = e => host.postMessage(JSON.stringify(e.data))
  window.postMessage({type:'init'},location.origin,[port2])
})
""".trimIndent()

internal fun graphAction(graph: JSONObject, request: JSONObject): JSONObject {
    val session = graph.getJSONObject("graph").getString("graph_id")
    require(graph.getBoolean("editable") && request.getString("session") == session)
    return JSONObject().put("member_id", graph.getString("member_id")).put("session_id", session)
        .put("action", request.getString("action")).put("args", request.getJSONObject("args"))
}

@Composable
internal fun WorkGraph(store: WorkStore, id: String, close: () -> Unit) {
    var member by remember(id) { mutableStateOf("") }
    var members by remember(id) { mutableStateOf(emptyList<JSONObject>()) }
    var error by remember(id) { mutableStateOf<String?>(null) }
    var data by remember(id) { mutableStateOf<JSONObject?>(null) }
    var revision by remember { mutableIntStateOf(0) }
    var license by remember { mutableStateOf(false) }
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LaunchedEffect(id, member, revision) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            while (isActive) {
                try {
                    val snapshot = store.api.graph(id, member)
                    val selected = snapshot.getString("member_id")
                    ensureActive()
                    check(selected == member && (member.isNotEmpty() || (!snapshot.getBoolean("editable") &&
                        snapshot.getJSONObject("graph").getString("kind") == "work")))
                    members = snapshot.getJSONArray("members").objects()
                    data = snapshot
                    member = selected
                    error = null
                } catch (e: CancellationException) { throw e }
                catch (e: Exception) { data = null; error = failureMessage(e); break }
                delay(if (member.isEmpty()) 5000L else 1500L)
            }
        }
    }
    Dialog(close, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        val uri = LocalUriHandler.current
        Surface(Modifier.fillMaxSize()) {
            Column(Modifier.imePadding()) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    TextButton({ uri.openUri("https://github.com/Kohaku-Lab/KohakuTerrarium") }, Modifier.weight(1f)) {
                        Text("KohakuTerrarium Graph", maxLines = 1, overflow = TextOverflow.Ellipsis)
                    }
                    TextButton({ license = true }) { Text("ライセンス") }
                    TextButton(close) { Text("閉じる") }
                }
                Row(Modifier.horizontalScroll(rememberScrollState()).padding(horizontal = 8.dp),
                    horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                    if (members.isEmpty()) Text("担当全体")
                    else FilterChip(member.isEmpty(), {
                        if (member.isNotEmpty()) { data = null; error = null; member = "" }
                    }, { Text("担当全体") })
                    for (person in members) {
                        val key = person.getString("id")
                        val name = person.getString("name")
                        FilterChip(member == key, {
                            if (member != key) { data = null; error = null; member = key }
                        }, { Text("KT詳細 · $name") })
                    }
                    if (member.isNotEmpty() && data?.optBoolean("editable") == false) Text("閲覧のみ")
                }
                val snapshot = data
                if (error != null) {
                    Text(error.orEmpty(), Modifier.padding(16.dp))
                    TextButton({ error = null; revision++ }) { Text("再試行") }
                } else if (snapshot == null) LinearProgressIndicator(Modifier.fillMaxWidth())
                else key(member, snapshot.getJSONObject("graph").getString("graph_id")) {
                    CanvasGraph(snapshot, close) { request ->
                        val result = store.api.editGraph(id, graphAction(checkNotNull(data), request))
                        revision++
                        result
                    }
                }
            }
        }
    }
    if (license) {
        val context = LocalContext.current
        val text = remember { context.assets.open("kohaku/LICENSE.txt").bufferedReader().use { it.readText() } }
        AlertDialog({ license = false }, confirmButton = { TextButton({ license = false }) { Text("閉じる") } },
            text = { Text(text, Modifier.verticalScroll(rememberScrollState())) })
    }
}

@SuppressLint("SetJavaScriptEnabled")
@Composable
private fun CanvasGraph(snapshot: JSONObject, close: () -> Unit, change: suspend (JSONObject) -> JSONObject) {
    val scope = rememberCoroutineScope()
    val edit by rememberUpdatedState(change)
    val dark = MaterialTheme.colorScheme.surface.luminance() < .5f
    var channel by remember { mutableStateOf<WebMessagePort?>(null) }
    LaunchedEffect(channel, snapshot, dark) {
        channel?.postMessage(WebMessage(JSONObject().put("type", "snapshot").put("data", snapshot).put("dark", dark).toString()))
    }
    AndroidView(modifier = Modifier.fillMaxSize(), factory = { context ->
        WebView(context).apply {
            settings.allowContentAccess = false
            settings.allowFileAccess = false
            settings.blockNetworkLoads = true
            settings.javaScriptEnabled = true
            webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest) = true
                override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse {
                    val (mime, bytes) = when (request.url.toString()) {
                        HOME -> "text/html" to page.byteInputStream()
                        "$ORIGIN/kohaku/graph.js" -> "application/javascript" to context.assets.open("kohaku/graph.js")
                        "$ORIGIN/kohaku/graph.css" -> "text/css" to context.assets.open("kohaku/graph.css")
                        "$ORIGIN/kohaku/native.js" -> "application/javascript" to native.byteInputStream()
                        else -> "text/plain" to null
                    }
                    return WebResourceResponse(mime, "utf-8", bytes)
                }
                override fun onPageFinished(view: WebView, url: String) {
                    if (url != HOME || channel != null || !scope.isActive) return
                    val ports = view.createWebMessageChannel()
                    channel = ports[0]
                    ports[0].setWebMessageCallback(object : WebMessagePort.WebMessageCallback() {
                        override fun onMessage(port: WebMessagePort, message: WebMessage) {
                            val request = runCatching { JSONObject(message.data.orEmpty()) }.getOrNull() ?: return
                            if (request.optString("type") == "close") return close()
                            if (request.optString("type") != "action") return
                            scope.launch {
                                val response = JSONObject().put("type", "result").put("id", request.optInt("id"))
                                try { response.put("result", edit(request)) }
                                catch (e: CancellationException) { throw e }
                                catch (e: Exception) { response.put("error", failureMessage(e)) }
                                if (isActive && channel === port) port.postMessage(WebMessage(response.toString()))
                            }
                        }
                    })
                    view.postWebMessage(WebMessage("native", arrayOf(ports[1])), Uri.parse(ORIGIN))
                }
            }
            loadUrl(HOME)
        }
    }, onRelease = { channel?.close(); channel = null; it.destroy() })
}

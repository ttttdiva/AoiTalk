package com.aoitalk.mobile.work

import androidx.compose.runtime.*
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.repeatOnLifecycle
import com.aoitalk.mobile.isTransient
import kotlinx.coroutines.*
import org.json.JSONObject

@Composable
internal fun workAccess(client: WorkConnection, permission: Long): Boolean? {
    val online by client.online.collectAsStateWithLifecycle()
    var access by remember(client, permission) { mutableStateOf<Boolean?>(null) }
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    LaunchedEffect(client, permission, online, lifecycle) {
        client.verified.value = false
        val key = "work.access"
        val grant = withContext(Dispatchers.IO) { client.mediaGeneration() }
        if (!online && access == null) {
            val saved = runCatching { client.readLocal(key) }.getOrNull()
            if (saved?.optString("grant") == grant) access = saved.optBoolean("allowed")
        }
        if (!online) {
            if (access == null) access = false
            // A failed request need not cause an Android network change. Probe only in
            // the foreground, and let the online effect verify access before sending.
            if (access == true) lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
                var wait = 2_000L
                while (isActive && !client.online.value) {
                    delay(wait)
                    try {
                        client.get("/api/capabilities", cache = false)
                    } catch (e: Exception) {
                        ensureActive()
                        if (!isTransient(e)) break
                    }
                    wait = (wait * 2).coerceAtMost(30_000L)
                }
            }
            return@LaunchedEffect
        }
        while (isActive) {
            try {
                val enabled = allowsWork(client.get("/api/capabilities", cache = false).obj())
                ensureActive()
                access = enabled
                client.verified.value = enabled
                runCatching { client.writeLocal(key, JSONObject().put("grant", grant).put("allowed", enabled)) }
                break
            } catch (e: Exception) {
                ensureActive()
                if (!isTransient(e)) {
                    access = false
                    break
                }
                delay(5000)
            }
        }
    }
    return access
}

@Composable
internal fun rememberWorkStore(connection: WorkConnection, enabled: Boolean, permission: Long): WorkStore? {
    if (!enabled) return null
    return key(connection, permission) {
        val scope = rememberCoroutineScope()
        val store = remember { WorkStore(connection, scope) }
        DisposableEffect(store) {
            connection.store = store
            onDispose { connection.store = null }
        }
        LaunchedEffect(store) { store.run() }
        store
    }
}

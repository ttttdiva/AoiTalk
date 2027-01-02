package com.aoitalk.mobile

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive

// One value per surface, owned by the signed-in WorkspaceScreenState. Never retain
// a composition, coroutine, callback or a saved-instance Bundle of server data.
internal class TabSlot<T : Any> {
    private var key: Any? = null
    private var value: T? = null
    private var updated = 0L
    private var version: Any? = null

    fun read(identity: Any) = value.takeIf { key == identity }

    fun store(identity: Any, data: T, generation: Any? = null, now: Long = System.nanoTime()) {
        key = identity
        value = data
        updated = now
        version = generation
    }

    fun fresh(identity: Any, generation: Any?, now: Long = System.nanoTime()) =
        read(identity) != null && version == generation && now - updated in 0L until 30_000_000_000L

    // Keep the original freshness deadline and ignore a late page for an old view.
    fun extend(previous: T, next: T) {
        if (value === previous) value = next
    }

    fun invalidate() { version = Any() }
    fun clear() { value = null }
}

@Composable
internal fun <T : Any> TabSlot<T>.state(identity: Any, initial: () -> T): T {
    val state = remember(this, identity) { read(identity) ?: initial() }
    SideEffect { store(identity, state) }
    return state
}

@Composable
internal fun <T : Any> TabLoad(
    client: MobileClient, slot: TabSlot<T>, identity: Any, revision: Int, loadingLabel: String,
    generation: Any? = null, onFetchingChange: ((Boolean) -> Unit)? = null,
    fetch: suspend () -> T, content: @Composable (T, Boolean) -> Unit,
) {
    val access by client.permissionRevision.collectAsStateWithLifecycle()
    val online by client.online.collectAsStateWithLifecycle()
    var retry by remember(slot, identity) { mutableIntStateOf(0) }
    // A denied request can itself change access. Hide prior data immediately,
    // but wait for explicit retry instead of starting another denial loop.
    val permission = remember(client, slot, identity, revision, retry) { access }
    val key = listOf(client.scope, permission, identity)
    val version = online to generation
    var data by remember(slot, key) { mutableStateOf(slot.read(key)) }
    var failure by remember(slot, key) { mutableStateOf<String?>(null) }
    var current by remember(slot, key, revision, retry, version) {
        mutableStateOf(revision == 0 && retry == 0 && slot.fresh(key, version))
    }
    var fetching by remember(slot, key) { mutableStateOf(false) }
    LaunchedEffect(fetching) { onFetchingChange?.invoke(fetching) }
    if (access != permission) {
        Notice("表示範囲が変わりました。")
        TextButton({ retry++ }) { Text("再取得") }
        return
    }
    LaunchedEffect(slot, key, revision, retry, version) {
        if (current) return@LaunchedEffect
        fetching = true
        slot.invalidate()
        failure = null
        try {
            val result = fetch()
            currentCoroutineContext().ensureActive()
            if (permission != client.permissionRevision.value) return@LaunchedEffect
            slot.store(key, result, version)
            data = result
            current = true
        } catch (cancel: CancellationException) {
            throw cancel
        } catch (error: Exception) {
            if (!isTransient(error)) {
                slot.clear()
                data = null
            }
            failure = failureMessage(error)
        } finally {
            fetching = false
        }
    }
    if (failure != null) Column {
        Notice(failure)
        TextButton({ retry++ }) { Text("再試行") }
    } else if (data == null) {
        LinearProgressIndicator(Modifier.fillMaxWidth())
        Text(loadingLabel, style = MaterialTheme.typography.bodyMedium)
    }
    data?.let { content(it, current) }
}

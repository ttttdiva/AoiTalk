package com.aoitalk.mobile.docs

import android.content.Context
import android.net.ConnectivityManager
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.repeatOnLifecycle
import com.aoitalk.mobile.*
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableStateFlow
import java.util.Locale

private val autoStop = MutableStateFlow(0L)
private val revoked = MutableStateFlow("" to 0L)

internal fun mediaGrant(scope: String): Long = revoked.value.let { if (it.first == scope) it.second else 0L }

/** Called by the existing account access-generation invalidator. */
internal fun invalidateMediaUi(scope: String) {
    revoked.value = scope to (revoked.value.second + 1L)
}

@Composable
internal fun MediaGate(client: MobileClient, content: @Composable () -> Unit) {
    val invalidation by revoked.collectAsStateWithLifecycle()
    val token = invalidation.takeIf { it.first == client.scope }?.second ?: 0L
    var observed by remember(client) { mutableLongStateOf(token) }
    if (token == observed) content()
    else {
        Notice("アクセス権が変更されました。表示内容を閉じました。")
        OutlinedButton({ observed = token }) { Text("再確認") }
    }
}

private fun metered(context: Context) =
    context.getSystemService(ConnectivityManager::class.java)?.isActiveNetworkMetered ?: true

private fun sizeLabel(bytes: Long): String = if (bytes >= GIB)
    String.format(Locale.JAPAN, "%.2f GB", bytes.toDouble() / GIB)
else String.format(Locale.JAPAN, "%.1f MB", bytes / (1024.0 * 1024.0))

@Composable
internal fun rememberVault(client: MobileClient): MediaVault {
    val context = LocalContext.current.applicationContext
    return remember(client) { MediaVault(client, context.cacheDir) }
}

/** No worker survives a session change or runs behind a backgrounded activity.
 * Connectivity and policy changes cancel the active call, including its body. */
@Composable
fun AutoMediaDownloads(client: MobileClient) {
    val owner = LocalLifecycleOwner.current
    val context = LocalContext.current.applicationContext
    val vault = rememberVault(client)
    val online by client.online.collectAsStateWithLifecycle()
    val revision by mediaChanges.collectAsStateWithLifecycle()
    val stop by autoStop.collectAsStateWithLifecycle()
    val invalidation by revoked.collectAsStateWithLifecycle()
    LaunchedEffect(client, invalidation) {
        if (invalidation.first == client.scope) {
            try { vault.usage() }
            catch (cancelled: CancellationException) { throw cancelled }
            catch (_: Exception) { /* an older generation can never be opened */ }
        }
    }
    var disconnected by remember(client) { mutableStateOf(false) }
    LaunchedEffect(client, owner, online, revision, stop) {
        if (!online) {
            disconnected = true
            return@LaunchedEffect
        }
        owner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            while (isActive) {
                try {
                    if (disconnected) {
                        client.newConnection()
                        disconnected = false
                    }
                    val policy = client.cachePolicy()
                    vault.usage()
                    if (!policy.enabled) return@repeatOnLifecycle
                    if (policy.metered || !metered(context)) {
                        client.downloadLibrary(vault, policy, automatic = true) {
                            if (!policy.metered && metered(context)) throw MeteredNetwork()
                        }
                    }
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (_: Exception) {
                    // A media failure never blocks the independent metadata sync.
                }
                delay(INTERVAL)
            }
        }
    }
}

private enum class Confirmation { Photos, Videos, ClearMedia, ClearData }

@Composable
fun MediaStorage(client: MobileClient) {
    val context = LocalContext.current.applicationContext
    val owner = LocalLifecycleOwner.current
    val online by client.online.collectAsStateWithLifecycle()
    val vault = rememberVault(client)
    val scope = rememberCoroutineScope()
    val running by scanStatus.collectAsStateWithLifecycle()
    val progress = running?.takeIf { it.scope == client.scope }
    var policy by remember(client) { mutableStateOf<CachePolicy?>(null) }
    var totals by remember(client) { mutableStateOf<Usage?>(null) }
    var confirmation by remember(client) { mutableStateOf<Confirmation?>(null) }
    var note by remember(client) { mutableStateOf<String?>(null) }
    var refresh by remember(client) { mutableIntStateOf(0) }
    var operation by remember(client) { mutableStateOf<Job?>(null) }
    var manual by remember(client) { mutableStateOf<Job?>(null) }
    val busy = operation != null || manual != null || progress != null
    LaunchedEffect(client, refresh, running == null) {
        try {
            policy = client.cachePolicy()
            if (running == null) totals = vault.usage()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (failure: Exception) {
            note = mediaFailure(failure)
        }
    }

    DisposableEffect(owner) {
        val observer = androidx.lifecycle.LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_PAUSE) manual?.cancel()
        }
        owner.lifecycle.addObserver(observer)
        onDispose {
            manual?.cancel()
            owner.lifecycle.removeObserver(observer)
        }
    }
    fun run(work: suspend () -> String) {
        if (operation != null || manual != null) return
        note = null
        operation = scope.launch(start = CoroutineStart.LAZY) {
            try {
                note = work()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                note = mediaFailure(error)
            } finally {
                operation = null
                refresh++
            }
        }
        operation?.start()
    }
    fun update(next: CachePolicy) = run {
        val before = policy ?: throw ProtocolError()
        client.setPolicy(next, resetScan = before.photos != next.photos || before.videos != next.videos ||
            before.awaitingConsent != next.awaitingConsent)
        policy = next
        if (before.gib != next.gib) totals = vault.usage(next.maximum)
        "保存設定を更新しました。"
    }
    fun download(photos: Boolean, allowMetered: Boolean) {
        val current = policy ?: return
        if (busy) return
        note = null
        manual = scope.launch(start = CoroutineStart.LAZY) {
            try {
                val result = client.downloadLibrary(vault, current.copy(photos = photos, videos = !photos), automatic = false) {
                    if (!allowMetered && metered(context)) throw MeteredNetwork()
                } ?: return@launch
                note = "処理完了　取得 " + (result.completed - result.hits) + "件　保存済み " + result.hits +
                    "件　失敗 " + result.failed + "件　取得した原本 " + sizeLabel(result.bytes)
            } catch (cancelled: CancellationException) {
                note = "取得を中止しました。完了したファイルは保持します。"
                throw cancelled
            } catch (error: Exception) {
                note = mediaFailure(error)
            } finally {
                manual = null
                refresh++
            }
        }
        manual?.start()
    }
    fun start(photos: Boolean) {
        if (metered(context)) {
            confirmation = if (photos) Confirmation.Photos else Confirmation.Videos
        } else download(photos, false)
    }

    Sheet {
        Heading("写真・動画の保存")
        Notice(totals?.let { "このアカウントのキャッシュ　" + it.count + "件 ・ " + sizeLabel(it.bytes) })
        val settings = policy
        if (settings != null) {
            if (settings.awaitingConsent) {
                Notice("自動取得は停止中")
                Actions {
                    Button({ update(settings.copy(awaitingConsent = false)) },
                        enabled = !busy && (settings.photos || settings.videos)) { Text("自動取得を再開") }
                    TextButton({ update(settings.copy(photos = false, videos = false, awaitingConsent = false)) },
                        enabled = !busy) { Text("両方オフにする") }
                }
            }
            MediaToggle("写真を自動取得", settings.photos, !busy) { update(settings.copy(photos = it)) }
            MediaToggle("動画を自動取得", settings.videos, !busy) { update(settings.copy(videos = it)) }
            MediaToggle("従量課金回線でも自動取得", settings.metered, !busy) { update(settings.copy(metered = it)) }
            Text("キャッシュ上限", style = MaterialTheme.typography.titleMedium)
            Actions {
                for (limit in capacityChoices) FilterChip(
                    settings.gib == limit, { update(settings.copy(gib = limit)) },
                    { Text(if (limit == 0) "無制限" else "$limit GB") }, enabled = !busy,
                )
            }
            OutlinedButton({ start(true) }, Modifier.fillMaxWidth(), enabled = online && !busy) { Text("写真を一括ダウンロード") }
            OutlinedButton({ start(false) }, Modifier.fillMaxWidth(), enabled = online && !busy) { Text("動画を一括ダウンロード") }
        } else if (note != null) TextButton({ refresh++ }) { Text("設定を再取得") }
        if (busy) LinearProgressIndicator(Modifier.fillMaxWidth())
        if (progress != null) {
            Notice((if (progress.automatic) "自動取得中" else "取得中") + "　対象 " + progress.total +
                "件　成功 " + progress.completed + "件　失敗 " + progress.failed + "件\n取得済み " + sizeLabel(progress.bytes))
        }
        if (manual != null || progress?.automatic == true) OutlinedButton({
            if (manual != null) manual?.cancel() else autoStop.value++
        }) { Text("取得を中止") }
        Notice(note)
        OutlinedButton({ confirmation = Confirmation.ClearMedia }, enabled = !busy) { Text("写真・動画のキャッシュを消去") }
        HorizontalDivider()
        Text("端末に保存した一覧と本文", style = MaterialTheme.typography.titleMedium)
        OutlinedButton({ confirmation = Confirmation.ClearData }, enabled = !busy) { Text("端末の一覧と本文を消去") }
    }
    confirmation?.let { kind ->
        val clear = kind == Confirmation.ClearMedia || kind == Confirmation.ClearData
        val title = when (kind) {
            Confirmation.ClearMedia -> "このアカウントの写真・動画キャッシュを消去しますか？"
            Confirmation.ClearData -> "読み取りデータを消去しますか？"
            else -> "従量課金回線で一括取得しますか？ 通信量が多くなる場合があります。"
        }
        Confirm(title, if (clear) "消去" else "取得", { confirmation = null }) {
            when (kind) {
                Confirmation.ClearMedia -> run {
                    totals = vault.usage(clear = true)
                    "写真・動画のキャッシュを消去しました。"
                }
                Confirmation.ClearData -> run {
                    client.clearHttpCache()
                    "読み取りデータを消去しました。"
                }
                else -> download(kind == Confirmation.Photos, true)
            }
        }
    }
}

@Composable
private fun MediaToggle(label: String, checked: Boolean, enabled: Boolean, change: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text(label, Modifier.weight(1f))
        Switch(checked, onCheckedChange = change, enabled = enabled, modifier = Modifier.semantics { contentDescription = label })
    }
}

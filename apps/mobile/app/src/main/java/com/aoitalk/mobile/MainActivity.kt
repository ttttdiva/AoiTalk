package com.aoitalk.mobile

import android.content.Intent
import android.net.Uri
import android.view.Window
import androidx.core.content.IntentCompat
import androidx.core.view.WindowCompat
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.core.splashscreen.SplashScreen.Companion.installSplashScreen
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.viewModels
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.docs.SharedClip
import com.aoitalk.mobile.docs.acceptsShared
import com.aoitalk.mobile.docs.sharedClip

/** In-app update progress. Real bytes and a percentage when the server reports a
 * size, an indeterminate bar otherwise, and a cancel action. No system
 * notification is involved, so a device that hides notifications still shows the
 * whole download here. */
@Composable
private fun UpdateDownloadCard(progress: UpdateProgress?, onCancel: () -> Unit, modifier: Modifier = Modifier) {
    Card(modifier.padding(16.dp)) {
        Column(Modifier.padding(horizontal = 16.dp, vertical = 12.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Text("更新をダウンロードしています", Modifier.weight(1f))
                TextButton(onCancel) { Text("キャンセル") }
            }
            val fraction = progress?.fraction
            if (fraction != null) {
                LinearProgressIndicator({ fraction }, Modifier.fillMaxWidth())
            } else {
                LinearProgressIndicator(Modifier.fillMaxWidth())
            }
            Spacer(Modifier.height(4.dp))
            Text(
                when {
                    progress == null -> "受信を待っています..."
                    fraction != null -> "${formatBytes(progress.downloaded)} / ${formatBytes(progress.total)}" +
                        "（${(fraction * 100).toInt()}%）"
                    else -> "${formatBytes(progress.downloaded)} 受信（総量不明）"
                },
                style = MaterialTheme.typography.bodySmall,
            )
        }
    }
}

/** Edge-to-edge Activity and Dialog windows have independent bar appearances.
 * The app theme can differ from the device setting in either direction. */
@Composable
internal fun SystemBarContrast(window: Window) {
    val darkIcons = MaterialTheme.colorScheme.background.luminance() > 0.5f
    DisposableEffect(window, darkIcons) {
        val controller = WindowCompat.getInsetsController(window, window.decorView)
        val oldStatus = controller.isAppearanceLightStatusBars
        val oldNavigation = controller.isAppearanceLightNavigationBars
        controller.isAppearanceLightStatusBars = darkIcons
        controller.isAppearanceLightNavigationBars = darkIcons
        onDispose {
            controller.isAppearanceLightStatusBars = oldStatus
            controller.isAppearanceLightNavigationBars = oldNavigation
        }
    }
}

class MainActivity : ComponentActivity() {
    private val model by viewModels<AppModel>()

    override fun onCreate(savedInstanceState: Bundle?) {
        installSplashScreen()
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        // A recreated or history-launched task repeats its original intent; its share was already taken.
        consume(intent, repeated = savedInstanceState != null ||
            intent.flags and Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY != 0)
        setContent {
            val connection by model.connection.collectAsStateWithLifecycle()
            val dark = connection.theme == "dark" || (connection.theme == "system" && isSystemInDarkTheme())
            AoiTalkTheme(dark = dark) {
                SystemBarContrast(window)
                connection.update?.let { update ->
                    AlertDialog(onDismissRequest = model::dismissUpdate,
                        title = { Text("アプリの更新があります") }, text = { Text(update.description) },
                        confirmButton = { TextButton({ model.downloadUpdate(update) }) { Text("更新する") } },
                        dismissButton = { TextButton(model::dismissUpdate) { Text("後で") } })
                }
                connection.readyUpdate?.let { update ->
                    AlertDialog(onDismissRequest = model::dismissUpdate,
                        title = { Text("更新のダウンロードが完了しました") },
                        text = { Text("バージョン ${update.version} をインストールできます。") },
                        confirmButton = { TextButton(model::installReadyUpdate) { Text("インストール") } },
                        dismissButton = { TextButton(model::dismissUpdate) { Text("後で") } })
                }
                connection.failedUpdate?.let { update ->
                    AlertDialog(onDismissRequest = model::dismissUpdate,
                        title = {
                            Text(if (connection.installBlocked) "インストールを開始できません" else "ダウンロードに失敗")
                        },
                        text = {
                            Text(
                                if (connection.installBlocked) {
                                    "端末の設定で、このアプリからのインストールを許可してからもう一度お試しください。"
                                } else {
                                    "更新のダウンロードを完了できませんでした。通信状態を確認して再試行できます。"
                                },
                            )
                        },
                        confirmButton = {
                            TextButton({ model.retryUpdateDownload(update) }) { Text("再試行") }
                        },
                        dismissButton = { TextButton(model::dismissUpdate) { Text("閉じる") } })
                }
                val share by model.shared.collectAsStateWithLifecycle()
                var noticed by remember { mutableStateOf<SharedClip?>(null) }
                share?.let { waiting ->
                    if (connection.client == null && !connection.restoring && waiting != noticed) {
                        AlertDialog(onDismissRequest = { noticed = waiting }, title = { Text("ログイン後に取り込みます") },
                            text = { Text("共有された内容は、ログインするとクリップ取り込みで開きます。") },
                            confirmButton = { TextButton({ noticed = waiting }) { Text("閉じる") } },
                            dismissButton = { TextButton({ model.consumeShare(waiting) }) { Text("取り込まない") } })
                    }
                }
                Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
                    Box(Modifier.safeDrawingPadding().imePadding(), contentAlignment = Alignment.TopCenter) {
                        val client = connection.client
                        if (client == null) {
                            when {
                                connection.restoring -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                                    CircularProgressIndicator()
                                }
                                connection.showLogin || connection.passwordTarget != null -> {
                                    BackHandler(enabled = connection.passwordTarget == null) { model.closeLogin() }
                                    Login(connection, model)
                                }
                                else -> LocalWorkspace(connection, model)
                            }
                        } else key(client) {
                            AppShell(client, requireNotNull(connection.sync), model)
                            if (connection.updateDownloading) {
                                UpdateDownloadCard(
                                    progress = connection.updateProgress,
                                    onCancel = model::cancelUpdateDownload,
                                    modifier = Modifier.align(Alignment.BottomCenter),
                                )
                            }
                            if (connection.checkAccount) {
                                Surface(Modifier.fillMaxSize()) {
                                    Box(contentAlignment = Alignment.Center) { CircularProgressIndicator() }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    override fun onStop() {
        model.background()
        super.onStop()
    }

    override fun onStart() {
        super.onStart()
        model.resume()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        consume(intent)
    }

    private fun consume(received: Intent?, repeated: Boolean = false) {
        if (received?.action == Intent.ACTION_SEND || received?.action == Intent.ACTION_SEND_MULTIPLE) {
            // Another app built this intent, so unreadable extras must not crash the launch.
            if (!repeated) runCatching { shared(received) }.getOrNull()?.let(model::receiveShare)
            received.action = null
            return
        }
        val prefix = com.aoitalk.mobile.notifications.OPEN_REMINDER
        if (received?.action?.startsWith(prefix) == true) {
            val token = received.action?.removePrefix(prefix)
            received.action = null
            if (token?.length == 36) model.reminderTap.value = token
            return
        }
        if (received?.action == Intent.ACTION_VIEW) {
            val callback = received.dataString ?: return
            received.data = null
            model.receive(callback)
        }
    }

    private fun shared(received: Intent): SharedClip? {
        val streams = if (received.action == Intent.ACTION_SEND) {
            listOfNotNull(IntentCompat.getParcelableExtra(received, Intent.EXTRA_STREAM, Uri::class.java))
        } else {
            IntentCompat.getParcelableArrayListExtra(received, Intent.EXTRA_STREAM, Uri::class.java)
                ?.filterNotNull().orEmpty()
        }
        val text = received.getCharSequenceExtra(Intent.EXTRA_TEXT)?.toString()
            ?: received.getCharSequenceArrayListExtra(Intent.EXTRA_TEXT)?.joinToString("\n")
        // Text shares may carry a preview thumbnail in ClipData, so it is read only when nothing else was sent.
        val offered = streams.ifEmpty {
            val clip = received.clipData?.takeIf { text.isNullOrBlank() }
            clip?.let { data -> List(data.itemCount) { data.getItemAt(it).uri }.filterNotNull() }.orEmpty()
        }
        val accepted = offered.filter { acceptsShared(it.scheme, it.authority, packageName) }
        return sharedClip(text, received.getStringExtra(Intent.EXTRA_SUBJECT), accepted.map(Uri::toString),
            offered.size - accepted.size)
    }
}

@Composable
private fun Login(state: Connection, model: AppModel) {
    var switching by remember { mutableStateOf(false) }
    var selection by remember { mutableStateOf<String?>(null) }
    val address = selection ?: state.servers.firstOrNull().orEmpty()
    var name by remember { mutableStateOf("") }
    var source by remember { mutableStateOf(CredentialSource.Local) }
    var secret by remember { mutableStateOf("") }
    var picker by remember { mutableStateOf(false) }
    var enterprise by remember { mutableStateOf(false) }
    var unlink by remember { mutableStateOf(false) }
    var startPc by remember { mutableStateOf(false) }
    var startLan by remember { mutableStateOf(false) }
    if (state.passwordTarget != null) {
        InitialPassword(state, state.passwordTarget, model)
        return
    }
    val paired = address.trim().trimEnd('/').takeIf { it in state.pairedServers }
    val focus = LocalFocusManager.current
    val context = LocalContext.current
    val gateway = state.resumeAccount || address.trim().trimEnd('/') == SERVICE
    val ready = !state.busy && address.isNotBlank() && name.isNotBlank() && secret.isNotEmpty()
    val signIn = {
        if (ready) {
            focus.clearFocus()
            selection = address
            model.login(address, name, secret, source, !enterprise, switching)
            secret = ""
        }
    }
    fun changeServer(value: String) {
        if (address != value) {
            secret = ""
            name = ""
        }
        selection = value
        picker = false
    }
    if (startLan && paired != null) Confirm("自宅 LAN から AoiTalk を起動しますか？", "起動",
        { startLan = false }) { model.lanPower(paired, true) }
    if (startPc) Confirm("PC の AoiTalk を起動しますか？", "起動", { startPc = false }) { model.power(true) }
    if (unlink) Confirm("Gateway の連携を解除しますか？", "解除", { unlink = false }, model::revoke)
    Column(Modifier.widthIn(max = 520.dp).fillMaxWidth().verticalScroll(rememberScrollState())
        .padding(horizontal = 24.dp, vertical = 28.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        if (state.busy) LinearProgressIndicator(Modifier.fillMaxWidth())
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text("AoiTalk", Modifier.weight(1f), color = MaterialTheme.colorScheme.primary, fontWeight = FontWeight.Bold)
            TextButton(model::closeLogin, enabled = !state.busy) { Text("端末内に戻る") }
        }
        Heading(if (state.resumeAccount) "Gateway の認証と連携" else "ワークスペースに接続")
        if (!state.resumeAccount) {
            if (state.requiresSignIn) {
                Text(if (switching) "別のアカウントで接続" else "前のアカウントで再接続します。端末内の未送信データは残っています。")
                TextButton({
                    switching = !switching
                    selection = null
                    name = ""
                    secret = ""
                }, enabled = !state.busy) { Text(if (switching) "元のアカウントに戻す" else "別のアカウントに切り替える") }
            }
            OutlinedTextField(address, ::changeServer, Modifier.fillMaxWidth(), enabled = !state.busy,
                label = { Text("サーバー URL") }, singleLine = true,
                trailingIcon = {
                    Box {
                        TextButton({ picker = true }, enabled = !state.busy) { Text("接続先") }
                        DropdownMenu(picker, { picker = false }) {
                            DropdownMenuItem(text = { Text("ポータル（Gateway）") }, onClick = { changeServer(SERVICE) })
                            DropdownMenuItem(text = { Text("DDNS（HTTPS）") }, onClick = { changeServer(DIRECT_DDNS) })
                            DropdownMenuItem(text = { Text("自宅 LAN（IP アドレス）") }, onClick = { changeServer(HOME_LAN) })
                            DropdownMenuItem(text = { Text("Tailscale（100.x.x.x）") }, onClick = { changeServer("http://100.") })
                            state.servers.filter { it !in setOf(SERVICE, HOME_LAN, DIRECT_DDNS) }.forEach { url ->
                                DropdownMenuItem(text = { Text(url) }, onClick = { changeServer(url) })
                            }
                        }
                    }
                },
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Next))
            if (address.trim().startsWith("http:", true))
                Notice("HTTP は通信を暗号化しません。信頼できる LAN または Tailscale 内で使ってください。")
            if (!enterprise && address.trim().trimEnd('/') in setOf(SERVICE, HOME_LAN, DIRECT_DDNS))
                Notice("ログイン後に「設定」→「サーバー / ネットワーク」で自宅の Wi-Fi 名を指定できます。")
            if (paired != null) {
                Row {
                    TextButton({ model.lanPower(paired, false) }, enabled = !state.busy) { Text("自宅 LAN で状態確認") }
                    TextButton({ startLan = true }, enabled = !state.busy) { Text("LAN で起動") }
                }
            }
        }
        if (gateway) {
            GatewayLogin(state, model, checkPc = { model.power(false) },
                startPc = { startPc = true }, unlink = { unlink = true })
        }
        if (state.resumeAccount) {
            Notice(state.message)
            Button(model::resumeAccount, Modifier.fillMaxWidth().heightIn(min = 48.dp), enabled = !state.busy) {
                Text("元の接続を再開")
            }
            return@Column
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            CredentialSource.entries.forEach { choice ->
                FilterChip(selected = source == choice, enabled = !state.busy, onClick = {
                    if (source != choice) {
                        secret = ""
                        source = choice
                        enterprise = choice == CredentialSource.Directory
                    }
                }, label = { Text(choice.label) })
            }
        }
        OutlinedTextField(name, { name = it }, Modifier.fillMaxWidth(), enabled = !state.busy,
            label = { Text("ユーザー名") }, singleLine = true,
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Next))
        OutlinedTextField(secret, { secret = it }, Modifier.fillMaxWidth(), enabled = !state.busy,
            label = { Text("パスワード") }, singleLine = true,
            visualTransformation = PasswordVisualTransformation(),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password, imeAction = ImeAction.Done),
            keyboardActions = KeyboardActions(onDone = { signIn() }))
        Row(verticalAlignment = Alignment.CenterVertically) {
            Checkbox(enterprise, { enterprise = it; secret = "" },
                enabled = !state.busy && source != CredentialSource.Directory)
            Text("Enterprise のセッション認証を使用", style = MaterialTheme.typography.bodyMedium)
        }
        Notice(state.message)
        Button(signIn, Modifier.fillMaxWidth().heightIn(min = 48.dp), enabled = ready) {
            Text(if (state.busy) "接続中…" else "ログイン")
        }
    }
}

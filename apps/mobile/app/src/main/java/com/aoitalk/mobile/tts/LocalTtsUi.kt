package com.aoitalk.mobile.tts

import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.FilterChip
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Slider
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.MobileClient
import java.util.Locale

@Composable
internal fun LocalTtsSettingsPanel(
    client: MobileClient? = null,
    modifier: Modifier = Modifier,
) {
    val context = LocalContext.current
    val controller = remember(context) { LocalTtsManager.get(context) }
    val state by controller.state.collectAsStateWithLifecycle()
    var confirmUninstall by remember { mutableStateOf(false) }

    LaunchedEffect(controller, client) {
        controller.refreshStatus()
        if (client != null) {
            controller.refreshTrainedVoiceCatalog(client)
        }
    }

    if (confirmUninstall) {
        AlertDialog(
            onDismissRequest = { confirmUninstall = false },
            title = { Text("ローカル読み上げモデルを削除") },
            text = {
                Text("端末内に保存された chibi-tts / chibi-yomi モデルおよび学習声（合計 ${formatBytes(state.installedBytes.coerceAtLeast(CHIBI_TOTAL_BYTES))}）を削除します。再度使うにはダウンロードが必要です。")
            },
            confirmButton = {
                TextButton(onClick = {
                    confirmUninstall = false
                    controller.uninstallModels()
                }) { Text("削除") }
            },
            dismissButton = {
                TextButton(onClick = { confirmUninstall = false }) { Text("キャンセル") }
            },
        )
    }

    Column(
        modifier = modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Text("ローカル読み上げ（chibi-tts）", style = MaterialTheme.typography.titleMedium)
        Text(
            "テキストをサーバーに送らず、端末内 WASM でオフライン読み上げします（機内モード対応）。",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )

        Card(
            modifier = Modifier.fillMaxWidth(),
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.45f)),
        ) {
            Column(
                modifier = Modifier.padding(12.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Text(
                    "ランタイム / モデル: chibi-runtime v${state.runtimeVersion}（int4 基本3ファイル + 学習声）",
                    style = MaterialTheme.typography.bodyMedium,
                )
                val pathLabel = when (state.activeBuild) {
                    "relaxed" -> "relaxed SIMD"
                    "simd" -> "SIMD（フォールバック）"
                    else -> "未初期化（初回再生時に自動判定）"
                }
                val nativeLabel = when (state.nativeRelaxed) {
                    true -> "対応"
                    false -> "非対応"
                    null -> "未判定"
                }
                Text(
                    "実行経路: $pathLabel / 端末 relaxed SIMD: $nativeLabel",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                val statusText = if (state.installed) {
                    val trainedSuffix = if (state.installedTrainedVoices.isNotEmpty()) {
                        "・学習声 ${state.installedTrainedVoices.size}件"
                    } else {
                        ""
                    }
                    "状態: インストール済み（${formatBytes(state.installedBytes)}$trainedSuffix・端末内永続保存）"
                } else {
                    "状態: 未インストール（初回ダウンロード約 ${formatBytes(CHIBI_TOTAL_BYTES)}）"
                }
                Text(statusText, style = MaterialTheme.typography.bodySmall)
                Text(
                    "※ 固定2声（yamato / mio）および学習声（鳴花ヒメ等）に対応します。感情や演技表現には非対応のため、表現力が必要な場面は既存の Irodori 声設定をご利用ください。",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }

        state.error?.let { err ->
            Text(err, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
        }

        if (state.installing) {
            val progress = state.installProgress
            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                if (progress != null) {
                    val phaseJa = if (progress.phase == "verifying") "SHA-256 検証中" else "ダウンロード中"
                    Text(
                        "$phaseJa (${progress.fileIndex}/${progress.totalFiles}): ${progress.currentLabel} " +
                            "${formatBytes(progress.downloadedBytes)} / ${formatBytes(progress.totalBytes)}",
                        style = MaterialTheme.typography.bodySmall,
                    )
                    LinearProgressIndicator(
                        progress = { progress.fraction },
                        modifier = Modifier.fillMaxWidth(),
                    )
                } else {
                    Text("ダウンロードを準備中…", style = MaterialTheme.typography.bodySmall)
                    LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
                }
                OutlinedButton(onClick = { controller.cancelInstall() }) {
                    Text("ダウンロードを中止")
                }
            }
        } else if (!state.installed) {
            Button(onClick = { controller.installModels() }) {
                Text("モデルをインストール（約 ${formatBytes(CHIBI_TOTAL_BYTES)}）")
            }
        } else {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                if (state.speaking || state.synthesizing) {
                    Button(onClick = { controller.stop() }) {
                        Text("停止")
                    }
                } else {
                    Button(
                        onClick = { controller.speakTest() },
                        enabled = !state.benchmarking && state.installingTrainedVoiceId == null,
                    ) {
                        Text("テスト読み上げ")
                    }
                }
                OutlinedButton(
                    onClick = { controller.runBenchmark() },
                    enabled = !state.benchmarking && !state.speaking && !state.synthesizing && state.installingTrainedVoiceId == null,
                ) {
                    Text(if (state.benchmarking) "計測中…" else "速度計測")
                }
                TextButton(
                    onClick = { confirmUninstall = true },
                    enabled = !state.benchmarking && state.installingTrainedVoiceId == null,
                ) {
                    Text("モデルを削除", color = MaterialTheme.colorScheme.error)
                }
            }

            Row(
                modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("チャット応答の自動読み上げ")
                    Text(
                        "ストリーミング応答を文単位で先行合成・再生します",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                Switch(
                    checked = state.settings.autoRead,
                    onCheckedChange = { enabled ->
                        controller.updateSettings { it.copy(autoRead = enabled) }
                    },
                )
            }

            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                val voices = state.availableVoices()
                Text("既定の声（ローカル読み上げ専用）", style = MaterialTheme.typography.labelLarge)
                Row(
                    modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    voices.forEach { voice ->
                        FilterChip(
                            selected = state.settings.voice == voice,
                            onClick = { controller.updateSettings { it.copy(voice = voice) } },
                            label = { Text(voice.label) },
                        )
                    }
                }
            }

            val trainedEntries = remember(state.availableTrainedVoices, state.installedTrainedVoices) {
                (state.availableTrainedVoices + state.installedTrainedVoices).distinctBy { it.id }
            }
            if (trainedEntries.isNotEmpty() || client != null) {
                Card(
                    modifier = Modifier.fillMaxWidth(),
                    colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.35f)),
                ) {
                    Column(
                        modifier = Modifier.padding(12.dp),
                        verticalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.SpaceBetween,
                        ) {
                            Text("学習声モデル（サーバー配信・SHA-256検証）", style = MaterialTheme.typography.labelLarge)
                            if (client != null) {
                                TextButton(
                                    onClick = { controller.refreshTrainedVoiceCatalog(client) },
                                    enabled = !state.loadingTrainedCatalog && state.installingTrainedVoiceId == null,
                                ) {
                                    Text(if (state.loadingTrainedCatalog) "確認中…" else "再確認")
                                }
                            }
                        }
                        if (trainedEntries.isEmpty()) {
                            Text(
                                "現在サーバーで利用可能な学習声はありません（オフライン時は取得済みモデルのみ利用できます）。",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        } else {
                            trainedEntries.forEach { asset ->
                                val isInstalled = state.isTrainedVoiceInstalled(asset.id)
                                val isInstallingThis = state.installingTrainedVoiceId == asset.id
                                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                    Row(
                                        modifier = Modifier.fillMaxWidth(),
                                        verticalAlignment = Alignment.CenterVertically,
                                        horizontalArrangement = Arrangement.SpaceBetween,
                                    ) {
                                        Column(modifier = Modifier.weight(1f)) {
                                            Text(asset.displayName, style = MaterialTheme.typography.bodyMedium)
                                            Text(
                                                "${formatBytes(asset.size)} / ${if (isInstalled) "インストール済み（オフライン可）" else "未インストール"}",
                                                style = MaterialTheme.typography.bodySmall,
                                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                            )
                                        }
                                        if (isInstalled) {
                                            TextButton(
                                                onClick = { controller.uninstallTrainedVoice(asset.id) },
                                                enabled = !state.benchmarking && state.installingTrainedVoiceId == null,
                                            ) {
                                                Text("削除", color = MaterialTheme.colorScheme.error)
                                            }
                                        } else if (client != null) {
                                            OutlinedButton(
                                                onClick = { controller.installTrainedVoice(client, asset) },
                                                enabled = !state.benchmarking && state.installingTrainedVoiceId == null,
                                            ) {
                                                Text("取得")
                                            }
                                        }
                                    }
                                    if (isInstallingThis) {
                                        val progress = state.trainedVoiceProgress
                                        if (progress != null) {
                                            val phaseJa = if (progress.phase == "verifying") "SHA-256 検証中" else "ダウンロード中"
                                            Text(
                                                "$phaseJa: ${formatBytes(progress.downloadedBytes)} / ${formatBytes(progress.totalBytes)}",
                                                style = MaterialTheme.typography.bodySmall,
                                            )
                                            LinearProgressIndicator(
                                                progress = { progress.fraction },
                                                modifier = Modifier.fillMaxWidth(),
                                            )
                                        } else {
                                            LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }

            Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(
                    String.format(Locale.US, "話速: %.2fx", state.settings.speed),
                    style = MaterialTheme.typography.labelLarge,
                )
                Slider(
                    value = state.settings.speed,
                    onValueChange = { value ->
                        controller.updateSettings { it.copy(speed = clampSpeed(value)) }
                    },
                    valueRange = 0.7f..1.5f,
                    steps = 15,
                )
            }

            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text("WASM 実行経路", style = MaterialTheme.typography.labelLarge)
                Row(
                    modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    ChibiBackendMode.entries.forEach { mode ->
                        FilterChip(
                            selected = state.settings.backendMode == mode,
                            onClick = { controller.updateSettings { it.copy(backendMode = mode) } },
                            label = { Text(mode.label) },
                        )
                    }
                }
            }

            state.benchmarkSummary?.let { summary ->
                Card(
                    modifier = Modifier.fillMaxWidth(),
                    colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.secondaryContainer.copy(alpha = 0.5f)),
                ) {
                    SelectionContainer {
                        Text(
                            summary,
                            modifier = Modifier.padding(10.dp),
                            style = MaterialTheme.typography.bodySmall,
                        )
                    }
                }
            }

            state.lastDiag?.let { diag ->
                Text(
                    String.format(
                        Locale.US,
                        "直近の合成: 経路=%s / %.0fms / 音声%.2f秒 / RTFx %.1f",
                        diag.build,
                        diag.elapsedMs,
                        diag.audioSec,
                        diag.rtfx,
                    ),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}

/**
 * Compact chat-screen local TTS control bar.
 * Shown ONLY when chibi-tts models are installed; completely hidden otherwise so UI stays clean.
 */
@Composable
internal fun LocalTtsChatBar(
    characterSlug: String?,
    modifier: Modifier = Modifier,
) {
    val context = LocalContext.current
    val controller = remember(context) { LocalTtsManager.get(context) }
    val state by controller.state.collectAsStateWithLifecycle()

    if (!state.installed) return

    val availableVoices = state.availableVoices()
    val rawVoice = state.settings.voiceForCharacter(characterSlug)
    val effectiveVoice = if (rawVoice in availableVoices) rawVoice else ChibiVoice.MIO
    val speedPresets = remember { listOf(0.8f, 1.0f, 1.2f, 1.4f) }

    Surface(
        modifier = modifier.fillMaxWidth(),
        color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.35f),
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .horizontalScroll(rememberScrollState())
                .padding(horizontal = 8.dp, vertical = 4.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            FilterChip(
                selected = state.settings.autoRead,
                onClick = {
                    val nextAuto = !state.settings.autoRead
                    controller.updateSettings { it.copy(autoRead = nextAuto) }
                    if (!nextAuto) controller.stop()
                },
                label = { Text(if (state.settings.autoRead) "自動読み上げ ON" else "自動読み上げ OFF") },
            )
            FilterChip(
                selected = false,
                onClick = {
                    val idx = availableVoices.indexOf(effectiveVoice)
                    val nextVoice = availableVoices[(idx + 1).mod(availableVoices.size)]
                    if (!characterSlug.isNullOrBlank()) {
                        controller.setCharacterVoice(characterSlug, nextVoice)
                    } else {
                        controller.updateSettings { it.copy(voice = nextVoice) }
                    }
                },
                label = { Text("声: ${effectiveVoice.shortLabel}") },
            )
            FilterChip(
                selected = false,
                onClick = {
                    val currentSpeed = state.settings.speed
                    val nextSpeed = speedPresets.firstOrNull { it > currentSpeed + 0.05f } ?: speedPresets.first()
                    controller.updateSettings { it.copy(speed = nextSpeed) }
                },
                label = { Text(String.format(Locale.US, "%.1fx", state.settings.speed)) },
            )
            if (state.speaking || state.synthesizing) {
                FilterChip(
                    selected = true,
                    onClick = { controller.stop() },
                    label = { Text(if (state.speaking) "停止" else "合成中止") },
                )
            }
        }
    }
}

/**
 * Displays Apache-2.0 and tiny-voca license notices from `assets/chibi-notices.txt`
 * inside SettingPage.About.
 */
@Composable
internal fun ChibiNoticesButton() {
    val context = LocalContext.current
    var showDialog by remember { mutableStateOf(false) }

    TextButton(onClick = { showDialog = true }) {
        Text("オープンソースライセンス（chibi-tts / chibi-yomi）")
    }

    if (showDialog) {
        val noticesText = remember(context) {
            runCatching {
                context.assets.open("chibi-notices.txt").bufferedReader(Charsets.UTF_8).use { it.readText() }
            }.getOrElse {
                "ライセンス文書（chibi-notices.txt）を読み込めませんでした。"
            }
        }
        AlertDialog(
            onDismissRequest = { showDialog = false },
            title = { Text("オープンソースライセンス表記") },
            text = {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .heightIn(max = 420.dp)
                        .verticalScroll(rememberScrollState()),
                ) {
                    SelectionContainer {
                        Text(noticesText, style = MaterialTheme.typography.bodySmall)
                    }
                }
            },
            confirmButton = {
                TextButton(onClick = { showDialog = false }) { Text("閉じる") }
            },
        )
    }
}

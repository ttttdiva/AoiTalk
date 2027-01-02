package com.aoitalk.mobile.tts

import android.content.Context
import android.os.Debug
import android.util.Log
import com.aoitalk.mobile.MobileClient
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import java.util.Locale
import java.util.concurrent.atomic.AtomicLong

internal data class ChibiDiagnostics(
    val build: String,
    val nativeRelaxed: Boolean,
    val elapsedMs: Double,
    val audioSec: Double,
    val rtfx: Double,
    val warmupMs: Double?,
    val sampleRate: Int,
    val textPreview: String,
)

internal data class LocalTtsUiState(
    val installed: Boolean = false,
    val installedBytes: Long = 0L,
    val installing: Boolean = false,
    val installProgress: ChibiInstallProgress? = null,
    val installedTrainedVoices: List<ChibiTrainedVoiceAsset> = emptyList(),
    val availableTrainedVoices: List<ChibiTrainedVoiceAsset> = emptyList(),
    val loadingTrainedCatalog: Boolean = false,
    val installingTrainedVoiceId: String? = null,
    val trainedVoiceProgress: ChibiInstallProgress? = null,
    val settings: ChibiLocalTtsSettings = ChibiLocalTtsSettings(),
    val runtimeVersion: String = CHIBI_RUNTIME_VERSION,
    val nativeRelaxed: Boolean? = null,
    val activeBuild: String? = null,
    val speaking: Boolean = false,
    val synthesizing: Boolean = false,
    val benchmarking: Boolean = false,
    val activeMessageId: String? = null,
    val lastDiag: ChibiDiagnostics? = null,
    val benchmarkSummary: String? = null,
    val error: String? = null,
) {
    fun availableVoices(): List<ChibiVoice> = ChibiVoice.entries.filter { voice ->
        !voice.isTrained || installedTrainedVoices.any { tv ->
            tv.id == voice.id || voice.id in tv.voicesInModel
        }
    }

    fun isTrainedVoiceInstalled(voiceId: String): Boolean =
        installedTrainedVoices.any { it.id == voiceId }
}

private data class QueuedSentence(
    val generation: Long,
    val messageId: String?,
    val text: String,
    val voice: ChibiVoice,
    val speed: Float,
    val forceSimd: Boolean,
)

private data class QueuedAudio(
    val generation: Long,
    val messageId: String?,
    val result: ChibiSynthResult,
)

internal class LocalTtsController(context: Context) {
    companion object {
        private const val TAG = "AoiChibiTts"
        private const val BENCHMARK_TEXT =
            "こんにちは。これは端末ローカルで動く音声合成の速度計測テストです。オフラインでもすぐに読み上げられます。"
        private const val TEST_TEXT =
            "こんにちは。ローカル読み上げの準備ができています。"
    }

    private val appContext = context.applicationContext
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val repository = ChibiModelRepository(appContext)
    private val engine = ChibiWebViewEngine(appContext, repository)
    private val player = ChibiAudioPlayer(appContext)

    private val generation = AtomicLong(0L)
    private var sentenceChannel = Channel<QueuedSentence>(Channel.UNLIMITED)
    private var audioChannel = Channel<QueuedAudio>(capacity = 4)
    private var synthWorkerJob: Job? = null
    private var playWorkerJob: Job? = null
    private var installJob: Job? = null
    private var trainedInstallJob: Job? = null

    private val streamLock = Any()
    private var activeStreamRunId: String? = null
    // The run the user stopped: its later tokens must not start reading from the top again.
    private var stoppedStreamRunId: String? = null
    private val streamBuffer = StreamSentenceBuffer(maxChars = 80)

    private val _state = MutableStateFlow(
        LocalTtsUiState(
            settings = repository.readSettings(),
        )
    )
    val state: StateFlow<LocalTtsUiState> = _state.asStateFlow()

    init {
        refreshStatus()
        startPipeline()
    }

    private fun sanitizeSettingsForInstalledVoices(
        settings: ChibiLocalTtsSettings,
        installedTrained: List<ChibiTrainedVoiceAsset>,
    ): ChibiLocalTtsSettings {
        val allowed = ChibiVoice.entries.filter { v ->
            !v.isTrained || installedTrained.any { tv -> tv.id == v.id || v.id in tv.voicesInModel }
        }.toSet()
        val safeVoice = if (settings.voice in allowed) settings.voice else ChibiVoice.MIO
        val safeCharVoices = settings.characterVoices.mapValues { (_, v) ->
            if (v in allowed) v else ChibiVoice.MIO
        }
        return if (safeVoice != settings.voice || safeCharVoices != settings.characterVoices) {
            settings.copy(voice = safeVoice, characterVoices = safeCharVoices)
        } else {
            settings
        }
    }

    fun refreshStatus() {
        val status = repository.status(verifyHash = false)
        val sanitized = sanitizeSettingsForInstalledVoices(_state.value.settings, status.installedTrainedVoices)
        if (sanitized != _state.value.settings) {
            repository.saveSettings(sanitized)
        }
        _state.update {
            it.copy(
                installed = status.installed,
                installedBytes = status.totalBytesOnDisk,
                installedTrainedVoices = status.installedTrainedVoices,
                settings = sanitized,
                runtimeVersion = status.runtimeVersion,
                nativeRelaxed = engine.nativeRelaxed() ?: it.nativeRelaxed,
                activeBuild = engine.activeReady()?.build ?: it.activeBuild,
            )
        }
    }

    fun refreshTrainedVoiceCatalog(client: MobileClient) {
        if (_state.value.loadingTrainedCatalog) return
        _state.update { it.copy(loadingTrainedCatalog = true) }
        scope.launch(Dispatchers.IO) {
            try {
                val reply = client.get("/api/local-tts/voices")
                val arr = reply.obj().optJSONArray("voices")
                val list = mutableListOf<ChibiTrainedVoiceAsset>()
                if (arr != null) {
                    for (i in 0 until arr.length()) {
                        val obj = arr.optJSONObject(i) ?: continue
                        val id = obj.optString("id", "").trim()
                        val filename = obj.optString("filename", "").trim()
                        val size = obj.optLong("size", -1L)
                        val sha256 = obj.optString("sha256", "").trim().lowercase()
                        val downloadPath = obj.optString("download_path", "").trim()
                        if (
                            !isSafeTrainedVoiceId(id) ||
                            !isSafeTrainedModelFilename(filename) ||
                            size <= 0L ||
                            sha256.length != 64 ||
                            !downloadPath.startsWith("/api/local-tts/voices/")
                        ) {
                            continue
                        }
                        val voicesArr = obj.optJSONArray("voices_in_model")
                        val voices = if (voicesArr != null) {
                            (0 until voicesArr.length()).mapNotNull { idx ->
                                voicesArr.optString(idx, "").trim().takeIf { it.isNotEmpty() }
                            }
                        } else {
                            listOf(id)
                        }
                        list.add(
                            ChibiTrainedVoiceAsset(
                                id = id,
                                displayName = obj.optString("display_name", id).ifBlank { id },
                                filename = filename,
                                size = size,
                                sha256 = sha256,
                                voicesInModel = voices.ifEmpty { listOf(id) },
                                downloadPath = downloadPath,
                                runtimeVersion = obj.optString("runtime_version", CHIBI_RUNTIME_VERSION)
                                    .ifBlank { CHIBI_RUNTIME_VERSION },
                            )
                        )
                    }
                }
                _state.update { it.copy(availableTrainedVoices = list, loadingTrainedCatalog = false) }
            } catch (e: CancellationException) {
                _state.update { it.copy(loadingTrainedCatalog = false) }
                throw e
            } catch (e: Exception) {
                // Offline or older server without /api/local-tts/voices: keep silent and preserve local state.
                Log.d(TAG, "Trained voice catalog unavailable: ${e.message}")
                _state.update { it.copy(loadingTrainedCatalog = false) }
            }
        }
    }

    fun installModels() {
        if (installJob?.isActive == true) return
        _state.update { it.copy(installing = true, error = null, installProgress = null) }
        installJob = scope.launch {
            try {
                val status = repository.install { progress ->
                    _state.update { it.copy(installProgress = progress) }
                }
                _state.update {
                    it.copy(
                        installed = status.installed,
                        installedBytes = status.totalBytesOnDisk,
                        installedTrainedVoices = status.installedTrainedVoices,
                        installing = false,
                        installProgress = null,
                        error = null,
                    )
                }
            } catch (e: CancellationException) {
                _state.update { it.copy(installing = false, installProgress = null) }
                throw e
            } catch (e: Exception) {
                Log.w(TAG, "Model install failed", e)
                _state.update {
                    it.copy(
                        installing = false,
                        installProgress = null,
                        error = e.message ?: "モデルのダウンロードに失敗しました。",
                    )
                }
            }
        }
    }

    fun installTrainedVoice(client: MobileClient, asset: ChibiTrainedVoiceAsset) {
        if (trainedInstallJob?.isActive == true) return
        _state.update {
            it.copy(
                installingTrainedVoiceId = asset.id,
                trainedVoiceProgress = null,
                error = null,
            )
        }
        trainedInstallJob = scope.launch {
            try {
                val status = repository.installTrainedVoice(client, asset) { progress ->
                    _state.update { it.copy(trainedVoiceProgress = progress) }
                }
                // Reset Worker so next synthesis loads the newly installed trained voice GGUF.
                runCatching { engine.stopAndResetWorker() }
                _state.update {
                    it.copy(
                        installed = status.installed,
                        installedBytes = status.totalBytesOnDisk,
                        installedTrainedVoices = status.installedTrainedVoices,
                        installingTrainedVoiceId = null,
                        trainedVoiceProgress = null,
                        error = null,
                    )
                }
                Log.i(TAG, "Trained voice installed: id=${asset.id} file=${asset.filename} size=${asset.size}")
            } catch (e: CancellationException) {
                _state.update { it.copy(installingTrainedVoiceId = null, trainedVoiceProgress = null) }
                throw e
            } catch (e: Exception) {
                Log.w(TAG, "Trained voice install failed: ${asset.id}", e)
                _state.update {
                    it.copy(
                        installingTrainedVoiceId = null,
                        trainedVoiceProgress = null,
                        error = e.message ?: "学習声のダウンロードに失敗しました。",
                    )
                }
            }
        }
    }

    fun uninstallTrainedVoice(voiceId: String) {
        stop()
        scope.launch {
            try {
                runCatching { engine.stopAndResetWorker() }
                val status = repository.uninstallTrainedVoice(voiceId)
                val sanitized = sanitizeSettingsForInstalledVoices(_state.value.settings, status.installedTrainedVoices)
                if (sanitized != _state.value.settings) {
                    repository.saveSettings(sanitized)
                }
                _state.update {
                    it.copy(
                        installed = status.installed,
                        installedBytes = status.totalBytesOnDisk,
                        installedTrainedVoices = status.installedTrainedVoices,
                        settings = sanitized,
                        error = null,
                    )
                }
                Log.i(TAG, "Trained voice uninstalled: id=$voiceId")
            } catch (e: Exception) {
                _state.update { it.copy(error = e.message ?: "学習声の削除に失敗しました。") }
            }
        }
    }

    fun cancelInstall() {
        installJob?.cancel()
        installJob = null
    }

    fun uninstallModels() {
        stop()
        scope.launch {
            try {
                engine.release()
                val status = repository.uninstall()
                val updated = sanitizeSettingsForInstalledVoices(
                    _state.value.settings.copy(autoRead = false),
                    status.installedTrainedVoices,
                )
                repository.saveSettings(updated)
                _state.update {
                    it.copy(
                        installed = status.installed,
                        installedBytes = status.totalBytesOnDisk,
                        installedTrainedVoices = status.installedTrainedVoices,
                        settings = updated,
                        activeBuild = null,
                        lastDiag = null,
                        benchmarkSummary = null,
                        error = null,
                    )
                }
            } catch (e: Exception) {
                _state.update { it.copy(error = e.message ?: "モデルの削除に失敗しました。") }
            }
        }
    }

    fun updateSettings(transform: (ChibiLocalTtsSettings) -> ChibiLocalTtsSettings) {
        val raw = transform(_state.value.settings).let {
            it.copy(speed = clampSpeed(it.speed))
        }
        val next = sanitizeSettingsForInstalledVoices(raw, _state.value.installedTrainedVoices)
        repository.saveSettings(next)
        _state.update { it.copy(settings = next, error = null) }
    }

    fun setCharacterVoice(characterSlug: String, voice: ChibiVoice?) {
        if (characterSlug.isBlank()) return
        updateSettings { current ->
            val nextMap = current.characterVoices.toMutableMap()
            if (voice == null) nextMap.remove(characterSlug) else nextMap[characterSlug] = voice
            current.copy(characterVoices = nextMap)
        }
    }

    private fun resolveSafeVoice(state: LocalTtsUiState, characterSlug: String?): ChibiVoice {
        val candidate = state.settings.voiceForCharacter(characterSlug)
        return if (candidate in state.availableVoices()) candidate else ChibiVoice.MIO
    }

    fun speakMessage(messageId: String, markdown: String, characterSlug: String? = null) {
        val current = _state.value
        if (!current.installed) return
        if (current.activeMessageId == messageId && (current.speaking || current.synthesizing)) {
            stop()
            return
        }
        stopInternal(resetWorker = false)
        val cleaned = ChibiPreprocess.preprocessForTts(markdown)
        val sentences = ChibiPreprocess.splitSentences(cleaned, maxChars = 80)
        if (sentences.isEmpty()) {
            _state.update { it.copy(error = "読み上げ可能なテキストがありません。") }
            return
        }
        val gen = generation.get()
        val voice = resolveSafeVoice(current, characterSlug)
        val speed = current.settings.speed
        val forceSimd = current.settings.backendMode == ChibiBackendMode.SIMD
        _state.update { it.copy(activeMessageId = messageId, error = null) }
        for (sentence in sentences) {
            sentenceChannel.trySend(
                QueuedSentence(gen, messageId, sentence, voice, speed, forceSimd)
            )
        }
    }

    /**
     * Feeds incremental `stream_token` cumulative Markdown text.
     * Synthesizes completed sentences immediately without waiting for the full response.
     */
    fun onStreamUpdate(runId: String, cumulativeMarkdown: String, characterSlug: String? = null) {
        val current = _state.value
        if (!current.installed || !current.settings.autoRead) return
        val newlyReady: List<String>
        synchronized(streamLock) {
            if (stoppedStreamRunId == runId) return
            if (activeStreamRunId != runId) {
                activeStreamRunId = runId
                stoppedStreamRunId = null
                streamBuffer.reset()
                stopInternal(resetWorker = false)
            }
            newlyReady = streamBuffer.push(cumulativeMarkdown)
        }
        if (newlyReady.isEmpty()) return
        val gen = generation.get()
        val voice = resolveSafeVoice(current, characterSlug)
        val speed = current.settings.speed
        val forceSimd = current.settings.backendMode == ChibiBackendMode.SIMD
        _state.update { it.copy(activeMessageId = runId, error = null) }
        for (sentence in newlyReady) {
            sentenceChannel.trySend(
                QueuedSentence(gen, runId, sentence, voice, speed, forceSimd)
            )
        }
    }

    fun onStreamEnd(runId: String, finalMarkdown: String, characterSlug: String? = null) {
        val current = _state.value
        if (!current.installed || !current.settings.autoRead) return
        val rest: List<String>
        synchronized(streamLock) {
            if (stoppedStreamRunId == runId) {
                stoppedStreamRunId = null
                return
            }
            if (activeStreamRunId != runId) {
                activeStreamRunId = runId
                streamBuffer.reset()
            }
            rest = streamBuffer.flush(finalMarkdown)
            activeStreamRunId = null
            streamBuffer.reset()
        }
        if (rest.isEmpty()) return
        val gen = generation.get()
        val voice = resolveSafeVoice(current, characterSlug)
        val speed = current.settings.speed
        val forceSimd = current.settings.backendMode == ChibiBackendMode.SIMD
        _state.update { it.copy(activeMessageId = runId, error = null) }
        for (sentence in rest) {
            sentenceChannel.trySend(
                QueuedSentence(gen, runId, sentence, voice, speed, forceSimd)
            )
        }
    }

    fun speakTest() {
        val current = _state.value
        if (!current.installed) return
        speakMessage("__test__", TEST_TEXT, characterSlug = null)
    }

    /**
     * Benchmarks both auto (relaxed SIMD if supported) and forced SIMD fallback paths,
     * emitting structured Logcat entries and updating UI summary (including process PSS memory).
     */
    fun runBenchmark() {
        val current = _state.value
        if (!current.installed || current.benchmarking) return
        stopInternal(resetWorker = false)
        _state.update { it.copy(benchmarking = true, error = null, benchmarkSummary = null) }
        scope.launch {
            try {
                val voice = resolveSafeVoice(_state.value, characterSlug = null)
                val speed = _state.value.settings.speed
                val ttsFile = repository.activeTtsFilename()

                val autoReady = engine.ensureReady(forceSimd = false)
                val autoRes = engine.synthesize(BENCHMARK_TEXT, voice, speed, forceSimd = false)
                    ?: throw IllegalStateException("自動経路の計測が中断されました。")

                val simdReady = engine.ensureReady(forceSimd = true)
                val simdRes = engine.synthesize(BENCHMARK_TEXT, voice, speed, forceSimd = true)
                    ?: throw IllegalStateException("SIMD 強制経路の計測が中断されました。")

                // Restore user's configured backend mode
                val preferSimd = _state.value.settings.backendMode == ChibiBackendMode.SIMD
                val restored = engine.ensureReady(forceSimd = preferSimd)

                val memInfo = Debug.MemoryInfo()
                Debug.getMemoryInfo(memInfo)
                val pssMb = memInfo.totalPss / 1024.0

                val summary = buildString {
                    appendLine("chibi-runtime v$CHIBI_RUNTIME_VERSION / 声: ${voice.id} / モデル: $ttsFile / 速度: ${String.format(Locale.US, "%.2fx", speed)}")
                    appendLine("端末 relaxed SIMD 対応: ${if (autoReady.nativeRelaxed) "対応" else "非対応"}")
                    appendLine(
                        String.format(
                            Locale.US,
                            "自動経路 (%s): 合成 %.0f ms / 音声 %.2f 秒 / RTFx %.1f (初回ウォームアップ %.0f ms)",
                            autoReady.build,
                            autoRes.elapsedMs,
                            autoRes.audioSec,
                            autoRes.rtfx,
                            autoReady.warmupMs,
                        )
                    )
                    appendLine(
                        String.format(
                            Locale.US,
                            "SIMD強制 (%s): 合成 %.0f ms / 音声 %.2f 秒 / RTFx %.1f (初回ウォームアップ %.0f ms)",
                            simdReady.build,
                            simdRes.elapsedMs,
                            simdRes.audioSec,
                            simdRes.rtfx,
                            simdReady.warmupMs,
                        )
                    )
                    append(
                        String.format(
                            Locale.US,
                            "プロセスPSS実測: %.1f MB / WASMメモリ目安: 約 %.1f MB (tts 10.3MB + yomi 11.1MB)",
                            pssMb,
                            CHIBI_WASM_MEMORY_APPROX_MB,
                        )
                    )
                }

                Log.i(TAG, "benchmark complete:\n$summary")

                _state.update {
                    it.copy(
                        benchmarking = false,
                        nativeRelaxed = autoReady.nativeRelaxed,
                        activeBuild = restored.build,
                        benchmarkSummary = summary,
                        lastDiag = ChibiDiagnostics(
                            build = autoReady.build,
                            nativeRelaxed = autoReady.nativeRelaxed,
                            elapsedMs = autoRes.elapsedMs,
                            audioSec = autoRes.audioSec,
                            rtfx = autoRes.rtfx,
                            warmupMs = autoReady.warmupMs,
                            sampleRate = autoRes.sampleRate,
                            textPreview = BENCHMARK_TEXT.take(24),
                        ),
                    )
                }
            } catch (e: CancellationException) {
                _state.update { it.copy(benchmarking = false) }
                throw e
            } catch (e: Exception) {
                Log.w(TAG, "Benchmark failed", e)
                _state.update {
                    it.copy(
                        benchmarking = false,
                        error = e.message ?: "速度計測に失敗しました。",
                    )
                }
            }
        }
    }

    fun stop() {
        synchronized(streamLock) {
            activeStreamRunId?.let { stoppedStreamRunId = it }
            activeStreamRunId = null
            streamBuffer.reset()
        }
        stopInternal(resetWorker = true)
    }

    private fun stopInternal(resetWorker: Boolean) {
        generation.incrementAndGet()
        player.stop()
        while (sentenceChannel.tryReceive().isSuccess) {
            // Drain pending sentences
        }
        while (audioChannel.tryReceive().isSuccess) {
            // Drain pending audio buffers
        }
        _state.update {
            it.copy(
                speaking = false,
                synthesizing = false,
                activeMessageId = null,
            )
        }
        if (resetWorker) {
            scope.launch {
                runCatching { engine.stopAndResetWorker() }
            }
        }
    }

    @OptIn(kotlinx.coroutines.ExperimentalCoroutinesApi::class)
    private fun startPipeline() {
        synthWorkerJob?.cancel()
        playWorkerJob?.cancel()

        synthWorkerJob = scope.launch {
            for (item in sentenceChannel) {
                if (item.generation != generation.get()) continue
                _state.update { it.copy(synthesizing = true, error = null) }
                try {
                    val ready = engine.ensureReady(item.forceSimd)
                    if (item.generation != generation.get()) continue
                    val res = engine.synthesize(item.text, item.voice, item.speed, item.forceSimd)
                    if (res == null || item.generation != generation.get()) continue

                    _state.update {
                        it.copy(
                            nativeRelaxed = ready.nativeRelaxed,
                            activeBuild = ready.build,
                            lastDiag = ChibiDiagnostics(
                                build = res.build,
                                nativeRelaxed = ready.nativeRelaxed,
                                elapsedMs = res.elapsedMs,
                                audioSec = res.audioSec,
                                rtfx = res.rtfx,
                                warmupMs = ready.warmupMs,
                                sampleRate = res.sampleRate,
                                textPreview = item.text.take(24),
                            ),
                        )
                    }
                    audioChannel.send(QueuedAudio(item.generation, item.messageId, res))
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    if (item.generation == generation.get()) {
                        Log.w(TAG, "Synthesis error", e)
                        _state.update { it.copy(error = e.message ?: "音声合成に失敗しました。") }
                    }
                } finally {
                    if (sentenceChannel.isEmpty) {
                        _state.update { it.copy(synthesizing = false) }
                    }
                }
            }
        }

        playWorkerJob = scope.launch {
            for (audio in audioChannel) {
                if (audio.generation != generation.get()) continue
                _state.update { it.copy(speaking = true, activeMessageId = audio.messageId) }
                try {
                    player.playPcm16(audio.result.pcm16, audio.result.sampleRate)
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    if (audio.generation == generation.get()) {
                        Log.w(TAG, "AudioTrack playback error", e)
                        _state.update { it.copy(error = e.message ?: "音声の再生に失敗しました。") }
                    }
                } finally {
                    if (audioChannel.isEmpty && sentenceChannel.isEmpty && !_state.value.synthesizing) {
                        _state.update { it.copy(speaking = false, activeMessageId = null) }
                    }
                }
            }
        }
    }
}

internal object LocalTtsManager {
    @Volatile private var instance: LocalTtsController? = null

    fun get(context: Context): LocalTtsController {
        return instance ?: synchronized(this) {
            instance ?: LocalTtsController(context.applicationContext).also { instance = it }
        }
    }

    fun stopIfActive() {
        instance?.stop()
    }
}

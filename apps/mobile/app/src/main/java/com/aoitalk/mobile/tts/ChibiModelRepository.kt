package com.aoitalk.mobile.tts

import android.content.Context
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.appPrivatePath
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.IOException
import java.io.InputStream
import java.security.MessageDigest
import java.util.concurrent.TimeUnit

internal data class ChibiInstallProgress(
    val currentFile: String,
    val currentLabel: String,
    val fileIndex: Int,
    val totalFiles: Int,
    val downloadedBytes: Long,
    val totalBytes: Long,
    val phase: String, // "downloading" | "verifying"
) {
    val fraction: Float
        get() = if (totalBytes <= 0L) 0f else (downloadedBytes.toFloat() / totalBytes.toFloat()).coerceIn(0f, 1f)
}

internal data class ChibiModelStatus(
    val installed: Boolean,
    val totalBytesOnDisk: Long,
    val verifiedSha256: Boolean,
    val runtimeVersion: String = CHIBI_RUNTIME_VERSION,
    val missingOrInvalid: List<String> = emptyList(),
    val installedTrainedVoices: List<ChibiTrainedVoiceAsset> = emptyList(),
)

/**
 * Persistent app-private storage for chibi-runtime v0.6.0 int4 models (10,059,030B total),
 * optional user-trained chibi-tts GGUF voices (e.g. meika-hime), and local TTS user settings.
 * Independent of browser Cache Storage so offline / airplane mode playback remains reliable.
 */
internal class ChibiModelRepository internal constructor(
    private val rootDir: File,
    private val httpClient: OkHttpClient = defaultHttpClient(),
) {
    constructor(context: Context) : this(
        rootDir = appPrivatePath(context.filesDir, "chibi-tts"),
    )

    private val modelsDir: File
        get() {
            if (!rootDir.exists()) rootDir.mkdirs()
            val dir = appPrivatePath(rootDir, "models")
            if (!dir.exists()) dir.mkdirs()
            return dir
        }

    private val settingsFile: File
        get() {
            if (!rootDir.exists()) rootDir.mkdirs()
            return appPrivatePath(rootDir, "settings.json")
        }

    private val trainedManifestFile: File
        get() {
            if (!rootDir.exists()) rootDir.mkdirs()
            return appPrivatePath(rootDir, "trained_voices.json")
        }

    private fun modelFile(filename: String): File {
        require(CHIBI_MODEL_ASSETS.any { it.filename == filename }) { "未許可のモデルファイルです: $filename" }
        return appPrivatePath(modelsDir, filename)
    }

    private fun trainedModelFile(filename: String): File {
        require(isSafeTrainedModelFilename(filename)) { "未許可の学習声モデルファイルです: $filename" }
        return appPrivatePath(modelsDir, filename)
    }

    fun listInstalledTrainedVoices(verifyHash: Boolean = false): List<ChibiTrainedVoiceAsset> {
        val manifest = trainedManifestFile
        if (!manifest.isFile) return emptyList()
        return runCatching {
            val arr = JSONArray(manifest.readText(Charsets.UTF_8))
            val result = mutableListOf<ChibiTrainedVoiceAsset>()
            for (i in 0 until arr.length()) {
                val obj = arr.optJSONObject(i) ?: continue
                val id = obj.optString("id", "").trim()
                val filename = obj.optString("filename", "").trim()
                val size = obj.optLong("size", -1L)
                val sha256 = obj.optString("sha256", "").trim().lowercase()
                if (!isSafeTrainedVoiceId(id) || !isSafeTrainedModelFilename(filename) || size <= 0L || sha256.length != 64) {
                    continue
                }
                val file = appPrivatePath(modelsDir, filename)
                if (!file.isFile || file.length() != size) continue
                val voicesArr = obj.optJSONArray("voices_in_model")
                val voices = if (voicesArr != null) {
                    (0 until voicesArr.length()).mapNotNull { idx ->
                        voicesArr.optString(idx, "").trim().takeIf { it.isNotEmpty() }
                    }
                } else {
                    listOf(id)
                }
                val asset = ChibiTrainedVoiceAsset(
                    id = id,
                    displayName = obj.optString("display_name", id).ifBlank { id },
                    filename = filename,
                    size = size,
                    sha256 = sha256,
                    voicesInModel = voices.ifEmpty { listOf(id) },
                    downloadPath = obj.optString("download_path", "/api/local-tts/voices/$id/model.gguf"),
                    runtimeVersion = obj.optString("runtime_version", CHIBI_RUNTIME_VERSION).ifBlank { CHIBI_RUNTIME_VERSION },
                )
                if (verifyHash && verifyTrainedVoiceFile(asset, file) is VerifyAssetResult.Failed) {
                    continue
                }
                result.add(asset)
            }
            result
        }.getOrDefault(emptyList())
    }

    private fun saveInstalledTrainedVoices(voices: List<ChibiTrainedVoiceAsset>) {
        val arr = JSONArray()
        for (v in voices) {
            val voicesArr = JSONArray()
            for (name in v.voicesInModel) voicesArr.put(name)
            arr.put(
                JSONObject()
                    .put("id", v.id)
                    .put("display_name", v.displayName)
                    .put("filename", v.filename)
                    .put("size", v.size)
                    .put("sha256", v.sha256.lowercase())
                    .put("voices_in_model", voicesArr)
                    .put("download_path", v.downloadPath)
                    .put("runtime_version", v.runtimeVersion),
            )
        }
        val target = trainedManifestFile
        val tmp = File(target.parentFile, "${target.name}.tmp")
        tmp.writeText(arr.toString(), Charsets.UTF_8)
        if (!tmp.renameTo(target)) {
            target.writeText(arr.toString(), Charsets.UTF_8)
            tmp.delete()
        }
    }

    /**
     * Returns the TTS GGUF filename to load into the WASM Worker.
     * When a trained voice GGUF (which bundles yamato/mio + trained voice) is installed,
     * prefer it so switching between all voices requires zero Worker reload.
     */
    fun activeTtsFilename(): String {
        val trained = listInstalledTrainedVoices(verifyHash = false)
        return trained.firstOrNull()?.filename ?: CHIBI_MODEL_ASSETS[0].filename
    }

    fun status(verifyHash: Boolean = false): ChibiModelStatus {
        var total = 0L
        val invalid = mutableListOf<String>()
        for (asset in CHIBI_MODEL_ASSETS) {
            val file = File(modelsDir, asset.filename)
            if (!file.isFile) {
                invalid.add(asset.filename)
                continue
            }
            val len = file.length()
            total += len
            if (len != asset.size) {
                invalid.add(asset.filename)
                continue
            }
            if (verifyHash) {
                val res = verifyModelFile(asset, file)
                if (res is VerifyAssetResult.Failed) {
                    invalid.add(asset.filename)
                }
            }
        }
        val trainedVoices = listInstalledTrainedVoices(verifyHash = verifyHash)
        for (trained in trainedVoices) {
            total += trained.size
        }
        return ChibiModelStatus(
            installed = invalid.isEmpty(),
            totalBytesOnDisk = total,
            verifiedSha256 = verifyHash && invalid.isEmpty(),
            missingOrInvalid = invalid,
            installedTrainedVoices = trainedVoices,
        )
    }

    fun openModelStream(filename: String): InputStream? {
        val baseAsset = CHIBI_MODEL_ASSETS.firstOrNull { it.filename == filename }
        if (baseAsset != null) {
            val file = modelFile(baseAsset.filename)
            if (!file.isFile || file.length() != baseAsset.size) return null
            return FileInputStream(file)
        }
        if (isSafeTrainedModelFilename(filename)) {
            val trained = listInstalledTrainedVoices(verifyHash = false)
                .firstOrNull { it.filename == filename } ?: return null
            val file = trainedModelFile(trained.filename)
            if (!file.isFile || file.length() != trained.size) return null
            return FileInputStream(file)
        }
        return null
    }

    fun readSettings(): ChibiLocalTtsSettings {
        val file = settingsFile
        if (!file.isFile) return ChibiLocalTtsSettings()
        return runCatching {
            val json = JSONObject(file.readText(Charsets.UTF_8))
            val charVoicesObj = json.optJSONObject("characterVoices")
            val charVoices = mutableMapOf<String, ChibiVoice>()
            if (charVoicesObj != null) {
                val keys = charVoicesObj.keys()
                while (keys.hasNext()) {
                    val slug = keys.next()
                    val v = charVoicesObj.optString(slug, "")
                    val parsed = ChibiVoice.entries.firstOrNull { it.id == v }
                    if (slug.isNotBlank() && parsed != null) {
                        charVoices[slug] = parsed
                    }
                }
            }
            ChibiLocalTtsSettings(
                autoRead = json.optBoolean("autoRead", false),
                voice = ChibiVoice.fromId(json.optString("voice", ChibiVoice.MIO.id)),
                speed = clampSpeed(json.optDouble("speed", 1.0).toFloat()),
                backendMode = ChibiBackendMode.fromId(json.optString("backendMode", ChibiBackendMode.AUTO.id)),
                characterVoices = charVoices,
            )
        }.getOrDefault(ChibiLocalTtsSettings())
    }

    fun saveSettings(settings: ChibiLocalTtsSettings) {
        val obj = JSONObject()
            .put("autoRead", settings.autoRead)
            .put("voice", settings.voice.id)
            .put("speed", clampSpeed(settings.speed).toDouble())
            .put("backendMode", settings.backendMode.id)
        val charObj = JSONObject()
        for ((slug, voice) in settings.characterVoices) {
            if (slug.isNotBlank()) charObj.put(slug, voice.id)
        }
        obj.put("characterVoices", charObj)
        val target = settingsFile
        val tmp = File(target.parentFile, "${target.name}.tmp")
        tmp.writeText(obj.toString(), Charsets.UTF_8)
        if (!tmp.renameTo(target)) {
            target.writeText(obj.toString(), Charsets.UTF_8)
            tmp.delete()
        }
    }

    suspend fun install(
        assets: List<ChibiModelAsset> = CHIBI_MODEL_ASSETS,
        onProgress: (ChibiInstallProgress) -> Unit = {},
    ): ChibiModelStatus = withContext(Dispatchers.IO) {
        val totalBytes = assets.sumOf { it.size }
        var completedBytes = 0L

        for ((index, asset) in assets.withIndex()) {
            currentCoroutineContext().ensureActive()
            val target = modelFile(asset.filename)

            // Skip already-present and SHA-256 verified files.
            if (target.isFile && target.length() == asset.size) {
                onProgress(
                    ChibiInstallProgress(
                        currentFile = asset.filename,
                        currentLabel = asset.label,
                        fileIndex = index + 1,
                        totalFiles = assets.size,
                        downloadedBytes = completedBytes,
                        totalBytes = totalBytes,
                        phase = "verifying",
                    )
                )
                if (verifyModelFile(asset, target) is VerifyAssetResult.Ok) {
                    completedBytes += asset.size
                    onProgress(
                        ChibiInstallProgress(
                            currentFile = asset.filename,
                            currentLabel = asset.label,
                            fileIndex = index + 1,
                            totalFiles = assets.size,
                            downloadedBytes = completedBytes,
                            totalBytes = totalBytes,
                            phase = "verifying",
                        )
                    )
                    continue
                }
            }

            val tmp = File(modelsDir, "${asset.filename}.tmp")
            if (tmp.exists()) tmp.delete()

            try {
                val req = Request.Builder().url(asset.url).get().build()
                httpClient.newCall(req).execute().use { response ->
                    if (!response.isSuccessful) {
                        throw IOException("${asset.filename} の取得に失敗しました (HTTP ${response.code})")
                    }
                    val body = response.body ?: throw IOException("${asset.filename} の応答が空です。")
                    val md = MessageDigest.getInstance("SHA-256")
                    val buf = ByteArray(64 * 1024)
                    var written = 0L
                    var lastReport = 0L

                    body.byteStream().use { input ->
                        FileOutputStream(tmp).use { out ->
                            while (true) {
                                currentCoroutineContext().ensureActive()
                                val n = input.read(buf)
                                if (n <= 0) break
                                out.write(buf, 0, n)
                                md.update(buf, 0, n)
                                written += n

                                val now = System.currentTimeMillis()
                                if (now - lastReport >= 80L || written >= asset.size) {
                                    lastReport = now
                                    onProgress(
                                        ChibiInstallProgress(
                                            currentFile = asset.filename,
                                            currentLabel = asset.label,
                                            fileIndex = index + 1,
                                            totalFiles = assets.size,
                                            downloadedBytes = minOf(completedBytes + written, totalBytes),
                                            totalBytes = totalBytes,
                                            phase = "downloading",
                                        )
                                    )
                                }
                            }
                        }
                    }

                    onProgress(
                        ChibiInstallProgress(
                            currentFile = asset.filename,
                            currentLabel = asset.label,
                            fileIndex = index + 1,
                            totalFiles = assets.size,
                            downloadedBytes = minOf(completedBytes + written, totalBytes),
                            totalBytes = totalBytes,
                            phase = "verifying",
                        )
                    )

                    if (written != asset.size) {
                        throw IOException("${asset.filename}: サイズ不一致 (期待 ${asset.size}B / 実測 ${written}B)")
                    }
                    val actualSha = md.digest().joinToString("") { "%02x".format(it) }
                    if (actualSha != asset.sha256.lowercase()) {
                        throw IOException("${asset.filename}: SHA-256 不一致 (期待 ${asset.sha256} / 実測 $actualSha)")
                    }
                }

                if (target.exists()) target.delete()
                if (!tmp.renameTo(target)) {
                    tmp.copyTo(target, overwrite = true)
                    tmp.delete()
                }
                completedBytes += asset.size
            } catch (e: Exception) {
                runCatching { if (tmp.exists()) tmp.delete() }
                throw e
            }
        }

        status(verifyHash = true)
    }

    suspend fun installTrainedVoice(
        client: MobileClient,
        asset: ChibiTrainedVoiceAsset,
        onProgress: (ChibiInstallProgress) -> Unit = {},
    ): ChibiModelStatus = withContext(Dispatchers.IO) {
        require(isSafeTrainedVoiceId(asset.id)) { "不正な学習声 ID です: ${asset.id}" }
        require(isSafeTrainedModelFilename(asset.filename)) { "不正な学習声ファイル名です: ${asset.filename}" }
        require(asset.size > 0L) { "学習声ファイルサイズが不正です。" }
        require(asset.sha256.length == 64) { "学習声 SHA-256 が不正です。" }

        val target = trainedModelFile(asset.filename)
        if (target.isFile && target.length() == asset.size) {
            onProgress(
                ChibiInstallProgress(
                    currentFile = asset.filename,
                    currentLabel = asset.displayName,
                    fileIndex = 1,
                    totalFiles = 1,
                    downloadedBytes = asset.size,
                    totalBytes = asset.size,
                    phase = "verifying",
                )
            )
            if (verifyTrainedVoiceFile(asset, target) is VerifyAssetResult.Ok) {
                val merged = listInstalledTrainedVoices(verifyHash = false)
                    .filterNot { it.id == asset.id } + asset
                saveInstalledTrainedVoices(merged)
                return@withContext status(verifyHash = false)
            }
        }

        val tmp = File(modelsDir, "${asset.filename}.tmp")
        if (tmp.exists()) tmp.delete()

        try {
            val md = MessageDigest.getInstance("SHA-256")
            var written = 0L
            var lastReport = 0L

            client.streamMedia(asset.downloadPath) { input ->
                val buf = ByteArray(64 * 1024)
                FileOutputStream(tmp).use { out ->
                    while (true) {
                        val n = input.read(buf)
                        if (n <= 0) break
                        out.write(buf, 0, n)
                        md.update(buf, 0, n)
                        written += n
                        val now = System.currentTimeMillis()
                        if (now - lastReport >= 80L || written >= asset.size) {
                            lastReport = now
                            onProgress(
                                ChibiInstallProgress(
                                    currentFile = asset.filename,
                                    currentLabel = asset.displayName,
                                    fileIndex = 1,
                                    totalFiles = 1,
                                    downloadedBytes = minOf(written, asset.size),
                                    totalBytes = asset.size,
                                    phase = "downloading",
                                )
                            )
                        }
                    }
                }
            }

            onProgress(
                ChibiInstallProgress(
                    currentFile = asset.filename,
                    currentLabel = asset.displayName,
                    fileIndex = 1,
                    totalFiles = 1,
                    downloadedBytes = minOf(written, asset.size),
                    totalBytes = asset.size,
                    phase = "verifying",
                )
            )

            if (written != asset.size) {
                throw IOException("${asset.filename}: サイズ不一致 (期待 ${asset.size}B / 実測 ${written}B)")
            }
            val actualSha = md.digest().joinToString("") { "%02x".format(it) }
            if (actualSha != asset.sha256.lowercase()) {
                throw IOException("${asset.filename}: SHA-256 不一致 (期待 ${asset.sha256} / 実測 $actualSha)")
            }

            if (target.exists()) target.delete()
            if (!tmp.renameTo(target)) {
                tmp.copyTo(target, overwrite = true)
                tmp.delete()
            }

            val merged = listInstalledTrainedVoices(verifyHash = false)
                .filterNot { it.id == asset.id } + asset
            saveInstalledTrainedVoices(merged)
        } catch (e: Exception) {
            runCatching { if (tmp.exists()) tmp.delete() }
            throw e
        }

        status(verifyHash = false)
    }

    suspend fun uninstallTrainedVoice(voiceId: String): ChibiModelStatus = withContext(Dispatchers.IO) {
        val current = listInstalledTrainedVoices(verifyHash = false)
        val removed = current.filter { it.id == voiceId }
        for (item in removed) {
            runCatching {
                val file = trainedModelFile(item.filename)
                if (file.exists()) file.delete()
            }
        }
        val remaining = current.filterNot { it.id == voiceId }
        if (remaining.isEmpty()) {
            runCatching { if (trainedManifestFile.exists()) trainedManifestFile.delete() }
        } else {
            saveInstalledTrainedVoices(remaining)
        }
        status(verifyHash = false)
    }

    suspend fun uninstall(): ChibiModelStatus = withContext(Dispatchers.IO) {
        val dir = modelsDir
        dir.listFiles()?.forEach { file ->
            runCatching { file.delete() }
        }
        runCatching { if (trainedManifestFile.exists()) trainedManifestFile.delete() }
        status(verifyHash = false)
    }

    companion object {
        private fun defaultHttpClient(): OkHttpClient = OkHttpClient.Builder()
            .connectTimeout(20, TimeUnit.SECONDS)
            .readTimeout(120, TimeUnit.SECONDS)
            .followRedirects(true)
            .build()
    }
}

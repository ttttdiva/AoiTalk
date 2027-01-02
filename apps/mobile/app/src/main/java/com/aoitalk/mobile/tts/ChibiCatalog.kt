package com.aoitalk.mobile.tts

import java.io.File
import java.io.FileInputStream
import java.security.MessageDigest
import kotlin.math.roundToInt

internal const val CHIBI_RUNTIME_VERSION = "0.6.0"
internal const val CHIBI_SAMPLE_RATE = 24_000
internal const val CHIBI_WASM_MEMORY_APPROX_MB = 21.4

private val TRAINED_VOICE_ID_REGEX = Regex("^[a-z0-9][a-z0-9_-]{0,63}$")
private val TRAINED_GGUF_FILENAME_REGEX = Regex("^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}\\.gguf$")

internal enum class ChibiVoice(
    val id: String,
    val label: String,
    val shortLabel: String,
    val isTrained: Boolean = false,
) {
    MIO("mio", "mio（女性・明るい声）", "mio"),
    YAMATO("yamato", "yamato（男性・落ち着いた声）", "yamato"),
    MEIKA_HIME("meika-hime", "鳴花ヒメ（学習声）", "鳴花ヒメ", isTrained = true);

    companion object {
        fun fromId(value: String?): ChibiVoice =
            entries.firstOrNull { it.id == value } ?: MIO
    }
}

internal enum class ChibiBackendMode(val id: String, val label: String) {
    AUTO("auto", "自動（relaxed SIMD 優先）"),
    SIMD("simd", "SIMD 強制（フォールバック計測用）");

    companion object {
        fun fromId(value: String?): ChibiBackendMode =
            if (value == SIMD.id) SIMD else AUTO
    }
}

internal data class ChibiModelAsset(
    val id: String,
    val filename: String,
    val label: String,
    val size: Long,
    val sha256: String,
    val url: String,
)

internal data class ChibiTrainedVoiceAsset(
    val id: String,
    val displayName: String,
    val filename: String,
    val size: Long,
    val sha256: String,
    val voicesInModel: List<String>,
    val downloadPath: String,
    val runtimeVersion: String = CHIBI_RUNTIME_VERSION,
)

/**
 * Pinned chibi-runtime@0.6.0 int4 model manifest.
 * Only chibi-tts (int4), chibi-yomi (int4), and words.tsv are downloaded.
 * ASR / LLM / mecari are intentionally excluded.
 */
internal val CHIBI_MODEL_ASSETS: List<ChibiModelAsset> = listOf(
    ChibiModelAsset(
        id = "tts",
        filename = "chibi-tts-int4.gguf",
        label = "chibi-tts (int4)",
        size = 3_100_096L,
        sha256 = "1679d028b8a70e3fe5838b1b96be94ec3f97dd375dfd7122b038b9cdd1004fe2",
        url = "https://huggingface.co/simulacra-inc/chibi-tts/resolve/f1d97065f3bd87586e2af41aef24e9acc8569c95/chibi-runtime/chibi-tts-int4.gguf",
    ),
    ChibiModelAsset(
        id = "yomi",
        filename = "chibi-yomi-int4.gguf",
        label = "chibi-yomi (int4)",
        size = 6_764_960L,
        sha256 = "a3257c28c7c8666c9918bcd59e9865098d94382af58bb515198816bade85a873",
        url = "https://huggingface.co/simulacra-inc/chibi-yomi/resolve/d76d99c3c193db5bdd3086cb1723e80fb70749fd/chibi-runtime/chibi-yomi-int4.gguf",
    ),
    ChibiModelAsset(
        id = "words",
        filename = "words.tsv",
        label = "chibi-yomi 英単語辞書 (words.tsv)",
        size = 193_974L,
        sha256 = "81fe65501b38d1428b8b23b721163d4cd80a2add9789f30fa1b66f799c0e5c3e",
        url = "https://huggingface.co/simulacra-inc/chibi-yomi/resolve/d76d99c3c193db5bdd3086cb1723e80fb70749fd/words.tsv",
    ),
)

internal val CHIBI_TOTAL_BYTES: Long = CHIBI_MODEL_ASSETS.sumOf { it.size }

internal fun isSafeTrainedVoiceId(voiceId: String): Boolean =
    TRAINED_VOICE_ID_REGEX.matches(voiceId)

internal fun isSafeTrainedModelFilename(filename: String): Boolean =
    TRAINED_GGUF_FILENAME_REGEX.matches(filename) &&
        !filename.contains("..") &&
        CHIBI_MODEL_ASSETS.none { it.filename == filename }

internal data class ChibiLocalTtsSettings(
    val autoRead: Boolean = false,
    val voice: ChibiVoice = ChibiVoice.MIO,
    val speed: Float = 1.0f,
    val backendMode: ChibiBackendMode = ChibiBackendMode.AUTO,
    /**
     * Optional per-character local TTS voice assignment (yamato / mio / trained voice).
     * Completely separate from server-side Irodori / Drama3 character voice assets.
     */
    val characterVoices: Map<String, ChibiVoice> = emptyMap(),
) {
    fun voiceForCharacter(characterSlug: String?): ChibiVoice =
        characterSlug?.takeIf { it.isNotBlank() }?.let { characterVoices[it] } ?: voice
}

internal fun clampSpeed(value: Float): Float {
    if (!value.isFinite()) return 1.0f
    val clamped = value.coerceIn(0.7f, 1.5f)
    return (clamped * 100f).roundToInt() / 100f
}

internal fun formatBytes(bytes: Long): String = when {
    bytes >= 1_000_000L -> String.format(java.util.Locale.US, "%.1f MB", bytes / 1_000_000.0)
    bytes >= 1_000L -> String.format(java.util.Locale.US, "%.1f KB", bytes / 1_000.0)
    else -> "$bytes B"
}

internal fun sha256Hex(bytes: ByteArray): String {
    val digest = MessageDigest.getInstance("SHA-256").digest(bytes)
    return digest.toHexString()
}

internal fun sha256Hex(file: File): String {
    val md = MessageDigest.getInstance("SHA-256")
    val buffer = ByteArray(64 * 1024)
    FileInputStream(file).use { input ->
        while (true) {
            val read = input.read(buffer)
            if (read <= 0) break
            md.update(buffer, 0, read)
        }
    }
    return md.digest().toHexString()
}

private fun ByteArray.toHexString(): String {
    val sb = StringBuilder(size * 2)
    for (b in this) {
        val v = b.toInt() and 0xFF
        sb.append(HEX_CHARS[v ushr 4])
        sb.append(HEX_CHARS[v and 0x0F])
    }
    return sb.toString()
}

private val HEX_CHARS = charArrayOf(
    '0', '1', '2', '3', '4', '5', '6', '7',
    '8', '9', 'a', 'b', 'c', 'd', 'e', 'f',
)

internal sealed class VerifyAssetResult {
    data class Ok(val sha256: String, val bytes: Long) : VerifyAssetResult()
    data class Failed(val reason: String) : VerifyAssetResult()
}

internal fun verifyModelBytes(asset: ChibiModelAsset, bytes: ByteArray): VerifyAssetResult {
    if (bytes.size.toLong() != asset.size) {
        return VerifyAssetResult.Failed(
            "${asset.filename}: サイズ不一致 (期待 ${asset.size}B / 実測 ${bytes.size}B)"
        )
    }
    val actual = sha256Hex(bytes)
    if (actual != asset.sha256.lowercase()) {
        return VerifyAssetResult.Failed(
            "${asset.filename}: SHA-256 不一致 (期待 ${asset.sha256} / 実測 $actual)"
        )
    }
    return VerifyAssetResult.Ok(actual, bytes.size.toLong())
}

internal fun verifyModelFile(asset: ChibiModelAsset, file: File): VerifyAssetResult {
    return verifyFileIntegrity(asset.filename, asset.size, asset.sha256, file)
}

internal fun verifyTrainedVoiceFile(asset: ChibiTrainedVoiceAsset, file: File): VerifyAssetResult {
    return verifyFileIntegrity(asset.filename, asset.size, asset.sha256, file)
}

private fun verifyFileIntegrity(
    filename: String,
    expectedSize: Long,
    expectedSha256: String,
    file: File,
): VerifyAssetResult {
    if (!file.isFile) {
        return VerifyAssetResult.Failed("$filename: ファイルが存在しません。")
    }
    val length = file.length()
    if (length != expectedSize) {
        return VerifyAssetResult.Failed(
            "$filename: サイズ不一致 (期待 ${expectedSize}B / 実測 ${length}B)"
        )
    }
    val actual = sha256Hex(file)
    if (actual != expectedSha256.lowercase()) {
        return VerifyAssetResult.Failed(
            "$filename: SHA-256 不一致 (期待 $expectedSha256 / 実測 $actual)"
        )
    }
    return VerifyAssetResult.Ok(actual, length)
}

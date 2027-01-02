package com.aoitalk.mobile

import android.app.DownloadManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Environment
import androidx.core.content.FileProvider
import androidx.core.net.toUri
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.Request
import org.json.JSONObject
import java.io.File
import java.util.Locale
import java.util.concurrent.TimeUnit

internal const val METADATA = "https://raw.githubusercontent.com/ttttdiva/AoiTalk/main/latest.json"
private const val ASSET = "https://github.com/ttttdiva/AoiTalk/releases/download/"
private const val UPDATE_NAME = "aoitalk-mobile-update.apk"
private const val APK_MIME = "application/vnd.android.package-archive"

internal data class MobileUpdate(val version: String, val url: String, val notes: String, val bytes: Long?) {
    val description: String get() = listOfNotNull(
        "バージョン $version",
        bytes?.let { "約 " + ((it + 999_999) / 1_000_000) + " MB" },
        notes.takeIf(String::isNotBlank),
    ).joinToString("\n")
}

private fun versionParts(value: String): List<Int> = value.split('.').also {
    require(it.size == 3 && it.all { part -> part.matches(Regex("0|[1-9][0-9]*")) })
}.map(String::toInt)

internal fun parseUpdate(current: String, metadata: JSONObject): MobileUpdate? {
    val record = metadata.getJSONObject("mobile")
    val version = record.text("version")
    val next = versionParts(version)
    val old = versionParts(current)
    val firstDifference = next.indices.firstOrNull { old[it] != next[it] } ?: return null
    if (old[firstDifference] > next[firstDifference]) return null
    val url = record.text("url")
    require(url == ASSET + "v" + version + "/aoitalk-mobile.apk")
    val size = record.opt("bytes")
    val bytes = if (size is Int || size is Long) (size as Number).toLong().takeIf { it in 1..9007199254740991L } else null
    return MobileUpdate(version, url, record.text("notes"), bytes)
}

internal fun matchesDownload(
    update: MobileUpdate, recordedUrl: String, archivedVersion: String?, reportedBytes: Long,
    fileBytes: Long,
): Boolean = recordedUrl == update.url && update.url == ASSET + "v" + update.version + "/aoitalk-mobile.apk" &&
    archivedVersion == update.version && reportedBytes > 0L && reportedBytes == fileBytes &&
    (update.bytes == null || update.bytes == fileBytes)

/** Resolve aliases only above the app-owned directory. Keep the URI spelling
 * returned by Android for receipts issued before the app update. */
internal class UpdateTarget(val requested: File, val verified: File) {
    fun matches(location: String?): Boolean = location == Uri.fromFile(requested).toString() ||
        location == Uri.fromFile(verified).toString()
}

internal fun updateTarget(root: File, downloads: File): UpdateTarget {
    // This is the one subdirectory exposed by xml/update_paths.xml.
    require(downloads == File(root, "Download"))
    val file = appPrivatePath(root, "Download", UPDATE_NAME)
    require(!file.exists() || file.isFile)
    return UpdateTarget(File(downloads, UPDATE_NAME), file)
}

internal enum class UpdateDownloadState { None, Running, Ready, Failed }

/** Received bytes of the in-flight download. [total] is -1 while the server has
 * not reported a size, so the screen shows an indeterminate bar. */
internal data class UpdateProgress(val downloaded: Long, val total: Long) {
    val fraction: Float? get() = if (total > 0L) (downloaded.toDouble() / total.toDouble()).toFloat().coerceIn(0f, 1f) else null
}

/** Human-readable byte count for the in-app progress line. */
internal fun formatBytes(value: Long): String = when {
    value < 0L -> "不明"
    value < 1_000L -> "$value B"
    value < 1_000_000L -> String.format(Locale.ROOT, "%.1f KB", value / 1_000.0)
    value < 1_000_000_000L -> String.format(Locale.ROOT, "%.1f MB", value / 1_000_000.0)
    else -> String.format(Locale.ROOT, "%.2f GB", value / 1_000_000_000.0)
}

/** A finished DownloadManager row is only installable once the receipt,
 * archive version and signer checks in [MobileUpdater.installer] pass. */
internal fun updateDownloadState(status: Int?, installerReady: Boolean): UpdateDownloadState = when (status) {
    null -> UpdateDownloadState.None
    DownloadManager.STATUS_SUCCESSFUL ->
        if (installerReady) UpdateDownloadState.Ready else UpdateDownloadState.Failed
    DownloadManager.STATUS_FAILED -> UpdateDownloadState.Failed
    else -> UpdateDownloadState.Running
}

/** DownloadManager's own completion notification cannot hand the APK to the
 * installer: the file lives in the app-private external directory, which no
 * other app may read under scoped storage. The app therefore keeps the whole
 * download on its own screen and hands the verified file to the installer
 * itself, without posting any notification of its own. */
internal class MobileUpdater(private val context: Context) {
    private val http = secureClient().newBuilder().callTimeout(10, TimeUnit.SECONDS).build()
    private val downloads = context.getSystemService(DownloadManager::class.java)
    private val record = context.getSharedPreferences("workspace.update", Context.MODE_PRIVATE)

    private fun <T> withDownload(id: Long, read: (android.database.Cursor) -> T): T? {
        if (id <= 0L) return null
        return downloads.query(DownloadManager.Query().setFilterById(id))?.use { row ->
            if (row.moveToFirst() && row.getLong(row.getColumnIndexOrThrow(DownloadManager.COLUMN_ID)) == id)
                read(row) else null
        }
    }

    suspend fun available(): MobileUpdate? = withContext(Dispatchers.IO) {
        if (BuildConfig.DEBUG) return@withContext null
        val request = Request.Builder().url(METADATA).header("Cache-Control", "no-cache, no-store").build()
        http.newCall(request).execute().use {
            if (!it.isSuccessful) throw RequestError(it.code)
            parseUpdate(BuildConfig.VERSION_NAME, JSONObject(it.boundedText(128 * 1024)))
        }
    }

    internal fun target(): UpdateTarget {
        val root = requireNotNull(context.getExternalFilesDir(null))
        return updateTarget(root, File(root, Environment.DIRECTORY_DOWNLOADS))
    }

    internal fun receivedBytes(id: Long, url: String, target: UpdateTarget): Long? = withDownload(id) { row ->
        val source = row.getString(row.getColumnIndexOrThrow(DownloadManager.COLUMN_URI))
        val location = row.getString(row.getColumnIndexOrThrow(DownloadManager.COLUMN_LOCAL_URI))
        val actual = row.getLong(row.getColumnIndexOrThrow(DownloadManager.COLUMN_BYTES_DOWNLOADED_SO_FAR))
        val total = row.getLong(row.getColumnIndexOrThrow(DownloadManager.COLUMN_TOTAL_SIZE_BYTES))
        val status = row.getInt(row.getColumnIndexOrThrow(DownloadManager.COLUMN_STATUS))
        if (status != DownloadManager.STATUS_SUCCESSFUL || source != url || !target.matches(location) ||
            actual <= 0L || total != actual || target.verified.length() != actual) null else actual
    }

    @android.annotation.SuppressLint("UseKtx")
    suspend fun enqueue(update: MobileUpdate) = withContext(Dispatchers.IO) {
        check(!BuildConfig.DEBUG)
        require(update.url == ASSET + "v" + update.version + "/aoitalk-mobile.apk")
        val apk = target().verified
        val previousId = record.getLong("id", -1L)
        val previous = withDownload(previousId) { row ->
            row.getInt(row.getColumnIndexOrThrow(DownloadManager.COLUMN_STATUS))
        }
        if (previous in setOf(DownloadManager.STATUS_PENDING, DownloadManager.STATUS_RUNNING,
                DownloadManager.STATUS_PAUSED)) {
            check(record.getString("url", null) == update.url)
            return@withContext
        }
        if (previous != null) downloads.remove(previousId)
        check(target().verified == apk)
        if (apk.exists()) check(apk.isFile && apk.delete())
        val request = DownloadManager.Request(update.url.toUri())
            .setNotificationVisibility(DownloadManager.Request.VISIBILITY_HIDDEN)
            .setMimeType(APK_MIME)
            .setDestinationInExternalFilesDir(context, Environment.DIRECTORY_DOWNLOADS, UPDATE_NAME)
        val id = downloads.enqueue(request)
        check(id > 0L)
        val saved = record.edit().clear().putLong("id", id).putString("version", update.version)
            .putString("url", update.url).putLong("bytes", update.bytes ?: -1L).commit()
        if (!saved) {
            downloads.remove(id)
            throw IllegalStateException("Could not persist update receipt")
        }
    }

    /** Settings reopens the downloaded package only when the current signer is trusted.
     * Historical certificates alone must not authorize a previously compromised key. */
    @Suppress("DEPRECATION")
    suspend fun installer(): Intent? = withContext(Dispatchers.IO) {
        if (BuildConfig.DEBUG) return@withContext null
        val target = try { target() } catch (_: IllegalArgumentException) { return@withContext null }
        val file = target.verified
        if (!file.isFile) return@withContext null
        val id = record.getLong("id", -1L)
        val version = record.getString("version", null) ?: return@withContext null
        val url = record.getString("url", null) ?: return@withContext null
        val update = MobileUpdate(version, url, "", record.getLong("bytes", -1).takeIf { it > 0L })
        val bytes = receivedBytes(id, update.url, target) ?: return@withContext null
        val archive = context.packageManager.getPackageArchiveInfo(file.path, PackageManager.GET_SIGNING_CERTIFICATES)
            ?: return@withContext null
        if (!matchesDownload(update, url, archive.versionName, bytes, file.length()) ||
            archive.packageName != context.packageName || archive.longVersionCode <= BuildConfig.VERSION_CODE) {
            return@withContext null
        }
        val certificate = archive.signingInfo?.apkContentsSigners?.singleOrNull() ?: return@withContext null
        if (sha256(certificate.toByteArray()) != BuildConfig.SIGNER_SHA256) return@withContext null
        val confirmed = try { this@MobileUpdater.target() } catch (_: IllegalArgumentException) { return@withContext null }
        if (confirmed.verified != file || file.length() != bytes) return@withContext null
        val content = FileProvider.getUriForFile(context, context.packageName + ".updates", file)
        Intent(Intent.ACTION_VIEW).setDataAndType(content, APK_MIME).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
    }

    internal fun recordedUpdate(): MobileUpdate? = runCatching {
        val version = record.getString("version", null) ?: return null
        val url = record.getString("url", null) ?: return null
        if (url != ASSET + "v" + version + "/aoitalk-mobile.apk") return null
        // A receipt from an older build must never be offered as an update
        // to this (newer) build.
        val recorded = runCatching { versionParts(version) }.getOrNull() ?: return null
        val current = versionParts(BuildConfig.VERSION_NAME)
        val firstDifference = recorded.indices.firstOrNull { recorded[it] != current[it] }
            ?: return null
        if (recorded[firstDifference] < current[firstDifference]) return null
        MobileUpdate(version, url, "", record.getLong("bytes", -1).takeIf { it > 0L })
    }.getOrNull()

    internal fun recordedId(): Long =
        runCatching { record.getLong("id", -1L) }.getOrDefault(-1L)

    private fun downloadStatus(id: Long): Int? = withDownload(id) { row ->
        row.getInt(row.getColumnIndexOrThrow(DownloadManager.COLUMN_STATUS))
    }

    /** Current recorded download, for the in-app progress/install fallback. */
    suspend fun downloadState(): Pair<MobileUpdate, UpdateDownloadState>? {
        val update = recordedUpdate() ?: return null
        val status = withContext(Dispatchers.IO) { downloadStatus(recordedId()) }
        val ready = status == DownloadManager.STATUS_SUCCESSFUL && installer() != null
        return update to updateDownloadState(status, ready)
    }

    /** Bytes received so far for the recorded download, for the in-app progress bar. */
    internal fun progress(id: Long = recordedId()): UpdateProgress? = withDownload(id) { row ->
        UpdateProgress(
            downloaded = row.getLong(row.getColumnIndexOrThrow(DownloadManager.COLUMN_BYTES_DOWNLOADED_SO_FAR))
                .coerceAtLeast(0L),
            total = row.getLong(row.getColumnIndexOrThrow(DownloadManager.COLUMN_TOTAL_SIZE_BYTES)),
        )
    }

    /** Stop the recorded download, forget its receipt and drop the partial file so a
     * later check can offer the same version again. Nothing outside the app-owned
     * download directory is touched. */
    suspend fun cancel(): Unit = withContext(Dispatchers.IO) {
        val id = recordedId()
        if (id > 0L) runCatching { downloads.remove(id) }
        val apk = runCatching { target().verified }.getOrNull()
        record.edit().clear().commit()
        if (apk != null && apk.isFile) runCatching { apk.delete() }
    }
}

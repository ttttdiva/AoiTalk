package com.aoitalk.mobile

import android.content.ContentValues
import android.content.Context
import android.media.MediaScannerConnection
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import android.webkit.MimeTypeMap
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import java.io.File
import java.io.IOException
import java.util.Locale

/** A file name that is safe to hand to the shared Downloads collection. */
internal fun downloadFileName(raw: String): String {
    val clean = raw.substringAfterLast('/').substringAfterLast('\\')
        .filterNot { it.isISOControl() || it in "<>:\"|?*" }.trim().trimEnd('.')
    if (clean.isBlank()) return "download"
    if (clean.length <= 255) return clean
    val ext = clean.substringAfterLast('.', "").takeIf { it.length in 1..16 }?.let { ".$it" }.orEmpty()
    return clean.take(255 - ext.length) + ext
}

/** `name.ext` -> `name (2).ext`. Used only where the platform does not number collisions itself. */
internal fun numberedFileName(name: String, index: Int): String {
    if (index <= 0) return name
    val dot = name.lastIndexOf('.')
    return if (dot <= 0) "$name ($index)" else name.substring(0, dot) + " ($index)" + name.substring(dot)
}

internal fun downloadMimeType(name: String): String =
    MimeTypeMap.getSingleton().getMimeTypeFromExtension(name.substringAfterLast('.', "").lowercase(Locale.ROOT))
        ?: "application/octet-stream"

/** One finished item: what was asked for and the name the file really got. */
internal data class SavedDownload(val requested: String, val actual: String)

internal fun downloadSummary(saved: List<SavedDownload>, failed: List<Pair<String, String>>, folders: Int): String {
    val head = when {
        saved.isEmpty() -> ""
        saved.size == 1 -> "「${saved.first().actual}」を端末のダウンロードに保存しました。"
        else -> "${saved.size}件を端末のダウンロードに保存しました。"
    }
    val renamed = saved.filter { it.requested != it.actual }
    val rename = when {
        renamed.isEmpty() -> ""
        saved.size == 1 -> "同名のファイルがあったため名前を変えました。"
        else -> "同名のファイルがあった${renamed.size}件は名前を変えて保存しました。"
    }
    val zip = if (folders > 0 && saved.isNotEmpty()) "フォルダーはZIPにまとめています。" else ""
    val fail = when {
        failed.isEmpty() -> ""
        failed.size == 1 -> "「${failed.first().first}」を保存できませんでした。${failed.first().second}"
        else -> "${failed.size}件を保存できませんでした（${failed.joinToString("、") { "「${it.first}」" }}）。${failed.first().second}"
    }
    return listOf(head, rename, zip, fail).filter { it.isNotEmpty() }.joinToString(" ")
}

/**
 * Writes into the device's public Downloads folder without any picker.
 * Android 10+ uses MediaStore (no storage permission, the platform numbers name
 * collisions). Android 9 has no MediaStore.Downloads, so it needs the legacy
 * WRITE_EXTERNAL_STORAGE permission, which the caller requests beforehand.
 */
internal object PublicDownloads {
    val needsLegacyPermission: Boolean get() = Build.VERSION.SDK_INT < Build.VERSION_CODES.Q

    /** [publish] makes the file visible and returns the name it finally has. */
    private class Target(val uri: Uri, val publish: () -> String, val discard: () -> Unit)

    private fun create(context: Context, name: String): Target {
        val resolver = context.contentResolver
        val mime = downloadMimeType(name)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val values = ContentValues().apply {
                put(MediaStore.MediaColumns.DISPLAY_NAME, name)
                put(MediaStore.MediaColumns.MIME_TYPE, mime)
                put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS)
                put(MediaStore.MediaColumns.IS_PENDING, 1)
            }
            val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values) ?: throw IOException()
            // The platform numbers a colliding name when the pending entry is published, so the
            // stored name is read back only after that step.
            fun stored() = resolver.query(uri, arrayOf(MediaStore.MediaColumns.DISPLAY_NAME), null, null, null)
                ?.use { if (it.moveToFirst()) it.getString(0) else null } ?: name
            return Target(uri, {
                resolver.update(uri, ContentValues().apply { put(MediaStore.MediaColumns.IS_PENDING, 0) }, null, null)
                stored()
            }, { runCatching { resolver.delete(uri, null, null) } })
        }
        @Suppress("DEPRECATION")
        val dir = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS)
        if (!dir.isDirectory && !dir.mkdirs()) throw IOException()
        val file = generateSequence(0) { it + 1 }.map { File(dir, numberedFileName(name, it)) }.first { !it.exists() }
        val values = ContentValues().apply {
            @Suppress("DEPRECATION") put(MediaStore.MediaColumns.DATA, file.absolutePath)
            put(MediaStore.MediaColumns.DISPLAY_NAME, file.name)
            put(MediaStore.MediaColumns.MIME_TYPE, mime)
        }
        val uri = resolver.insert(MediaStore.Files.getContentUri("external"), values) ?: throw IOException()
        return Target(uri, {
            MediaScannerConnection.scanFile(context, arrayOf(file.absolutePath), arrayOf(mime), null)
            file.name
        }, { runCatching { resolver.delete(uri, null, null) }; file.delete() })
    }

    /** Streams [path] to a new Downloads entry and returns the name it was stored under. */
    suspend fun save(
        context: Context, client: MobileClient, path: String, query: Map<String, String>, requestedName: String,
    ): String {
        val target = withContext(Dispatchers.IO) { create(context, downloadFileName(requestedName)) }
        try {
            client.download(path, target.uri, query)
            return withContext(Dispatchers.IO + NonCancellable) { target.publish() }
        } catch (failure: Throwable) {
            withContext(Dispatchers.IO + NonCancellable) { target.discard() }
            throw failure
        }
    }
}

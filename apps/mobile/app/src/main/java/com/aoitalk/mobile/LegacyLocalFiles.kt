package com.aoitalk.mobile

import android.system.Os
import android.system.OsConstants
import java.io.File
import java.nio.ByteBuffer
import java.nio.charset.CodingErrorAction
import java.nio.file.Files
import java.nio.file.LinkOption
import java.nio.file.attribute.BasicFileAttributes

private const val MAX_TEXT = 1024 * 1024

internal fun legacyChild(root: File, path: String): File {
    require(path.isNotEmpty() && localPath(path) == path)
    val child = appPrivatePath(root, *path.split('/').toTypedArray())
    val attrs = Files.readAttributes(child.toPath(), BasicFileAttributes::class.java, LinkOption.NOFOLLOW_LINKS)
    require(attrs.isDirectory || attrs.isRegularFile)
    return child
}

internal fun legacyDirectoryEntries(root: File, folder: String): List<FileTile> {
    val directory = if (folder.isBlank()) root else legacyChild(root, folder)
    require(directory.isDirectory)
    return checkNotNull(directory.list()).mapNotNull { name ->
        val path = if (folder.isEmpty()) name else "$folder/$name"
        val entry = runCatching { legacyChild(root, path) }.getOrNull() ?: return@mapNotNull null
        FileTile(path, name, entry.isDirectory, entry.length())
    }.sortedWith(compareBy({ !it.directory }, { it.name.lowercase() }))
}

internal fun legacyTextFile(tile: FileTile): Boolean =
    !tile.directory && tile.size in 0..MAX_TEXT.toLong() &&
        tile.name.substringAfterLast('.', "").lowercase() in setOf(
            "txt", "md", "markdown", "csv", "tsv", "json", "yaml", "yml", "ini", "toml",
            "ts", "tsx", "js", "jsx", "html", "css", "py", "xml", "sql", "sh", "bat", "ps1",
        )

internal fun readLegacyText(root: File, entry: FileTile): String {
    require(legacyTextFile(entry))
    val target = legacyChild(root, entry.path)
    val fd = Os.open(target.path, OsConstants.O_RDONLY or OsConstants.O_NOFOLLOW or OsConstants.O_NONBLOCK, 0)
    try {
        val info = Os.fstat(fd)
        require(OsConstants.S_ISREG(info.st_mode) && info.st_nlink == 1L && info.st_size == entry.size)
        val bytes = ByteArray(entry.size.toInt())
        var position = 0
        while (position < bytes.size) {
            val count = Os.read(fd, bytes, position, bytes.size - position)
            require(count > 0)
            position += count
        }
        require(Os.read(fd, ByteArray(1), 0, 1) == 0)
        return decodeOldText(bytes)
    } finally {
        Os.close(fd)
    }
}

internal fun decodeOldText(bytes: ByteArray): String {
    require(bytes.size <= MAX_TEXT && bytes.none { it == 0.toByte() })
    return Charsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
        .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(bytes)).toString()
}

package com.aoitalk.mobile

import android.content.Context
import android.database.sqlite.SQLiteDatabase
import java.io.File
import java.io.IOException
import java.nio.file.Files

/**
 * Android can alias the OS-supplied data directory in the app's mount
 * namespace. Resolve that one trusted root, then reject redirection at every
 * child, including a dangling symlink or one pointing back inside the root.
 * Each component is a single name, never an absolute or user-supplied path.
 */
internal fun appPrivatePath(trustedRoot: File, vararg components: String): File {
    require(trustedRoot.isAbsolute && components.isNotEmpty())
    try {
        var parent = trustedRoot.canonicalFile
        require(parent.isDirectory)
        for ((index, name) in components.withIndex()) {
            require(name.isNotEmpty() && name != "." && name != ".." &&
                name.none { it == '/' || it == '\\' || it == ':' || it.isISOControl() })
            val child = File(parent, name)
            require(!Files.isSymbolicLink(child.toPath()) && child.canonicalFile == child)
            if (index < components.lastIndex) require(!child.exists() || child.isDirectory)
            parent = child
        }
        return parent
    } catch (error: IOException) {
        throw IllegalArgumentException("保存先の実体を確認できません。", error)
    } catch (error: SecurityException) {
        throw IllegalArgumentException("保存先へのアクセスを確認できません。", error)
    }
}

internal fun Context.legacyDatabase(): File {
    val source = appPrivatePath(dataDir, "files", "SQLite", "aoitalk.db")
    require(filesDir.canonicalFile == source.parentFile?.parentFile)
    return source
}

internal fun Context.legacyPreferences(): File {
    val source = appPrivatePath(dataDir, "databases", "RKStorage")
    val location = getDatabasePath("RKStorage")
    require(location.name == source.name && location.parentFile?.canonicalFile == source.parentFile)
    return source
}

/** Read-only must also hold on corrupt inputs. Android's default corruption
 * handler may delete a database, so never install it for the legacy originals. */
internal fun File.openLegacyDatabase(): SQLiteDatabase {
    val directory = requireNotNull(parentFile)
    for (suffix in listOf("", "-journal", "-wal", "-shm")) {
        val candidate = appPrivatePath(directory, name + suffix)
        require(candidate == File(directory, name + suffix))
        require(!candidate.exists() || candidate.isFile)
    }
    require(isFile)
    val flags = SQLiteDatabase.OPEN_READONLY or SQLiteDatabase.NO_LOCALIZED_COLLATORS
    return SQLiteDatabase.openDatabase(path, null, flags) {
        throw android.database.sqlite.SQLiteDatabaseCorruptException("旧版の記録を検証できません。")
    }
}

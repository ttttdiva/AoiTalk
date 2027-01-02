package com.aoitalk.mobile

import android.database.sqlite.SQLiteDatabase
import android.system.Os
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.util.UUID

/** Only synthetic databases in this test APK's private cache. No production paths are opened. */
@RunWith(AndroidJUnit4::class)
class LegacyStorageTest {
    private val context get() = InstrumentationRegistry.getInstrumentation().targetContext

    private fun fixture(run: (File, File) -> Unit) {
        val root = File(context.cacheDir.canonicalFile, "legacy-test-" + UUID.randomUUID())
        val actual = File(root, "app")
        val alias = File(root, "os-alias")
        check(actual.mkdirs())
        try {
            Os.symlink(actual.path, alias.path)
            run(actual, alias)
        } finally {
            if (java.nio.file.Files.isSymbolicLink(alias.toPath())) java.nio.file.Files.delete(alias.toPath())
            check(root.deleteRecursively())
        }
    }

    @Test fun verifiedOsAliasCanOpenExpoAndPreferencesWithoutWriting() = fixture { real, alias ->
        for (parts in listOf(listOf("files", "SQLite", "aoitalk.db"), listOf("databases", "RKStorage"))) {
            val original = parts.fold(real) { parent, part -> File(parent, part) }
            check(requireNotNull(original.parentFile).mkdirs())
            SQLiteDatabase.openOrCreateDatabase(original, null).use { db ->
                db.execSQL("CREATE TABLE sample(id TEXT PRIMARY KEY, value TEXT NOT NULL)")
                db.execSQL("INSERT INTO sample VALUES('first','preserved')")
            }
            val bytes = original.readBytes()
            val old = parts.fold(alias) { parent, part -> File(parent, part) }
            assertNotEquals(old.absoluteFile, old.canonicalFile)
            val resolved = appPrivatePath(alias, *parts.toTypedArray())
            assertEquals(original, resolved)
            resolved.openLegacyDatabase().use { db ->
                assertTrue(db.isReadOnly)
                db.rawQuery("SELECT value FROM sample WHERE id='first'", null).use {
                    assertTrue(it.moveToFirst())
                    assertEquals("preserved", it.getString(0))
                }
            }
            assertArrayEquals(bytes, original.readBytes())
        }
    }

    @Test fun redirectsInsideAndOutsideTheAppAndDanglingLinksAreRejected() = fixture { real, alias ->
        val elsewhere = File(real.parentFile, "outside").apply { check(mkdirs()) }
        val inside = File(real, "inside").apply { check(mkdirs()) }
        val link = File(real, "files")
        for (destination in listOf(elsewhere, inside, File(real, "missing"))) {
            Os.symlink(destination.path, link.path)
            try {
                assertThrows(IllegalArgumentException::class.java) { appPrivatePath(alias, "files", "aoitalk.db") }
            } finally { java.nio.file.Files.delete(link.toPath()) }
        }
        val database = File(inside, "db").apply { writeText("fixture") }
        val sidecar = File(inside, "db-wal")
        Os.symlink(File(elsewhere, "not-created").path, sidecar.path)
        try {
            assertThrows(IllegalArgumentException::class.java) { database.openLegacyDatabase().close() }
            assertEquals("fixture", database.readText())
        } finally { java.nio.file.Files.delete(sidecar.toPath()) }
    }

    @Test fun corruptSourceIsNeverDeletedByAndroidsDefaultErrorHandler() = fixture { real, _ ->
        val source = File(real, "corrupt.db").apply { writeBytes(ByteArray(4096) { 0x5a }) }
        val original = source.readBytes()
        val failed = runCatching {
            source.openLegacyDatabase().use { db ->
                db.rawQuery("SELECT name FROM sqlite_master", null).use { it.moveToFirst() }
            }
        }
        assertTrue(failed.isFailure)
        assertArrayEquals(original, source.readBytes())
    }
}

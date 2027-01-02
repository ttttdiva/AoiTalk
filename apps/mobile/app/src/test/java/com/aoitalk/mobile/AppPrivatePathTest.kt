package com.aoitalk.mobile

import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

class AppPrivatePathTest {
    @get:Rule
    val temp = TemporaryFolder(File(requireNotNull(System.getProperty("java.io.tmpdir"))))

    @Test fun onlyTheTrustedRootCanHaveAnAlias() {
        val origin = temp.newFolder("application")
        // A spelling difference does not require symlink privileges on a Windows build host.
        val alias = File(temp.newFolder("other"), "../application")
        val old = File(alias, "files/SQLite/aoitalk.db")
        assertNotEquals(old.absoluteFile, old.canonicalFile)
        val resolved = appPrivatePath(alias, "files", "SQLite", "aoitalk.db")
        assertEquals(File(origin.canonicalFile, "files/SQLite/aoitalk.db"), resolved)
        assertFalse(resolved.exists())
        assertFalse(File(origin, "files").exists())
    }

    @Test fun namesCannotSelectOtherLocationsEvenWhenTheResultWouldBeInsideTheRoot() {
        val root = temp.root
        for (name in listOf("", ".", "..", "../escape", "part/name", "/absolute", "a\\b", "C:local", "bad\u0000")) {
            assertThrows(IllegalArgumentException::class.java) { appPrivatePath(root, name) }
        }
        assertThrows(IllegalArgumentException::class.java) { appPrivatePath(root) }
        temp.newFile("file")
        assertThrows(IllegalArgumentException::class.java) { appPrivatePath(root, "file", "child") }
    }

    @Test fun realFilesAndSiblingsRemainUnmodified() {
        val source = temp.newFile("source").apply { writeText("original") }
        val sibling = temp.newFile("source-wal").apply { writeText("wal") }
        val alias = File(temp.root, ".")
        assertEquals(source.canonicalFile, appPrivatePath(alias, "source"))
        assertEquals(sibling.canonicalFile, appPrivatePath(alias, "source-wal"))
        assertEquals("original", source.readText())
        assertEquals("wal", sibling.readText())
    }
}

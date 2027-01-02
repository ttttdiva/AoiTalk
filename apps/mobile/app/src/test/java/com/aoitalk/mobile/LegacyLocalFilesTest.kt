package com.aoitalk.mobile

import org.junit.Assert.*
import org.junit.Test
import org.junit.Rule
import org.junit.rules.TemporaryFolder
import java.io.File
import java.nio.charset.CharacterCodingException

class LegacyLocalFilesTest {
    @get:Rule val home = TemporaryFolder()

    @Test fun onlyUnambiguousChildrenInTheLegacyDirectoryAreOffered() {
        val folder = home.newFolder("user")
        val child = File(folder, "記録").apply { mkdir() }
        File(child, "メモ.md").writeText("内容")
        val item = legacyDirectoryEntries(folder, "記録").single()
        assertTrue(legacyTextFile(item))
        assertEquals("記録/メモ.md", item.path)
        for (bad in listOf("../other", "/root", "記録/../other", "記録//メモ.md", "C:/escape", "a\\b")) {
            assertThrows(IllegalArgumentException::class.java) { legacyChild(folder, bad) }
        }
    }

    @Test fun unsupportedFilesAndUndecodableTextDoNotBecomeCorruptCopies() {
        assertFalse(legacyTextFile(FileTile("a", "key.bin", false, 200)))
        assertFalse(legacyTextFile(FileTile("a", "memo.md", false, 1048577)))
        assertFalse(legacyTextFile(FileTile("a", "memo.md", true, 0)))
        assertThrows(CharacterCodingException::class.java) { decodeOldText(byteArrayOf(-1)) }
        assertThrows(IllegalArgumentException::class.java) { decodeOldText(byteArrayOf(0)) }
        assertEquals("メモ", decodeOldText("メモ".toByteArray()))
    }
}

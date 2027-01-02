package com.aoitalk.mobile

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class PublicDownloadsTest {
    @Test fun fileNamesCannotEscapeOrBreakTheDownloadsFolder() {
        assertEquals("passwd", downloadFileName("../../etc/passwd"))
        assertEquals("a.txt", downloadFileName("dir\\a.txt"))
        assertEquals("ab.txt", downloadFileName("a:b\u0000?.txt"))
        assertEquals("download", downloadFileName(" . "))
        assertEquals("設計 資料.zip", downloadFileName("設計 資料.zip"))
        val long = downloadFileName("x".repeat(400) + ".pdf")
        assertEquals(255, long.length)
        assertTrue(long.endsWith(".pdf"))
    }

    @Test fun collisionsAreNumberedBeforeTheExtension() {
        assertEquals("memo.md", numberedFileName("memo.md", 0))
        assertEquals("memo (1).md", numberedFileName("memo.md", 1))
        assertEquals("archive.tar (2).gz", numberedFileName("archive.tar.gz", 2))
        assertEquals("README (3)", numberedFileName("README", 3))
        assertEquals(".env (1)", numberedFileName(".env", 1))
    }

    @Test fun summaryNamesSuccessRenamesFoldersAndFailures() {
        assertEquals("「a.txt」を端末のダウンロードに保存しました。",
            downloadSummary(listOf(SavedDownload("a.txt", "a.txt")), emptyList(), 0))
        assertEquals("「a (1).txt」を端末のダウンロードに保存しました。 同名のファイルがあったため名前を変えました。",
            downloadSummary(listOf(SavedDownload("a.txt", "a (1).txt")), emptyList(), 0))
        assertEquals("3件を端末のダウンロードに保存しました。 同名のファイルがあった1件は名前を変えて保存しました。 フォルダーはZIPにまとめています。",
            downloadSummary(listOf(SavedDownload("a.txt", "a (1).txt"), SavedDownload("b.txt", "b.txt"),
                SavedDownload("d.zip", "d.zip")), emptyList(), 1))
        assertEquals("1件を端末のダウンロードに保存しました。".replace("1件を", "「a.txt」を") +
            " 「b.txt」を保存できませんでした。対象が見つかりません。",
            downloadSummary(listOf(SavedDownload("a.txt", "a.txt")), listOf("b.txt" to "対象が見つかりません。"), 0))
        assertEquals("2件を保存できませんでした（「a」、「b」）。通信できません。",
            downloadSummary(emptyList(), listOf("a" to "通信できません。", "b" to "通信できません。"), 0))
    }
}

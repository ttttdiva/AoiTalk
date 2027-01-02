package com.aoitalk.mobile

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class FileBrowserTest {
    @Test fun tabScrollRestoresOnlyMatchingLocationAndPermission() {
        val scroll = TabScroll()
        val scope = listOf("project", "folder", 7L)
        scroll.save(scope, 22, 8)
        assertEquals(22 to 8, scroll.restore(scope))
        assertEquals(0 to 0, scroll.restore(listOf("project", "folder", 8L)))
        assertEquals(0 to 0, scroll.restore(listOf("project", "other", 7L)))
    }

    @Test fun backgroundListingKeepsProjectBoundaryAndPrefersDirectories() {
        val nav = FileNavigation("01", "u", false)
        val listing = org.json.JSONObject("""{
            "directories":[{"path":"docs","name":"docs"}],
            "files":[{"path":"docs"},{"path":"../other"},{"path":"_users/user_u"},{"path":"memo.md","name":"memo.md"}]
        }""")
        val tiles = nav.tiles(nav.home, listing)
        assertEquals(listOf("$projectRoot/docs", "$projectRoot/memo.md"), tiles.map { it.path })
        assertTrue(tiles.first().directory)
    }

    private val projectRoot = "_projects/project_01"
    private val dir = FileTile("$projectRoot/設計", "設計", true, count = 3)
    private val doc = FileTile("$projectRoot/Memo.md", "Memo.md", false, 2048, "2026-01-03")
    private val photo = FileTile("$projectRoot/Image.png", "Image.png", false, 5120, "2026-01-01")

    @Test fun areaNamesHideInternalPrefixesWithoutTrimmingUnrelatedPaths() {
        assertEquals("ローカル / ユーザー", fileDisplayPath("", "", false, local = true))
        assertEquals("ローカル / ユーザー/文書", fileDisplayPath("文書", "", false, local = true))
        assertEquals("サーバー / プロジェクト/設計", fileDisplayPath(dir.path, projectRoot, true))
        assertEquals("サーバー / 41_AoiTalk/設計", fileDisplayPath(dir.path, projectRoot, true, projectName = "41_AoiTalk"))
        assertEquals("サーバー / 41_AoiTalk", fileDisplayPath(projectRoot, projectRoot, true, projectName = "41_AoiTalk"))
        assertEquals("サーバー / _projects/project_011", fileDisplayPath(projectRoot + "1", projectRoot, true))
    }

    @Test fun viewsShareScopedFilterOrderAndFileUnits() {
        val input = listOf(photo, doc, dir)
        assertEquals(listOf(dir, doc, photo), displayedFiles(input, "", "date"))
        assertEquals(listOf(dir, photo, doc), displayedFiles(input, "", "size"))
        assertEquals(listOf(doc), displayedFiles(input, " memo ", "name"))
        assertTrue(displayedFiles(input, "unknown", "name").isEmpty())
        assertEquals("3件", fileCaption(dir))
        assertEquals("2.0 KB", fileCaption(doc))
    }

    @Test fun fileTabDefaultsToListAndRemembersExplicitGrid() {
        // No v2 value (fresh install or old grid default): list form.
        assertFalse(fileGridDefault(null))
        assertFalse(fileGridDefault(org.json.JSONObject()))
        assertFalse(fileGridDefault(org.json.JSONObject().put("grid", false)))
        // An explicit later choice of grid is respected.
        assertTrue(fileGridDefault(org.json.JSONObject().put("grid", true)))
    }

    @Test fun pasteDoesNotTargetOriginalOrDescendantFolders() {
        val transfer = FileTransfer(listOf(dir, doc), false)
        assertFalse(transfer.accepts(projectRoot))
        assertFalse(transfer.accepts(dir.path))
        assertFalse(transfer.accepts(dir.path + "/図面"))
        assertTrue(transfer.accepts(dir.path + "書"))
        assertFalse(FileTransfer(emptyList(), true).accepts(projectRoot))
    }
}

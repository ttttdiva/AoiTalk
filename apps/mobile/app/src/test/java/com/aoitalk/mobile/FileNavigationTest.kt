package com.aoitalk.mobile

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class FileNavigationTest {
    private val user = FileNavigation(null, "actor", false)
    private val project = FileNavigation("p", "actor", false)
    private fun parent(value: String?, allowed: Any = true) =
        JSONObject().put("parent_path", value ?: JSONObject.NULL).put("can_go_up", allowed)

    @Test fun personalOwnerCannotCrossScopeEvenWithForgedMetadata() {
        assertEquals("_users/user_actor", user.home)
        assertNull(user.parent(user.home, parent("_users")))
        assertNull(user.parent(user.home + "/here", parent("_users/user_actor2")))
        assertNull(user.parent(user.home + "/here", parent("D:/host")))
        assertNull(user.parent(user.home + "/here", parent(user.home, "true")))
        assertNull(user.parent(user.home + "/here", parent(null)))
        assertEquals(user.home, user.parent(user.home + "/here", parent(user.home)))
        assertThrows(RequestError::class.java) { user.direct(user.home, "_users/user_elsewhere") }
        assertThrows(RequestError::class.java) { user.direct(user.home, "../elsewhere") }
        assertEquals(user.home + "/書類", user.direct(user.home, "書類"))
    }

    @Test fun projectApiKeepsEmptyRootAndRequiresAnExplicitParentGrant() {
        val nested = project.home + "/A"
        assertEquals("", project.apiPath(project.home))
        assertEquals("A", project.apiPath(nested))
        assertEquals(project.home, project.parent(nested, parent("")))
        assertNull(project.parent(nested, parent("", false)))
        assertNull(project.parent(nested, JSONObject()))
        assertNull(project.parent(project.home, parent("_projects")))
        assertNull(project.parent(nested, parent("../other")))
        assertThrows(ProtocolError::class.java) { project.fromApi(nested, "_projects/project_else") }
        assertEquals("p", project.owner(nested))
        assertEquals(nested, project.fromApi(project.home, "A"))
    }

    @Test fun administratorCanAscendViaServerAndCreateOrdinaryChildren() {
        val nav = FileNavigation("p", "actor", true)
        assertEquals("_projects", nav.parent(nav.home, parent("_projects")))
        assertEquals("", nav.parent("_projects", parent("")))
        assertNull(nav.owner("_projects"))
        for (folder in listOf("_projects", "", "_projects/日本語", "日本語")) {
            assertTrue(nav.writeAllowed(folder))
            assertTrue(nav.acceptsChild(folder, "原稿.md"))
            val path = if (folder.isEmpty()) "資料" else "$folder/資料"
            assertTrue(nav.mutableFolder(path))
            assertNull(nav.owner(path))
            assertEquals(path, nav.apiPath(path))
            assertTrue(nav.mutableEntry("$path/原稿.md"))
        }
        assertFalse(nav.writeAllowed("_projects/project_else"))
        assertTrue(nav.writeAllowed(nav.home))
        assertEquals("D:/Dev", nav.parent("", parent("D:\\Dev")))
        assertNull(nav.parent("", parent("D:/Dev", false)))
        assertEquals("__drives__", nav.parent("D:/", parent("__drives__")))
        assertNull(nav.parent("__drives__", parent("")))
        assertNull(nav.parent(nav.home, parent("_users")))
    }

    @Test fun managedContainersAndForeignScopesAreNotMutableEntries() {
        val nav = FileNavigation("p", "actor", true)
        for (path in listOf("", "_projects", "_users", "_apps", "_docs", ".aoitalk", "__drives__",
            "_app_artifacts", "_app_instances", nav.home, "_projects/project_else", "_PROJECTS/PROJECT_else/item", "_users/user_actor",
            "_users/user_elsewhere/file", "_projects/../outside")) {
            assertFalse(path, nav.mutableEntry(path))
            assertFalse(path, nav.mutableFolder(path))
        }
        assertFalse(nav.acceptsChild("_projects", "project_else"))
        assertFalse(nav.acceptsChild("_projects", "project_p"))
        assertFalse(nav.acceptsChild("", "_docs"))
        assertFalse(nav.mutableFolder("D:/host"))
        assertFalse(project.writeAllowed("_projects"))
        assertFalse(user.writeAllowed(""))
        assertTrue(nav.writeAllowed("_users/user_actor"))
        assertTrue(nav.mutableEntry(nav.home + "/原稿.md"))
    }

    @Test fun bookmarkCollectionNeverFallsBackFromMissingSpaceToPersonal() {
        assertEquals("/api/explorer/bookmarks", fileBookmarkUrl(user, null))
        assertNull(fileBookmarkUrl(project, null))
        val details = JSONObject().put("id", "other").put("space_id", "office")
        assertNull(fileBookmarkUrl(project, details))
        assertEquals("/api/spaces/office/explorer/bookmarks",
            fileBookmarkUrl(project, details.put("id", "p")))
        val rows = listOf(project.home, project.home + "2", project.home + "/原稿", project.home + "/../other",
            "_users/user_actor", "aoitalk-bookmark-folder:a").map { JSONObject().put("path", it) }
        assertEquals(listOf(project.home, project.home + "/原稿"), bookmarkEntries(project, rows).map { it.path })
    }

    @Test fun newTextAndDirectoryNamesCannotCreateNestedPaths() {
        assertEquals("下書き.md", fileEntryName(" 下書き ", text = true))
        assertEquals("作業.txt", fileEntryName("作業.txt", text = true))
        assertEquals("メモ", fileEntryName("メモ"))
        for (invalid in listOf("..", ".", "x/y", "\\data", "a:b", "a\u0000b", "", "a".repeat(256))) {
            assertNull(fileEntryName(invalid, true))
        }
    }

    @Test fun writeDeleteAndOfflineRightsStaySeparate() {
        val acl = JSONObject().put("read", true).put("write",true).put("delete","true")
        assertEquals(FileAccess(true,false,false), fileAccess(acl,false))
        assertEquals(FileAccess(true,false,true), fileAccess(acl,true))
        assertEquals(FileAccess(false,false,false), fileAccess(acl.put("read",false),false))
        assertEquals(FileAccess(false,true,false), fileAccess(acl.put("read",true).put("write",false).put("delete",true),false))
    }
}

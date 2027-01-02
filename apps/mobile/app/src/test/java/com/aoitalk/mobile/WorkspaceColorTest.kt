package com.aoitalk.mobile

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class WorkspaceColorTest {
    @Test fun workspaceColorUsesExplicitAndLegacyMetadata() {
        val row = JSONObject().put("metadata", JSONObject().put("color", "#239Cd2"))
        assertEquals(0xff239cd2L, workspaceColor(row))
        assertEquals(0xff0022ffL, workspaceColor(row.put("color", "#0022ff")))
        for (raw in listOf("red", "123456", "#123", "#12+456", "#00000000")) {
            assertNull(workspaceColor(row.put("color", raw)))
        }
        assertNull(workspaceColor(null))
    }

    @Test fun scopeTextColorLightensDarkColoursForDarkSurface() {
        val red = JSONObject().put("color", "#ff0000")
        val onDark = scopeTextColor(red, dark = true)!!
        fun luminance(value: Long): Double {
            val r = ((value shr 16) and 0xff).toDouble()
            val g = ((value shr 8) and 0xff).toDouble()
            val b = (value and 0xff).toDouble()
            return (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
        }
        assertTrue(luminance(onDark) >= 0.52)
        // Hue is kept: red stays the dominant channel.
        assertTrue(((onDark shr 16) and 0xff) > ((onDark shr 8) and 0xff))
        val onLight = scopeTextColor(JSONObject().put("color", "#ffee00"), dark = false)!!
        assertTrue(luminance(onLight) <= 0.38)
        assertNull(scopeTextColor(JSONObject(), dark = true))
        assertNull(scopeTextColor(null, dark = true))
    }

    @Test fun scopeMenuEntriesNestProjectsUnderTheirSpace() {
        fun row(id: String, spaceId: String? = null) = JSONObject().put("id", id)
            .put("name", id).apply { if (spaceId != null) put("space_id", spaceId) }
        val entries = scopeMenuEntries(
            spaces = listOf(row("work"), row("empty"), row("private")),
            projects = listOf(
                row("p1", "work"), row("loose"), row("p2", "private"), row("p3", "work"),
                row("orphan", "missing"),
            ),
        )
        val labels = entries.map { entry ->
            when (entry) {
                ScopeMenuEntry.All -> "all"
                is ScopeMenuEntry.GroupHeader -> "header:" + entry.label
                is ScopeMenuEntry.SpaceRow -> "space:" + entry.row.optString("id")
                is ScopeMenuEntry.ProjectRow -> "project:" + entry.row.optString("id")
            }
        }
        assertEquals(
            listOf(
                "all", "space:work", "project:p1", "project:p3",
                "space:private", "project:p2",
                "header:スペースなし", "project:loose", "project:orphan",
            ),
            labels,
        )
    }

    @Test fun headerListsSpacesAndTheProjectsOfTheChosenSpace() {
        fun row(id: String, space: String? = null) = JSONObject().put("id", id).put("name", id).put("space_id", space)
        val entries = scopeMenuEntries(listOf(row("s1"), row("s2")), listOf(row("a", "s1"), row("b", "s2"), row("c")))
        fun ids(rows: List<ScopeMenuEntry>) = rows.map {
            when (it) {
                ScopeMenuEntry.All -> "*"
                is ScopeMenuEntry.GroupHeader -> it.label
                is ScopeMenuEntry.SpaceRow -> it.row.getString("id")
                is ScopeMenuEntry.ProjectRow -> it.row.getString("id")
            }
        }
        assertEquals(listOf("*", "s1", "s2"), ids(spaceMenuEntries(entries)))
        assertEquals(listOf("*", "b"), ids(projectMenuEntries(entries, "s2")))
        assertEquals(listOf("*", "s1", "a", "s2", "b", "スペースなし", "c"), ids(projectMenuEntries(entries, null)))
        assertTrue(listOf("chat", "work/1", "tasks", "docs/1", "filer").all(::hasWorkspaceScope))
        assertTrue(listOf("today", "dots", "board", "apps", "settings").none(::hasWorkspaceScope))
    }

    @Test fun scopeMenuEntriesHideCompletedAndDeletedProjects() {
        fun row(id: String, spaceId: String? = null, completed: Boolean = false,
                deleted: Boolean = false) = JSONObject().put("id", id).put("name", id)
            .put("is_completed", completed).apply {
                if (spaceId != null) put("space_id", spaceId)
                if (deleted) put("deleted_at", "2026-12-01T00:00:00Z")
            }
        val spaces = listOf(row("work"), row("done"), row("private"))
        val projects = listOf(
            row("p1", "work"), row("old", "work", completed = true),
            row("gone", "work", deleted = true),
            row("archived", "done", completed = true),
            row("p2", "private"), row("looseOld", completed = true), row("loose"),
        )
        fun labels(entries: List<ScopeMenuEntry>) = entries.map { entry ->
            when (entry) {
                ScopeMenuEntry.All -> "all"
                is ScopeMenuEntry.GroupHeader -> "header:" + entry.label
                is ScopeMenuEntry.SpaceRow -> "space:" + entry.row.optString("id")
                is ScopeMenuEntry.ProjectRow -> "project:" + entry.row.optString("id")
            }
        }
        // Completed/deleted projects vanish, and a space left with none goes too.
        assertEquals(
            listOf(
                "all", "space:work", "project:p1",
                "space:private", "project:p2",
                "header:スペースなし", "project:loose",
            ),
            labels(scopeMenuEntries(spaces, projects)),
        )
        // The currently selected completed project stays listed under its space.
        assertEquals(
            listOf(
                "all", "space:work", "project:p1",
                "space:done", "project:archived",
                "space:private", "project:p2",
                "header:スペースなし", "project:loose",
            ),
            labels(scopeMenuEntries(spaces, projects, selectedProjectId = "archived")),
        )
        // A selected space stays listed even when its projects are all completed.
        assertEquals(
            listOf(
                "all", "space:work", "project:p1", "space:done",
                "space:private", "project:p2",
                "header:スペースなし", "project:loose",
            ),
            labels(scopeMenuEntries(spaces, projects, selectedSpaceId = "done")),
        )
    }
}

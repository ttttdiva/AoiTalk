package com.aoitalk.mobile

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class SelectionMenusTest {
    @Test
    fun parseScopeColorHandlesValidAndInvalidHex() {
        assertEquals(Color(0xFFFF5500.toInt()), parseScopeColor("#ff5500"))
        assertEquals(Color(0xFF2563EB.toInt()), parseScopeColor("2563EB"))
        assertEquals(Color(0x802563EB.toInt()), parseScopeColor("#802563EB"))
        assertNull(parseScopeColor(null))
        assertNull(parseScopeColor(""))
        assertNull(parseScopeColor("#12345"))
        assertNull(parseScopeColor("#zzzzzz"))
    }

    @Test
    fun hierarchicalProjectMenuEntriesGroupsBySpaceAndKeepsOrphans() {
        val spaces = listOf(
            JSONObject().put("id", "s1").put("name", "開発").put("color", "#3b82f6"),
            JSONObject().put("id", "s2").put("name", "個人").put("color", "#10b981"),
        )
        val projects = listOf(
            JSONObject().put("id", "p1").put("name", "AoiTalk").put("space_id", "s1").put("color", "#ef4444"),
            JSONObject().put("id", "p2").put("name", "Mobile").put("space_id", "s1"),
            JSONObject().put("id", "p3").put("name", "買い物").put("space_id", "s2"),
            JSONObject().put("id", "p4").put("name", "単体案件"),
        )
        var picked: String? = "unset"
        val entries = hierarchicalProjectMenuEntries(
            spaces = spaces,
            projects = projects,
            selectedProjectId = "p2",
            defaultColor = Color.Gray,
            allowUnassigned = true,
            unassignedLabel = "未設定",
            onSelect = { picked = it },
        )
        assertEquals(7, entries.size)
        assertEquals("未設定", entries[0].label)
        assertFalse(entries[0].isSectionHeader)

        assertTrue(entries[1].isSectionHeader)
        assertEquals("開発", entries[1].label)
        assertEquals(Color(0xFF3B82F6.toInt()), entries[1].leadingDotColor)

        assertEquals("AoiTalk", entries[2].label)
        assertEquals(12.dp, entries[2].indentDp)
        assertFalse(entries[2].selected)
        assertEquals(Color(0xFFEF4444.toInt()), entries[2].leadingDotColor)

        assertEquals("Mobile", entries[3].label)
        assertEquals(12.dp, entries[3].indentDp)
        assertTrue(entries[3].selected)
        assertEquals(entries[1].leadingDotColor, entries[3].leadingDotColor)

        assertTrue(entries[4].isSectionHeader)
        assertEquals("個人", entries[4].label)
        assertEquals("買い物", entries[5].label)

        assertFalse(entries[6].isSectionHeader)
        assertEquals("単体案件", entries[6].label)
        assertEquals(0.dp, entries[6].indentDp)
        assertEquals(Color.Gray, entries[6].leadingDotColor)

        entries[2].onClick()
        assertEquals("p1", picked)
        entries[0].onClick()
        assertNull(picked)
    }

    @Test
    fun hierarchicalProjectMenuEntriesOmitsHeadersWhenNoSpaces() {
        val projects = listOf(
            JSONObject().put("id", "p1").put("name", "AoiTalk"),
            JSONObject().put("id", "p2").put("name", "Mobile"),
        )
        val entries = hierarchicalProjectMenuEntries(
            spaces = emptyList(),
            projects = projects,
            selectedProjectId = "p1",
            defaultColor = Color.Gray,
            allowUnassigned = false,
            onSelect = {},
        )
        assertEquals(2, entries.size)
        assertFalse(entries.any { it.isSectionHeader })
        assertEquals(0.dp, entries[0].indentDp)
        assertTrue(entries[0].selected)
    }
}

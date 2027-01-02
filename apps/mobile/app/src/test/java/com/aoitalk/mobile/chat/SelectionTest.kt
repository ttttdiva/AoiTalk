package com.aoitalk.mobile.chat

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class SelectionTest {
    @Test fun projectChoicesKeepSameNamesDistinctAndSearchBySpace() {
        val index = ChatIndex(projects = mapOf("b" to "A", "a" to "A"),
            projectSpaces = mapOf("b" to "スペース B", "a" to "スペース A"))
        val choices = projectChoices(index)
        assertEquals(listOf("", "a", "b"), choices.map { it.id })
        assertEquals("プロジェクト A", choices[1].label)
        assertEquals("b", filterChoices(choices, "スペース B").single().id)
    }

    @Test fun effortLabelsKeepUnknownProviderValues() {
        assertEquals("既定", effortLabel(null))
        assertEquals("既定", effortLabel("default"))
        assertEquals("low", effortLabel("low"))
        assertEquals("medium", effortLabel("medium"))
        assertEquals("high", effortLabel("high"))
        assertEquals("xhigh", effortLabel("xhigh"))
        assertEquals("custom", effortLabel("custom"))
    }

    @Test fun explicitNoneSurvivesRoundTrip() {
        val value = LastSelection(character = "sibyl", agentId = null, hasAgent = true)
        assertEquals(value, LastSelection.decode(value.json()))
        val untouched = LastSelection.decode(LastSelection().json())
        assertEquals(false, untouched?.hasAgent)
        assertNull(LastSelection.decode(null))
        assertNull(LastSelection.decode(JSONObject())?.character)
    }

    @Test fun characterPrefersConfiguredDefaultThenRememberedThenFirstAvailable() {
        val available = listOf("a", "b")
        assertEquals("a", resolveCharacter("b", "a", available))
        assertEquals("b", resolveCharacter("b", null, available))
        assertEquals("a", resolveCharacter("deleted", "a", available))
        assertEquals("a", resolveCharacter(null, "deleted", available))
        assertEquals("a", resolveCharacter(null, null, available))
        assertEquals("", resolveCharacter(null, null, emptyList()))
    }

    @Test fun agentFallsBackToNoneWhenGone() {
        val remembered = LastSelection(agentId = "agent-1", hasAgent = true)
        assertEquals("agent-1", resolveAgent(remembered, setOf("agent-1", "agent-2")))
        assertNull(resolveAgent(remembered, setOf("agent-2")))
        assertNull(resolveAgent(remembered, emptySet()))
        assertNull(resolveAgent(LastSelection(agentId = null, hasAgent = true), setOf("agent-1")))
        assertNull(resolveAgent(null, setOf("agent-1")))
    }

    @Test fun filterChoicesMatchesLabelAndDetailIgnoringCaseAndWhitespace() {
        val items = listOf(
            Choice("hime", "鳴花ヒメ", detail = "正面・生活の部屋が開きます"),
            Choice("aoi", "琴葉葵", detail = "関西弁"),
            Choice("zunda", "Zundamon", detail = "Edamame"),
        )
        assertEquals(items, filterChoices(items, ""))
        assertEquals(items, filterChoices(items, "   "))
        assertEquals(listOf(items[0]), filterChoices(items, "生活の部屋"))
        assertEquals(listOf(items[2]), filterChoices(items, "  ZUNDA "))
        assertEquals(emptyList<Choice>(), filterChoices(items, "存在しない"))
    }

    @Test fun chatIndexDefaultsModelsCatalogToPending() {
        assertEquals(Catalog.PENDING, ChatIndex().modelsCatalog)
    }
}

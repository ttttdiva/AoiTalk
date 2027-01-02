package com.aoitalk.mobile.chat

import org.junit.Assert.*
import org.junit.Test

class ModelPickerTest {
    private val first = ModelChoice("alpha", "same-id", "第一 / 共通名", emptyList(), null, current = true)
    private val second = first.copy(provider = "beta", label = "第二 / 共通名", current = false)
    private val longName = "候補".repeat(80) + "末尾"
    private val third = second.copy(model = "long-id", label = "第二 / $longName", runtime = "starting")
    private val models = listOf(first, second, third)

    @Test fun onlyActualProvidersAndModelsCanBeSelected() {
        val rows = modelPickerRows(models, null, null, "", Catalog.LOADED)
        assertEquals(listOf("第一", "第二"), rows.map { it.title })
        assertTrue(rows.none { it.checked })
        assertEquals("2 件  ▸", rows.last().trailing)

        val explicit = modelPickerRows(models, second, null, "", Catalog.LOADED)
        assertEquals("beta", explicit.single { it.checked }.openProvider)
        assertFalse(explicit.first().checked)
    }

    @Test fun keyboardIndicesPointToChoicesEvenWithAHeadingAndAfterSearch() {
        val providers = modelPickerRows(models, second, null, "", Catalog.LOADED)
        val group = modelPickerRows(models, second, providers[1].openProvider, "", Catalog.LOADED)
        assertEquals(listOf(second, third), group.map { it.model })
        assertEquals("共通名", group[0].title)
        assertEquals("same-id", group[0].detail)
        assertEquals("起動中", group[1].trailing)

        val results = modelPickerRows(models, second, null, "SAME　共通", Catalog.LOADED)
        assertEquals(listOf(first.label, second.label), results.map { it.title })
        assertEquals(second, results.single { it.checked }.model)
        assertNull(results.first().trailing)
        assertTrue(modelPickerRows(models, second, "alpha", "long-id", Catalog.LOADED).isEmpty())
    }

    @Test fun longLabelsAreSearchableToTheEndAndRetainModelIdentity() {
        val result = modelPickerRows(models, third, "beta", "末尾", Catalog.LOADED).single()
        assertEquals(longName, result.title)
        assertSame(third, result.model)
        assertTrue(result.checked)
    }

    @Test fun loadingAndFailureHaveNoInvisibleKeyboardChoiceButKeepCachedModels() {
        for (state in listOf(Catalog.PENDING, Catalog.LOADING, Catalog.FAILED)) {
            assertTrue(modelPickerRows(emptyList(), null, null, "", state).isEmpty())
            assertEquals(second, modelPickerRows(models, second, "beta", "", state).single { it.checked }.model)
        }
        assertTrue(modelPickerRows(emptyList(), null, null, "", Catalog.LOADED).isEmpty())
    }
}

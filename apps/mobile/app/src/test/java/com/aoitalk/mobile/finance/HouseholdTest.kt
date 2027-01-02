package com.aoitalk.mobile.finance

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Test

class HouseholdTest {
    private fun entry(id: String, date: String, amount: Int, category: String = "食費", kind: String = "支出", precision: String = "日") =
        """{"id":"$id","title":"$id","date":"$date","date_precision":"$precision","kind":"$kind","amount":$amount,"category":"$category","origin":"receipt"}"""
    private val entries = householdEntries(JSONObject("""{"entries":[
        ${entry("a", "2023-08-01", 5000, "家電・家具・PC", precision = "月")},
        ${entry("b", "2025-07-03", 300)},
        ${entry("c", "2025-11-09", 200)},
        ${entry("d", "2025-11-10", 1000, "給与・収入", "収入")}]}"""))

    @Test fun `今月の記録が無くても最初の画面に全部の明細が出る`() {
        val view = HouseholdView(entries, HouseholdView.ALL)
        assertEquals(listOf("d", "c", "b", "a"), view.rows.map { it.id })
        assertEquals(5500L, view.expense)
        assertEquals(1000L, view.income)
        assertEquals("2023/08", view.rows.last().day)
    }

    @Test fun `統計の合計は明細の支出の合計と同じになる`() {
        for (period in listOf(HouseholdView.ALL, "2025", "2025-11")) {
            val view = HouseholdView(entries, period)
            assertEquals(view.expense, view.categories.sumOf { it.second })
            if (view.trend.isNotEmpty()) assertEquals(view.expense, view.trend.sumOf { it.second })
        }
        assertEquals(listOf("2025-07", "2025-11"), HouseholdView(entries, "2025-11").months)
    }
}
